import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from app.operations.mapping_catchup import fingerprint
from tests import checkpoint_custody as custody
from tests import durable_admission_journal as journal
from tests import test_durable_admission_journal as durable
from tests import test_signed_admission as signed
from tests.checkpoint_investigation import investigate
from tests.signed_admission_harness import SignedAdmission


ADVANCE_CHILD = """
import json, sys
from pathlib import Path
from tests.checkpoint_custody import CustodyAuthority, CustodyTrust, CustodyRejected

data = json.load(sys.stdin)
authority = CustodyAuthority(Path(data['root']), CustodyTrust(data['identity'], bytes.fromhex(data['key'])))
try:
    authority.advance(*data['request'], request_mac=data['mac'])
    print('accepted')
except CustodyRejected as error:
    print(str(error))
"""


class TestCheckpointCustody(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        signed.TestSignedAdmission.setUpClass()
        cls.addClassCleanup(signed.TestSignedAdmission.doClassCleanups)

    def setUp(self):
        self.fx = durable.TestDurableAdmissionJournal()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.store = self.fx.store
        self.authority = self.store.custody

    def custody_process(self, request):
        data = {"root": str(self.store.root), "identity": self.store.journal_id,
                "key": self.authority.trust.public_der.hex(), "request": request,
                "mac": custody.request_auth(self.store.root, *request)}
        child = subprocess.Popen([sys.executable, "-c", ADVANCE_CHILD], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.kill)
        child.stdin.write(json.dumps(data))
        child.stdin.close()
        child.stdin = None
        return child

    def request(self, *, approval=None):
        prior = self.store._trusted_head()
        claims = self.fx.envelope()["claims"]
        case = [claims["case_id"], approval or claims["approval_id"], str(uuid4()), {
            key: claims[key] for key in journal.BINDINGS
        }]
        case[3].update(evidence_sha256=journal.sha(claims), approval_set_sha256=journal.sha("fixture"))
        previous = prior[3]
        events = []
        for number, state in enumerate(("PREPARED", "CONSUMED"), prior[2] + 1):
            row = [number, case[0], state, signed.NOW, None, None, previous]
            previous = journal._event_digest(self.store.journal_id, case, row)
            events.append([*row, previous])
        return [prior, [*prior[:2], events[-1][0], previous], case, events]

    def test_signed_history_denies_tamper_and_stale_custody_key(self):
        self.fx.reserve()
        wire, witness, statements = self.authority.history()
        self.assertEqual([row["state"] for row in statements], ["GENESIS", "CONSUMED"])
        self.assertEqual(custody.verify_history(wire, self.authority.trust, witness), statements)
        for invalid_key in (replace(self.authority.trust, key_id="old-key"),
                            replace(self.authority.trust, revoked=True)):
            with self.assertRaisesRegex(custody.CustodyRejected, "untrusted_custody_key"):
                custody.verify_history(wire, invalid_key, witness)
        for wrong in (wire[-1] + b" ", wire[-1].replace(b'"version":1', b'"version":1,"version":1')):
            with self.assertRaisesRegex(custody.CustodyRejected, "invalid_custody_encoding"):
                custody.verify_receipt(wrong, self.authority.trust)
        for field, new in (("head", "f" * 64), ("prior_head", "a" * 64)):
            envelope = json.loads(wire[-1])
            envelope["statement"][field] = new
            with self.assertRaisesRegex(custody.CustodyRejected, "invalid_custody_signature"):
                custody.verify_receipt(journal.canonical(envelope), self.authority.trust)
        corrupted = json.loads(wire[-1])
        signature = corrupted["signature"]
        corrupted["signature"] = ("0" if signature[0] != "0" else "1") + signature[1:]
        with self.assertRaisesRegex(custody.CustodyRejected, "invalid_custody_signature"):
            custody.verify_receipt(journal.canonical(corrupted), self.authority.trust)
        with self.assertRaisesRegex(custody.CustodyRejected, "custody_behind_witness"):
            custody.verify_history(wire[:1], self.authority.trust, witness)
        with closing(sqlite3.connect(self.authority.database)) as db, db:
            db.execute("DROP TRIGGER receipts_no_update")
            db.execute("UPDATE receipts SET wire=? WHERE sequence=2", (journal.canonical(corrupted),))
        self.assertEqual(investigate(self.store)["classification"], "CONFLICTING_HISTORY")
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            self.fx.reserve()

    def test_conflicting_checkpoint_processes_and_rewind(self):
        first, second = self.request(), self.request()
        children = [self.custody_process(item) for item in (first, second)]
        outcomes = []
        for process in children:
            out, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
            outcomes.append(out.strip())
        self.assertCountEqual(outcomes, ["accepted", "custody_history_conflict"])
        with self.assertRaisesRegex(custody.CustodyRejected, "unauthenticated_custody_request"):
            self.authority.advance(*first, request_mac="wrong")
        for old in (first, second):
            with self.assertRaisesRegex(custody.CustodyRejected, "custody_history_conflict"):
                self.authority.advance(*old, request_mac=custody.request_auth(self.store.root, *old))
        incident = investigate(self.store)
        self.assertEqual(incident["classification"], "CHECKPOINT_AHEAD")
        self.assertEqual(len(incident["consumed"]), 1)
        self.evidence = {"outcomes": outcomes, "incident": incident, "custody": self.authority.export()}

    def test_consumed_approval_is_bound_to_custody_even_with_empty_journal(self):
        envelope = self.fx.envelope()
        claims = envelope["claims"]
        self.fx.reserve(envelope)
        duplicate = self.request(approval=claims["approval_id"])
        with self.assertRaisesRegex(custody.CustodyRejected, "custody_identity_consumed"):
            self.authority.advance(*duplicate, request_mac=custody.request_auth(self.store.root, *duplicate))
        with self.assertRaises(FileExistsError):
            custody.CustodyAuthority._initialize(self.store.root, str(uuid4()))
        with TemporaryDirectory() as other:
            replacement = journal.DecisionRegistry._initialize(Path(other))
            verifier = SignedAdmission(self.fx.fx.keys, self.fx.fx.context, replacement, target_path=None)
            with self.assertRaisesRegex(journal.TrustRejected, "custody_target_mismatch"):
                verifier.verify(journal.canonical(envelope), now=signed.NOW)
        with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
            self.fx.reserve(envelope)

    def test_read_only_divergence_classifies_without_repair(self):
        self.assertEqual(investigate(self.store)["classification"], "CONSISTENT")
        initial = [path.read_bytes() for path in (self.store.journal, self.store.anchor, self.authority.witness)]
        case = self.fx.reserve()
        self.assertEqual(investigate(self.store)["classification"], "UNKNOWN_OUTCOME")
        self.store._transition(case, "RESTORING", signed.NOW)
        current = [path.read_bytes() for path in (self.store.journal, self.store.anchor, self.authority.witness)]
        paths = (self.store.journal, self.store.anchor, self.authority.witness)
        for replacements, expected in (((0,), "JOURNAL_ROLLBACK"), ((1,), "CUSTODY_ROLLBACK"),
                                       ((1, 2), "JOURNAL_AHEAD")):
            for index in replacements:
                paths[index].write_bytes(initial[index])
            observed = [fingerprint(path) for path in paths]
            self.assertEqual(investigate(self.fx.reopen())["classification"], expected)
            self.assertEqual([fingerprint(path) for path in paths], observed)
            with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
                self.fx.reserve()
            for path, content in zip(paths, current):
                path.write_bytes(content)
        self.store.anchor.unlink()
        self.assertEqual(investigate(self.store)["classification"], "MISSING_EVIDENCE")
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_or_journal_unavailable"):
            self.fx.reserve()

    def test_process_death_preserves_custodian_only_consumption(self):
        envelope = self.fx.envelope()
        child = self.fx.child(envelope, "checkpoint_ahead")
        _, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 35, err)
        incident = investigate(self.fx.reopen())
        self.assertEqual(incident["classification"], "CHECKPOINT_AHEAD")
        self.assertEqual(incident["consumed"][0]["approval_commitment"],
                         journal.sha(envelope["claims"]["approval_id"]))
        self.assertEqual(incident["local"][0], 0)
        self.assertEqual(incident["trusted_custody"][0], 2)
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            self.fx.reserve(envelope)
        self.evidence = incident

    def test_signed_restore_preserves_ledger_and_custody_failure_blocks_side_effects(self):
        fx, manifest = self.fx.fx.fixture()
        envelope = self.fx.envelope()
        wire = journal.canonical(envelope)
        before = fingerprint(fx.lab.backup), fingerprint(fx.lab.frozen)
        with patch.object(self.authority, "_accept", side_effect=OSError):
            with self.assertRaisesRegex(journal.TrustRejected, "custody_storage_unavailable"):
                self.fx.fx.restore(fx, manifest, wire)
        self.assertFalse(fx.lab.destination.exists())
        self.assertEqual(investigate(self.store)["classification"], "CONSISTENT")
        result, writer = self.fx.fx.restore(fx, manifest, wire)
        owner = writer.login("owner@example.test", fx.password)
        self.assertEqual(writer.get_balance(owner, fx.business, fx.customer).as_integer_ratio(), (3749, 50))
        self.assertEqual(result["snapshot"]["recovery"]["records"], 3)
        self.assertEqual((fingerprint(fx.lab.backup), fingerprint(fx.lab.frozen)), before)
        self.assertEqual(investigate(self.store)["classification"], "CONSISTENT")
        with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
            self.fx.fx.restore(fx, manifest, wire)
        self.evidence = {"custody": self.authority.export(), "balance_kobo": 7498,
                         "recovery": result["snapshot"]["recovery"], "sources_unchanged": True}
