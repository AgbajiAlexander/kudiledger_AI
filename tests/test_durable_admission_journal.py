import copy
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from app.operations.mapping_catchup import fingerprint
from tests import durable_admission_journal as journal
from tests import fence_restore_harness as restore
from tests import test_signed_admission as signed


CHILD = """
import json, os, sys
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from tests import durable_admission_journal as journal
from tests import signed_admission_harness as trust
from tests.checkpoint_custody import CustodyAuthority, CustodyTrust

request = json.load(sys.stdin)
root = Path(request['root'])
custody = CustodyAuthority(root, CustodyTrust(request['journal_id'], bytes.fromhex(request['custody_key'])))
store = journal.DecisionRegistry(root, request['journal_id'], custody)
keys = {key: trust.TrustedKey(name, role, bytes.fromhex(der))
        for key, name, role, der in request['keys']}
wire = trust.canonical(request['envelope'])
verifier = trust.SignedAdmission(keys, request['policy'], store, target_path=None)
phase = request['phase']
if phase == 'before_verify':
    os._exit(30)
claims = verifier.verify(wire, now=request['now'])
if phase == 'before_consume':
    os._exit(31)
original = store._append
def interrupted(db, case_id, state, now):
    original(db, case_id, state, now)
    if state == 'PREPARED':
        os._exit(32)
original_connect = journal._connect
@contextmanager
def stop_before_journal_commit(path, **kwargs):
    with original_connect(path, **kwargs) as db:
        yield db
        if path == store.journal and phase == 'checkpoint_ahead':
            os._exit(35)
try:
    if phase == 'before_custody':
        custody.advance = lambda *args, **kwargs: os._exit(36)
    if phase == 'custody_preparing':
        custody._accept = lambda *args, **kwargs: os._exit(37)
    with patch.object(journal, '_connect', stop_before_journal_commit), patch.object(store, '_append', interrupted if phase == 'in_transaction' else original):
        store._reserve_verified(claims, trust.sha(request['envelope']), trust.sha('verified test keys'),
                                request['now'])
    if phase == 'after_consume':
        os._exit(33)
    if phase == 'after_restoring':
        store._transition(claims['case_id'], 'RESTORING', request['now'])
        os._exit(34)
    print('consumed')
except trust.TrustRejected as error:
    print(str(error))
"""


