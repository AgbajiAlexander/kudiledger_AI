import json
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
from unittest.mock import patch

from app.operations.mapping_catchup import fingerprint
from app.operations.pilot import backup_database
from app.services.financial_authorization import FinancialCapability, require_financial_permission
from tests import case_recovery_investigation as investigation
from tests import test_fence_restore_admission as fixtures
from tests.admission_crypto import canonical, openssl, sign


class TestCaseRecoveryInvestigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory(prefix="kld-case-review-key-")
        cls.addClassCleanup(folder.cleanup)
        cls.private = Path(folder.name) / "review.pem"
        if openssl("genpkey", "-algorithm", "ED25519", "-out", cls.private).returncode:
            raise RuntimeError("Synthetic review key unavailable")
        public = openssl("pkey", "-pubout", "-outform", "DER", "-in", cls.private)
        if public.returncode:
            raise RuntimeError("Synthetic review key unavailable")
        cls.public = public.stdout

    def setUp(self):
        self.fx = fixtures.TestFenceRestoreAdmission()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.seed_and_fence()
        folder = TemporaryDirectory(prefix="kld-case-investigation-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = 1_800_000_000
        self.app = investigation.CaseInvestigation._initialize(self.root, lambda: self.now)
        self.operator, self.token = self.app._provision("operator")
        self.reviewer, _ = self.app._provision("reviewer", public_key=self.public)
        self.scope = self.snapshot()

    def snapshot(self, attempt=None):
        self.app.snapshot.unlink(missing_ok=True)
        digest = backup_database(self.fx.path, self.app.snapshot)["sha256"]
        return investigation.Scope(self.fx.org, self.fx.branch, str(attempt or self.fx.attempt_id), digest)

    def approval(self, case_id, scope=None, **changes):
        claims = {"case_id": case_id, "operator": self.operator, "approver": self.reviewer,
                  "approval_id": str(uuid4()), "scope": investigation.asdict(scope or self.scope),
                  "issued_at": self.now, "expires_at": self.now + 60, "version": 1,
                  "authority": investigation.AUTHORITY, "algorithm": "Ed25519", **changes}
        signature = sign(self.private, investigation.DOMAIN + canonical(claims)).hex()
        return canonical({"claims": claims, "signature": signature})

    def approved(self, scope=None):
        case = self.app.request_case(self.token, scope or self.scope)
        self.app.approve(case, self.approval(case, scope))
        return case

    def recorded(self):
        return self.app._audit_export()

    def deny(self, case, reason, token=None, assertion=None):
        with self.assertRaisesRegex(investigation.AccessDenied, "^investigation_denied$"):
            self.app.investigate(self.token if token is None else token, case, assertion=assertion)
        self.assertEqual(self.recorded()["events"][-1]["outcome"], reason)

    def test_exact_case_minimal_result_and_revoked_initiator(self):
        actor = self.fx.fx.fx.staff["MANAGER"][0]["user_id"]
        self.ledger.revoke_staff_branch(self.fx.owner, self.fx.org, actor, self.fx.branch)
        scope = self.snapshot()
        case = self.approved(scope)
        before = fingerprint(self.app.snapshot)
        source_before = fingerprint(self.fx.path)
        result = self.app.investigate(self.token, case)
        self.assertEqual(set(result), {"case_id", "classification", "committed_match", "snapshot_sha256",
                                      "verified_at", "audit_id"})
        self.assertEqual(result["classification"], "committed_match")
        self.assertTrue(result["committed_match"])
        wire = canonical(result).decode()
        for excluded in (self.fx.committed_id, str(self.fx.attempt_id), self.fx.customer, self.token, self.fx.branch):
            self.assertNotIn(excluded, wire)
        self.assertEqual(fingerprint(self.app.snapshot), before)
        self.assertEqual(fingerprint(self.fx.path), source_before)
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            with self.assertRaises(PermissionError):
                require_financial_permission(db, self.fx.fx.manager, self.fx.org, self.fx.branch,
                                             FinancialCapability.RECOVERY_READ_OWN)
            self.assertEqual(db.execute("SELECT count(*) FROM recovery_attempts").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM recovery_operator_audit").fetchone()[0], 1)
        self.assertEqual(self.ledger.get_balance(self.fx.owner, self.fx.business, self.fx.customer).as_integer_ratio(),
                         (3749, 50))
        report = self.recorded()
        self.assertEqual([record["decision"] for record in report["events"][-2:]], ["reserved", "completed"])
        self.evidence = {"result": result, "audit_head": report["head"], "balance_kobo": 7498,
                         "recovery_records": 3, "snapshot_and_source_preserved": True}

    def test_credentials_roles_revocation_and_case_lifecycle(self):
        case = self.app.request_case(self.token, self.scope)
        self.deny(case, "case_requested")
        wire = self.approval(case)
        self.app.approve(case, wire)
        with self.assertRaises(investigation.AccessDenied):
            self.app.approve(case, wire)
        self.assertEqual(self.recorded()["events"][-1]["outcome"], "approval_already_used")
        # Includes missing, forged operator ID, established owner/legacy operator and actual staff sessions.
        for identity in ("", self.operator, self.fx.owner, self.fx.fx.manager, self.fx.fx.cashier,
                         self.fx.fx.fx.staff["ACCOUNTANT"][1]):
            with self.subTest(identity=bool(identity)):
                self.deny(case, "unknown_operator", token=identity)
        _, disabled = self.app._provision("operator", status="disabled")
        self.deny(case, "operator_disabled", token=disabled)
        reviewer_other, other = self.app._provision("other")
        self.assertNotEqual(reviewer_other, self.reviewer)
        self.deny(case, "operator_role_denied", token=other)
        _, another = self.app._provision("operator")
        self.deny(case, "case_unavailable", token=another)
        self.app._end_case(case)
        self.app = investigation.CaseInvestigation(self.root, lambda: self.now)
        self.deny(case, "case_closed")
        fresh = self.approved()
        self.app._end_case(fresh, revoke=True)
        self.deny(fresh, "case_revoked")
        last = self.approved()
        self.app._revoke_principal(self.operator)
        self.app = investigation.CaseInvestigation(self.root, lambda: self.now)
        self.deny(last, "operator_revoked")

    def test_signed_approval_denies_self_unknown_wrong_role_and_invalid_claims(self):
        case = self.app.request_case(self.token, self.scope)
        wrong_role, _ = self.app._provision("other", public_key=self.public)
        revoked, _ = self.app._provision("reviewer", public_key=self.public, status="revoked")
        wires = [
            (self.approval(case, approver=self.operator), "self_approval"),
            (self.approval(case, approver=str(uuid4())), "untrusted_approver"),
            (self.approval(case, approver=wrong_role), "untrusted_approver"),
            (self.approval(case, approver=revoked), "untrusted_approver"),
            (self.approval(case, version=2), "unsupported_approval"),
            (self.approval(case, algorithm="HS256"), "unsupported_approval"),
            (self.approval(case, issued_at=self.now + 6), "approval_outside_window"),
            (self.approval(case, expires_at=self.now), "approval_outside_window"),
            (self.approval(case, operator=str(uuid4())), "approval_binding_mismatch"),
            (self.approval(case, replace(self.scope, organization_id=self.fx.fx.fx.other_org)), "approval_binding_mismatch"),
            (self.approval(case, replace(self.scope, branch_id=self.fx.business)), "approval_binding_mismatch"),
            (self.approval(case, replace(self.scope, attempt_id=str(uuid4()))), "approval_binding_mismatch"),
            (self.approval(case, replace(self.scope, snapshot_sha256="a" * 64)), "approval_binding_mismatch"),
            (self.approval(case, replace(self.scope, operation="list_attempts")), "invalid_approval"),
            (self.approval(case) + b" ", "invalid_approval"),
        ]
        changed = json.loads(self.approval(case))
        changed["claims"]["approval_id"] = str(uuid4())
        wires.append((canonical(changed), "invalid_signature"))
        for wire, reason in wires:
            with self.subTest(reason=reason):
                with self.assertRaises(investigation.AccessDenied):
                    self.app.approve(case, wire)
                self.assertEqual(self.recorded()["events"][-1]["outcome"], reason)
        self.deny(case, "case_requested")
        self.app.approve(case, self.approval(case))
        self.app._revoke_principal(self.reviewer)
        self.deny(case, "untrusted_approver")

    def test_scope_substitution_and_enumeration_are_denied_before_snapshot(self):
        case = self.approved()
        with patch.object(self.app, "_read_result", side_effect=AssertionError("must not query snapshot")):
            for field, value in (("organization_id", self.fx.fx.fx.other_org),
                                 ("branch_id", self.fx.business), ("attempt_id", str(uuid4())),
                                 ("snapshot_sha256", "f" * 64), ("operation", "write_or_list")):
                with self.subTest(field=field):
                    self.deny(case, f"wrong_{field}", assertion=replace(self.scope, **{field: value}))
            self.deny(str(uuid4()), "case_unavailable")
            self.deny("*", "case_unavailable")
        mismatched = replace(self.scope, organization_id=self.fx.fx.fx.other_org)
        self.deny(self.approved(mismatched), "snapshot_scope_missing")
        self.now += 61
        self.deny(case, "approval_outside_window")

    def test_snapshot_replacement_corruption_and_unresolved_outcomes(self):
        case = self.approved()
        duplicate = self.root / "substitute.sqlite"
        duplicate.write_bytes(self.app.snapshot.read_bytes())
        os.replace(duplicate, self.app.snapshot)
        self.deny(case, "snapshot_replaced")
        scope = self.snapshot(attempt=self.fx.pending_recovery)
        unknown = self.app.investigate(self.token, self.approved(scope))
        self.assertEqual((unknown["classification"], unknown["committed_match"]), ("unresolved_or_missing", False))
        with self.ledger.connect() as db:
            db.execute("UPDATE recovery_attempts SET payload='[]' WHERE id=?", (str(self.fx.attempt_id),))
        scope = self.snapshot()
        inconsistent = self.app.investigate(self.token, self.approved(scope))
        self.assertEqual((inconsistent["classification"], inconsistent["committed_match"]), ("inconsistent", False))
        self.app.snapshot.write_bytes(b"synthetic corrupt backup")
        scope = replace(scope, snapshot_sha256=fingerprint(self.app.snapshot))
        self.deny(self.approved(scope), "snapshot_corrupt")

    def test_snapshot_identity_change_during_read_does_not_disclose_success(self):
        case = self.approved()
        real = self.app._read_result

        def read_after_replacement(scope, snapshot):
            result = real(scope, snapshot)
            replacement = self.root / "after-check.sqlite"
            replacement.write_bytes(self.app.snapshot.read_bytes())
            os.replace(replacement, self.app.snapshot)
            return result

        with patch.object(self.app, "_read_result", side_effect=read_after_replacement):
            self.deny(case, "snapshot_replaced")

    def test_revocation_after_reservation_denies_opening_snapshot(self):
        case = self.approved()

        @contextmanager
        def revoke_in_staging(**kwargs):
            with TemporaryDirectory(**kwargs) as folder:
                self.app._revoke_principal(self.operator)
                yield folder

        with patch.object(investigation, "TemporaryDirectory", side_effect=revoke_in_staging):
            with patch.object(self.app, "_verified_copy", side_effect=AssertionError("must not open snapshot")):
                self.deny(case, "operator_revoked")

    def test_current_grants_rechecked_before_verification_and_after_read(self):
        for phase, reason in (("before_read", "case_revoked"), ("expired_before_read", "approval_outside_window"),
                              ("before_disclosure", "operator_revoked")):
            with self.subTest(phase=phase):
                case = self.approved()
                entered, proceed = Event(), Event()
                attribute = "_read_result" if phase == "before_disclosure" else "_verified_copy"
                original = getattr(self.app, attribute)

                def pause(*args):
                    result = original(*args)
                    entered.set()
                    if not proceed.wait(10):
                        raise AssertionError("Test barrier was not released")
                    return result

                with ThreadPoolExecutor(max_workers=1) as executor, patch.object(self.app, attribute, side_effect=pause):
                    future = executor.submit(self.app.investigate, self.token, case)
                    try:
                        self.assertTrue(entered.wait(10))
                        if phase == "before_read":
                            self.app._end_case(case, revoke=True)
                        elif phase == "expired_before_read":
                            self.now += 61
                        else:
                            self.app._revoke_principal(self.operator)
                    finally:
                        proceed.set()
                    with self.assertRaises(investigation.AccessDenied):
                        future.result(timeout=10)
                self.assertEqual(self.recorded()["events"][-1]["outcome"], reason)

    def test_snapshot_authorizer_denies_modifications_and_attachment(self):
        case = self.approved()
        before = fingerprint(self.app.snapshot)
        for statement in (
            "INSERT INTO recovery_attempts DEFAULT VALUES", "UPDATE recovery_attempts SET stage='saved'",
            "DELETE FROM recovery_attempts", "DROP TABLE recovery_attempts", "CREATE TABLE forbidden (id)",
            "ATTACH DATABASE ':memory:' AS other", "PRAGMA query_only=OFF", "COMMIT",
            "UPDATE sales SET total_kobo=0", "SELECT * FROM users",
        ):
            with self.subTest(statement=statement):
                def attempt_write(ledger, db, *scope):
                    db.execute(statement)

                with patch.object(investigation, "verify_gated_attempt_snapshot", side_effect=attempt_write):
                    self.deny(case, "unauthorized_snapshot_write")
        self.assertEqual(fingerprint(self.app.snapshot), before)

    def test_audit_failure_prevents_read_or_disclosure_and_tamper_is_detected(self):
        case = self.approved()
        real = self.app._audit

        def incomplete(*args):
            if args[-2] == "completed":
                raise investigation.AuditUnavailable("synthetic interrupted completion")
            return real(*args)

        with patch.object(self.app, "_audit", side_effect=investigation.AuditUnavailable("synthetic unavailable")):
            with patch.object(self.app, "_read_result", side_effect=AssertionError("snapshot read without reservation")):
                with self.assertRaises(investigation.AuditUnavailable):
                    self.app.investigate(self.token, case)
        with patch.object(self.app, "_audit", side_effect=incomplete):
            with self.assertRaises(investigation.AuditUnavailable):
                self.app.investigate(self.token, case)
        self.assertEqual(self.recorded()["events"][-1]["decision"], "reserved")
        with closing(sqlite3.connect(self.app.controls)) as db, db:
            for verb in ("UPDATE access_audit SET payload='{}'", "DELETE FROM access_audit"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(verb)
            db.execute("DROP TRIGGER access_audit_no_update")
            db.execute("UPDATE access_audit SET payload='{}' WHERE sequence=1")
        with self.assertRaisesRegex(investigation.AuditUnavailable, "audit_chain_invalid"):
            self.app.investigate(self.token, case)
        self.app.controls.unlink()
        with self.assertRaisesRegex(investigation.AuditUnavailable, "audit_unavailable"):
            self.app.investigate(self.token, case)
