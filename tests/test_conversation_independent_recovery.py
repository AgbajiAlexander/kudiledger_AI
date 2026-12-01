import json
import shutil
import subprocess
import sys
import unittest
from uuid import uuid4

from app.conversation.durable import _file_digest
from tests import test_conversation_cross_host_recovery as fixtures
from tests.admission_crypto import canonical, sha
from tests.conversation_archive_restoration import prepare_restoration
from tests.conversation_cross_host_trust import QUORUM, STALE, TRANSITION, UNAVAILABLE
from tests.conversation_identity import ZERO, VerificationError, checked_wire, parse
from tests.conversation_independent_retention import RETAIN, RetentionJournal
from tests.conversation_recovery_exercise import exercise
from tests.conversation_trust_envelope import digest


CHILD = """
import json, os, sys
from tests.conversation_independent_retention import RetentionJournal
d = json.load(sys.stdin)
owner = RetentionJournal(d["path"], d["anchor"], d["identity"], bytes.fromhex(d["public"]), d["private"])
if d["phase"] == "before":
    original = owner._insert
    def stop(*args):
        original(*args)
        os._exit(101)
    owner._insert = stop
owner.retain(d["records"], d["anchor"]["head"], d["expected"])
os._exit(102)
"""


class TestIndependentRecoveryExercise(unittest.TestCase):
    def setUp(self):
        f = fixtures.TestCrossHostRootRecovery()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.initial()
        self.f = f
        self.before = _file_digest(f.ledger)

    def tearDown(self):
        self.assertEqual(_file_digest(self.f.ledger), self.before)

    def retained(self):
        f = self.f
        private, public = f.fx.fx.key("independently-retained")
        journal = RetentionJournal(f.path / "outside.sqlite", f.anchor, str(uuid4()), public, private)
        journal.initialize()
        return journal

    def test_independent_pin_commit_exits_exact_retry_and_stale_copy(self):
        f = self.f
        journal = self.retained()
        data = dict(path=str(journal.path), identity=journal.identity, public=journal.public.hex(),
                    private=str(journal.private), records=f.archive.records(), anchor=f.anchor, expected=ZERO)
        for phase, expected in (("before", 101), ("after", 102)):
            child = subprocess.run([sys.executable, "-c", CHILD], input=json.dumps({**data, "phase": phase}),
                                   capture_output=True, text=True, timeout=55, check=False)
            self.assertEqual(child.returncode, expected, child.stderr)
            with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
                journal.current(ZERO)
        first = journal.retain(f.archive.records(), f.head, ZERO)
        self.assertEqual(journal.current(sha(first)), first)
        prior = f.path / "older-retention.sqlite"
        shutil.copyfile(journal.path, prior)
        f.declared()
        second = journal.retain(f.archive.records(), f.head, sha(first))
        self.assertEqual(second["body"]["previous"], sha(first))
        old = RetentionJournal(prior, f.anchor, journal.identity, journal.public)
        with self.assertRaisesRegex(VerificationError, STALE):
            old.current(sha(second))
        forged = RetentionJournal(journal.path, f.anchor, journal.identity, journal.public,
                                  private=f.fx.credentials["producer"].private)
        # A new coordinator head requires a signature from the independently pinned retainer.
        f.store(f.approved())
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            forged.retain(f.archive.records(), f.head, sha(second))
        self.assertEqual(journal.current(sha(second)), second)

    def write_public(self):
        f = self.f
        anchor, archive = f.path / "anchor.json", f.path / "archive.json"
        anchor.write_bytes(canonical(f.anchor))
        archive.write_bytes(f.archive_bytes())
        return ["--archive", str(archive), "--anchor", str(anchor), "--anchor-sha256", digest(anchor.read_bytes())]

    def cli(self, verb, arguments, expected):
        result = subprocess.run([sys.executable, "-m", "tests.run_independent_recovery", verb, *map(str, arguments)],
                                capture_output=True, text=True, timeout=65, check=False)
        self.assertEqual(json.loads(result.stdout)["status"], expected, result.stderr)
        self.assertEqual(result.returncode, 0 if expected in {"REQUESTED", "APPROVAL_SIGNED", "QUORUM_VERIFIED", "RETAINED",
                                                              "RESTORATION_RETAINED", "STAGED_RESTORATION_VERIFIED"} else 1)

    def test_quorum_cli_scopes_keys_and_blocks_delayed_signing_after_closure(self):
        f = self.f
        f.declared()
        inputs = self.write_public()
        replacement = f.path / "replacement.der"
        replacement.write_bytes(f.new_public)
        claim = f.path / "claim.json"
        self.cli("request-root", [*inputs, "--replacement-public", replacement, "--output", claim], "REQUESTED")
        request = [*inputs, "--claim", claim]
        self.cli("verify-quorum", request, QUORUM)
        approvals = []
        for index, (identity, private) in enumerate(f.approvers.items()):
            if index == 1:
                withheld = private.with_suffix(".withheld")
                private.rename(withheld)
                try:
                    self.cli("approve-root", [*request, "--identity", identity, "--own-signing-key", private,
                                              "--output", f.path / "unreachable.json"], "EXERCISE_UNAVAILABLE")
                    self.cli("verify-quorum", [*request, *approvals[0]], QUORUM)
                finally:
                    withheld.rename(private)
            signed = f.path / (identity + ".json")
            self.cli("approve-root", [*request, "--identity", identity, "--own-signing-key", private,
                                      "--output", signed], "APPROVAL_SIGNED")
            approvals.append(["--approval", signed])
        self.cli("verify-quorum", [*request, *approvals[0]], QUORUM)
        self.cli("verify-quorum", [*request, *approvals[0], *approvals[0]], QUORUM)
        self.cli("verify-quorum", [*request, *approvals[0], *approvals[2]], "QUORUM_VERIFIED")
        self.cli("verify-quorum", [*request, *sum(approvals, [])], "QUORUM_VERIFIED")
        identity, other = list(f.approvers)[:2]
        self.cli("approve-root", [*request, "--identity", identity, "--own-signing-key", f.approvers[other],
                                  "--output", f.path / "forged.json"], "SIGNATURE_INVALID")
        f.store(f.approved())
        f.store(f.activation())
        f.resume()
        self.cli("verify-quorum", [*self.write_public(), "--claim", claim, *approvals[0], *approvals[2]], TRANSITION)

    def test_retain_cli_rejects_anchor_replacement_and_unsafe_output(self):
        f = self.f
        owner = self.retained()
        public = f.path / "retainer.der"
        public.write_bytes(owner.public)
        signed = f.path / "receipt.json"
        inputs = self.write_public()
        args = ["--store", owner.path, "--retainer-public", public, "--retainer-sha256", digest(owner.public),
                "--identity", owner.identity, "--expected", ZERO, "--own-signing-key", owner.private,
                "--output", signed]
        self.cli("retain", [*inputs[:-1], ZERO, *args], "UNTRUSTED_SIGNER")
        self.cli("retain", [*inputs, *args[:-1], "recovery/../signature.json"], "UNSAFE_PATH")
        self.cli("retain", [*inputs, *args], "RETAINED")
        event = parse(signed.read_bytes())
        self.assertEqual(owner.current(sha(event)), event)
        self.cli("retain", [*inputs, *args], "RETAINED")

    def test_portable_restoration_requires_current_retention_and_audit(self):
        f = self.f
        holder = self.retained()
        inputs = self.write_public()
        approval = f.path / "restore-approval.json"
        approval.write_bytes(canonical(prepare_restoration(f.ceremony, f.archive, f.policy, f.head, str(uuid4()))))
        audit, accepted = f.path / "now-audit.sqlite", f.path / "accepted.json"
        prefix = [*inputs, "--candidate", f.archive.path, "--approval", approval, "--audit-store", audit]
        self.cli("record-restoration", [*prefix, "--expected", ZERO, "--own-signing-key", f.archive.private,
                                        "--output", accepted], "RESTORATION_RETAINED")
        public = f.path / "retainer.der"
        public.write_bytes(holder.public)
        receipt = f.path / "retained.json"
        self.cli("retain", [*inputs, "--store", holder.path, "--retainer-public", public,
                             "--retainer-sha256", digest(holder.public), "--identity", holder.identity,
                             "--expected", ZERO, "--own-signing-key", holder.private, "--output", receipt,
                             "--restoration-audit", audit, "--audit-head", digest(accepted.read_bytes())], "RETAINED")
        args = [*prefix, "--retainer-public", public, "--retainer-sha256", digest(holder.public),
                "--retainer-identity", holder.identity, "--retention", receipt, "--retention-sha256"]
        self.cli("check-restoration", [*args, ZERO], "UNTRUSTED_SIGNER")
        self.cli("check-restoration", [*args, digest(receipt.read_bytes())], "STAGED_RESTORATION_VERIFIED")

    def test_report_is_redacted_and_references_authenticated_retained_commitments(self):
        result = exercise()
        encoded = canonical(result)
        self.assertEqual(encoded, canonical(parse(encoded)))
        self.assertNotIn(b"PRIVATE KEY", encoded)
        self.assertNotIn(b".sqlite", encoded)
        self.assertNotIn(b"example.test", encoded)
        report = result["report"]
        self.assertTrue(report["financial_bytes_unchanged"])
        self.assertEqual(report["boundaries"]["cross_host"], "NOT_VERIFIED")
        self.assertTrue(all(item["expected"] == item["observed"] and item["ledger_bytes_unchanged"]
                            for item in report["scenarios"]))
        evidence = result["evidence"]
        retainer = bytes.fromhex(evidence["retainer_public"])
        first, restored, last = evidence["retention"]
        self.assertEqual(sha(first), report["references"]["initial_retention"])
        self.assertEqual(sha(last), report["references"]["final_retention"])
        self.assertEqual(checked_wire(last, retainer, RETAIN)["previous"], sha(restored))