class TestDurableAdmissionJournal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        signed.TestSignedAdmission.setUpClass()
        cls.addClassCleanup(signed.TestSignedAdmission.doClassCleanups)

    def setUp(self):
        self.fx = signed.TestSignedAdmission()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.store = self.fx.registry

    def reopen(self):
        return journal.DecisionRegistry(self.store.root, self.store.journal_id, self.store.custody)

    def envelope(self):
        return self.fx.signed()

    def reserve(self, envelope=None, **kwargs):
        envelope = envelope or self.envelope()
        wire = journal.canonical(envelope)
        claims = self.fx.verifier().verify(wire, now=signed.NOW)
        self.reopen()._reserve_verified(claims, journal.sha(envelope), journal.sha("verified test keys"),
                                        signed.NOW, **kwargs)
        return claims["case_id"]

    def child(self, envelope, phase):
        data = {"root": str(self.store.root), "journal_id": self.store.journal_id, "policy": self.fx.context,
                "now": signed.NOW, "envelope": envelope, "phase": phase,
                "custody_key": self.store.custody.trust.public_der.hex(),
                "keys": [(key, item.authority, item.role, item.public_der.hex()) for key, item in self.fx.keys.items()]}
        child = subprocess.Popen([sys.executable, "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.kill)
        child.stdin.write(json.dumps(data))
        child.stdin.close()
        child.stdin = None
        return child

    def test_separate_processes_racing_and_restart(self):
        envelope = self.envelope()
        children = [self.child(envelope, "race") for _ in range(2)]
        results = []
        for child in children:
            out, err = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, err)
            results.append(out.strip())
        self.assertCountEqual(results, ["consumed", "replayed_decision"])
        child = self.child(envelope, "restarted")
        out, _ = child.communicate(timeout=30)
        self.assertEqual(out.strip(), "replayed_decision")
        report = self.reopen().export()
        self.assertEqual([row[2] for row in report["events"]], ["PREPARED", "CONSUMED"])
        self.assertTrue(journal.verify_export(report, report["checkpoint"]))
        self.evidence = report

    def test_actual_process_termination_before_and_after_durable_commit(self):
        for phase, status in (("before_verify", 30), ("before_consume", 31), ("in_transaction", 32),
                              ("after_consume", 33), ("after_restoring", 34),
                              ("before_custody", 36), ("custody_preparing", 37)):
            with self.subTest(phase=phase):
                envelope = self.envelope()
                child = self.child(envelope, phase)
                _, err = child.communicate(timeout=30)
                self.assertEqual(child.returncode, status, err)
                case = envelope["claims"]["case_id"]
                states = [r[2] for r in self.reopen().export()["events"] if r[1] == case]
                if status in (30, 31, 32, 36, 37):
                    self.assertEqual(states, [])
                    self.reserve(envelope)
                else:
                    self.assertEqual(states[-1], "CONSUMED" if status == 33 else "RESTORING")
                    with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
                        self.reserve(envelope)

    def test_termination_between_checkpoint_and_journal_commit_fails_closed(self):
        envelope = self.envelope()
        child = self.child(envelope, "checkpoint_ahead")
        _, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 35, err)
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            self.reserve(envelope)
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            self.reopen().export()

    def test_valid_old_journal_and_checkpoint_mismatch_fail_closed(self):
        old = self.store.journal.read_bytes()
        previous_custody = self.store.anchor.read_bytes()
        envelope = self.envelope()
        self.reserve(envelope)
        current = self.store.journal.read_bytes()
        custody = self.store.anchor.read_bytes()
        for path, replacement in ((self.store.journal, old), (self.store.anchor, previous_custody)):
            path.write_bytes(replacement)
            with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
                self.reopen().export()
            with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
                self.reserve(envelope)
            self.store.journal.write_bytes(current)
            self.store.anchor.write_bytes(custody)
        self.store.anchor.unlink()
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_or_journal_unavailable"):
            self.reopen().export()
        self.store.anchor.write_bytes(custody)
        with self.assertRaisesRegex(journal.TrustRejected, "journal_identity_mismatch"):
            journal.DecisionRegistry(self.store.root, str(uuid4()), self.store.custody).export()
        with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
            self.reserve(envelope)

    def test_chain_detects_missing_reordered_and_rewritten_history(self):
        case = self.reserve()
        self.store._transition(case, "RESTORING", signed.NOW)
        report = self.store.export()
        anchor = report["checkpoint"]
        self.assertTrue(journal.verify_export(report, anchor))
        for operation in ("remove", "reorder", "modify"):
            modified = copy.deepcopy(report)
            if operation == "remove":
                modified["events"].pop(0)
            elif operation == "reorder":
                modified["events"].reverse()
            else:
                modified["events"][-1][3] += 1
            with self.assertRaisesRegex(journal.TrustRejected, "journal_chain_invalid"):
                journal.verify_export(modified, anchor)
        rewritten = copy.deepcopy(report)
        rewritten["events"][-1][3] += 1
        row = rewritten["events"][-1]
        row[-1] = journal._event_digest(report["journal_id"], rewritten["cases"][case], row[:-1])
        rewritten["checkpoint"][-1] = row[-1]
        self.assertTrue(journal.verify_export(rewritten, rewritten["checkpoint"]))
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            journal.verify_export(rewritten, anchor)
        with closing(sqlite3.connect(self.store.journal)) as db, db:
            db.execute("DROP TRIGGER events_no_UPDATE")
            db.execute("UPDATE events SET recorded_at=?, digest=? WHERE sequence=?", (row[3], row[-1], row[0]))
        with self.assertRaisesRegex(journal.TrustRejected, "checkpoint_mismatch"):
            self.store.export()

    def test_state_constraints_capability_and_unavailable_storage(self):
        operation = str(uuid4())
        case = self.reserve(operation_id=operation)
        with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
            self.reserve(operation_id=operation)
        with self.assertRaisesRegex(journal.TrustRejected, "illegal_transition"):
            self.store._transition(case, "ADMITTED", signed.NOW)
        with self.assertRaisesRegex(journal.TrustRejected, "illegal_transition"):
            self.store._transition(case, "PUBLISHED", signed.NOW, publication="a" * 64)
        self.store._transition(case, "RESTORING", signed.NOW)
        with self.assertRaisesRegex(journal.TrustRejected, "publication_proof_required"):
            self.store._transition(case, "PUBLISHED", signed.NOW)
        self.store._transition(case, "PUBLISHED", signed.NOW, publication="a" * 64)
        with self.assertRaisesRegex(journal.TrustRejected, "publication_proof_mismatch"):
            self.store._transition(case, "ADMITTED", signed.NOW, publication="b" * 64)
        self.store._transition(case, "FAILED", signed.NOW, outcome="admission_failed")
        with self.assertRaisesRegex(journal.TrustRejected, "illegal_transition"):
            self.store._transition(case, "ADMITTED", signed.NOW)
        with closing(sqlite3.connect(self.store.journal)) as db:
            for statement in ("DELETE FROM cases", "UPDATE cases SET evidence='{}'",
                              "DELETE FROM events", "UPDATE events SET state='ADMITTED'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)
        envelope = self.envelope()
        with patch.object(journal, "_connect", side_effect=sqlite3.OperationalError("synthetic unavailable")):
            with self.assertRaisesRegex(journal.TrustRejected, "decision_storage_unavailable"):
                self.reserve(envelope)
        self.reserve(envelope)

    def test_inspection_never_infers_admission_from_a_file(self):
        fx, manifest = self.fx.fixture()
        envelope = self.envelope()
        case = envelope["claims"]["case_id"]
        data = [fingerprint(fx.lab.backup), fingerprint(fx.lab.frozen)]
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "no_operation_started")
        self.reserve(envelope)
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "consumed_not_started")
        self.store._transition(case, "RESTORING", signed.NOW)
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "interrupted_restore")
        staged = fx.lab.root / ".kudiledger-partial.sqlite"
        staged.write_bytes(b"synthetic partially copied bytes")
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "staged_database_investigate")
        staged.unlink()
        fx.lab.destination.write_bytes(fx.lab.backup.read_bytes())
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "publication_possible_investigate")
        checksum = fingerprint(fx.lab.destination)
        self.store._transition(case, "PUBLISHED", signed.NOW, publication=checksum)
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "published_without_admission")
        fx.lab.destination.write_bytes(b"wrong file")
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "conflicting_evidence")
        fx.lab.destination.unlink()
        self.assertEqual(self.store.inspect(case, fx.lab, manifest), "conflicting_evidence")
        self.assertEqual([fingerprint(fx.lab.backup), fingerprint(fx.lab.frozen)], data)
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            fx.lab.issue_writer()

    def test_failed_admission_and_uncertain_publication_are_distinct(self):
        for phase in ("admission", "publication"):
            with self.subTest(phase=phase):
                fx, manifest = self.fx.fixture()
                envelope = self.envelope()
                wire = journal.canonical(envelope)
                case = envelope["claims"]["case_id"]
                if phase == "admission":
                    with patch.object(fx.lab, "issue_writer", side_effect=restore.RestoreRejected("synthetic_denial")):
                        with self.assertRaisesRegex(restore.RestoreRejected, "synthetic_denial"):
                            self.fx.restore(fx, manifest, wire)
                    self.assertEqual(self.store.inspect(case, fx.lab, manifest), "confirmed_failed")
                    expected = ("PUBLISHED", "FAILED")
                else:
                    link = os.link
                    def publish_then_interrupt(staged, destination):
                        link(staged, destination)
                        raise InterruptedError()

                    with patch("app.operations.pilot.os.link", side_effect=publish_then_interrupt):
                        with self.assertRaisesRegex(restore.RestoreRejected, "publication_failed"):
                            self.fx.restore(fx, manifest, wire)
                    self.assertEqual(self.store.inspect(case, fx.lab, manifest), "publication_possible_investigate")
                    expected = ("RESTORING", "OUTCOME_UNKNOWN")
                self.assertTrue(fx.lab.destination.exists())
                states = tuple(row[2] for row in self.store.export()["events"] if row[1] == case)
                self.assertEqual(states[-2:], expected)
                with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
                    self.fx.restore(fx, manifest, wire)

    def test_interrupted_final_events_never_return_a_writer(self):
        for phase, expected in (("PUBLISHED", "publication_possible_investigate"),
                                ("ADMITTED", "published_without_admission")):
            with self.subTest(phase=phase):
                fx, manifest = self.fx.fixture()
                envelope = self.envelope()
                wire = journal.canonical(envelope)
                original = self.store._transition

                def interrupt(case, state, now, **evidence):
                    if state == phase:
                        raise InterruptedError("synthetic interruption before journal event")
                    original(case, state, now, **evidence)

                with patch.object(self.store, "_transition", side_effect=interrupt):
                    with self.assertRaises(InterruptedError):
                        self.fx.restore(fx, manifest, wire)
                case = envelope["claims"]["case_id"]
                self.assertEqual(self.reopen().inspect(case, fx.lab, manifest), expected)
                with self.assertRaisesRegex(journal.TrustRejected, "replayed_decision"):
                    self.fx.restore(fx, manifest, wire)

    def test_signed_success_and_preconsume_failure(self):
        fx, manifest = self.fx.fixture()
        envelope = self.envelope()
        invalid = copy.deepcopy(envelope)
        invalid["signatures"].pop()
        with self.assertRaisesRegex(journal.TrustRejected, "required_approvals_missing"):
            self.fx.restore(fx, manifest, journal.canonical(invalid))
        self.assertEqual(self.store.export()["event_range"], [0, 0])
        result, writer = self.fx.restore(fx, manifest, journal.canonical(envelope))
        case = envelope["claims"]["case_id"]
        self.assertEqual(self.reopen().inspect(case, fx.lab, manifest), "historically_admitted")
        report = self.reopen().export()
        self.assertEqual([r[2] for r in report["events"]], ["PREPARED", "CONSUMED", "RESTORING", "PUBLISHED", "ADMITTED"])
        self.assertTrue(journal.verify_export(report, report["checkpoint"]))
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            fx.lab.issue_writer()
        token = writer.login("owner@example.test", fx.password)
        balance = writer.get_balance(token, fx.business, fx.customer)
        self.assertEqual(balance.as_integer_ratio(), (3749, 50))
        self.evidence = {"export": report, "preserved_balance_kobo": 7498, "recovery": result["snapshot"]["recovery"]}
