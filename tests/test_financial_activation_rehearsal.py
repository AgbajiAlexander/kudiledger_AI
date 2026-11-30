import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import uuid4

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.api import branch_writes
from app.api.main import create_app
from app.db.staff_migration import migrate_staff_invitations
from app.db.staff_permissions_migration import migrate_staff_permissions
from app.operations.migration_reconciliation import _metrics, _open_snapshot
from app.operations.pilot import backup_database, restore_database, verify_database
from app.operations.tenant_readiness import verify_tenant_readiness
from app.services.recovery import RecoveryNotFound
from app.services.telemetry import StagingLedger
from tests import test_branch_writes as fixtures


class TestFinancialActivationRehearsal(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestGatedBranchWrites()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.path = self.fx.fx.path
        self.root = self.path.parent
        self.org = self.fx.fx.org
        self.branch = self.fx.fx.branch
        self.default = self.fx.fx.default

    def snapshot_metrics(self, path):
        with closing(_open_snapshot(path)) as db:
            metrics = _metrics(db)
            metrics["staff_audit_counts"] = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                                             for table in ("staff_invitation_audit", "staff_permission_audit")}
            return metrics

    def test_rehearse_restore_preserves_financial_snapshot_and_replay(self):
        migrate_staff_invitations(self.path)
        migrate_staff_permissions(self.path)
        old_data = self.fx.fx
        customer = old_data.foreign_customer
        self.ledger.reverse_unpaid_sale(self.fx.owner, self.default, old_data.foreign_sale,
                                       "SYNTH-REV", "Synthetic reversal rehearsal", confirmed=True)
        self.ledger.add_sale(self.fx.owner, self.default, customer, "SYNTH-CREDIT", "100.01", "20.01", confirmed=True)
        self.ledger.add_repayment(self.fx.owner, self.default, customer, "SYNTH-REPAY", "5.01", confirmed=True)
        self.ledger.adjust_customer_balance(self.fx.owner, self.default, customer, "SYNTH-ADJ", "-0.01",
                                            "Synthetic adjustment rehearsal", confirmed=True)
        self.ledger.record_expense(self.fx.owner, self.default, "SYNTH-EXPENSE", "Travel",
                                   "Synthetic restore rehearsal", "1.01", confirmed=True)
        legacy = dict(customer_id=customer, reference="LEGACY-PREPARED", total="1.01", paid="0", confirmed=True)
        conflict = self.ledger.prepare_recovery(self.fx.owner, self.default, "sale",
                                                {**legacy, "reference": "SYNTH-CREDIT"})
        self.ledger.submit_recovery(self.fx.owner, self.default, conflict["id"])
        self.ledger.set_recovery_operator(self.default, "owner@example.test", enabled=True)
        self.ledger.decide_recovery(
            self.fx.owner, self.default, conflict["id"], decision="release_failed", evidence_type="ledger_conflict",
            evidence_reference="SYNTH-AUDIT", evidence_notes="Synthetic conflict and audit preservation.", confirmed=True,
        )
        self.ledger.prepare_recovery(self.fx.owner, self.default, "sale", legacy)
        self.ledger.issue_staff_invitation(self.fx.owner, self.org, "pending@example.test", [(self.branch, "CASHIER")])
        self.ledger.change_staff_branch_role(self.fx.owner, self.org, old_data.staff["ACCOUNTANT"][0]["user_id"],
                                             self.branch, "MANAGER")
        attempts = {}
        for actor in (self.fx.manager, self.fx.cashier):
            attempt = uuid4()
            payload = self.fx.sale("GATED-" + str(len(attempts)))
            result = self.fx.request("POST", "/sales", token=actor, attempt=attempt, payload=payload)
            self.assertEqual(result.status_code, 201, result.text)
            attempts[actor] = (attempt, payload, result.json())
        with self.ledger.connect() as db:
            db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?", (
                self.org, old_data.staff["CASHIER"][0]["user_id"],
            ))
        before = self.root / "verified-backup.sqlite"
        restored = self.root / "restored.sqlite"
        backup = backup_database(self.path, before)
        self.assertTrue(verify_tenant_readiness(before)["passed"])
        self.assertEqual(verify_database(before), backup)
        metrics = self.snapshot_metrics(before)
        # This effect occurs after the backup and must be reconciled before resuming.
        later = self.fx.request("POST", "/expenses", token=self.fx.manager, payload=self.fx.expense())
        self.assertEqual(later.status_code, 201)
        restore_database(before, restored, backup["sha256"])
        self.assertTrue(verify_tenant_readiness(restored)["passed"])
        self.assertEqual(verify_database(restored)["counts"], backup["counts"])
        expected = {**metrics, "staff_audit_counts": {**metrics["staff_audit_counts"], "staff_invitation_audit": 2}}
        self.assertEqual(self.snapshot_metrics(restored), expected)
        replica = StagingLedger(restored)
        self.assertFalse(replica.is_active_session(self.fx.manager))
        new_manager = replica.login("manager@example.test", old_data.password)
        new_cashier = replica.login("cashier@example.test", old_data.password)
        with replica.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM staff_invitations WHERE revoked_at IS NOT NULL").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM expenses WHERE id=?", (later.json()["id"],)).fetchone()[0], 0)
            for table in ("recovery_attempts", "recovery_operator_audit", "account_security_audit", "staff_permission_audit"):
                with closing(_open_snapshot(before)) as original:
                    self.assertEqual([tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")],
                                     original.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall())
        app = create_app(restored)
        app.include_router(branch_writes.branch_write_router(replica))
        with TestClient(app) as client:
            for previous, renewed, status in ((self.fx.manager, new_manager, 201), (self.fx.cashier, new_cashier, 403)):
                attempt, payload, saved = attempts[previous]
                denied = self.fx.request("POST", "/sales", token=previous, attempt=attempt, payload=payload, client=client)
                self.assertEqual(denied.status_code, 403)
                replay = self.fx.request("POST", "/sales", token=renewed, attempt=attempt, payload=payload, client=client)
                self.assertEqual(replay.status_code, status, replay.text)
                if status == 201:
                    self.assertEqual(replay.json(), saved)
        self.assertEqual(replica.get_balance(replica.login("owner@example.test", old_data.password),
                                             self.default, customer).as_integer_ratio(), (3749, 50))
        self.evidence = {"mapping": verify_tenant_readiness(before), "snapshot": metrics,
                         "restored": self.snapshot_metrics(restored), "post_backup_missing_expenses": 1}

    def test_corrupt_and_missing_evidence_never_authorizes_a_second_effect(self):
        attempt = uuid4()
        result = self.fx.request("POST", "/sales", attempt=attempt, payload=self.fx.sale())
        self.assertEqual(result.status_code, 201)
        with self.ledger.connect() as db:
            original = db.execute("SELECT payload FROM recovery_attempts WHERE id=?", (str(attempt),)).fetchone()[0]
        for malformed in ("[", "[]", json.dumps({**json.loads(original), "_transaction_id": str(uuid4())}),
                          json.dumps({**json.loads(original), "total": "99.01"})):
            with self.subTest(payload_kind=type(malformed).__name__), self.ledger.connect() as db:
                db.execute("UPDATE recovery_attempts SET payload=? WHERE id=?", (malformed, str(attempt)))
            response = self.fx.request("GET", f"/recovery/{attempt}")
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.fx.request("POST", "/sales", attempt=attempt, payload=self.fx.sale()).status_code, 409)
        # Fixture models missing evidence, not an application deletion path.
        with self.ledger.connect() as db:
            db.execute("DELETE FROM recovery_attempts WHERE id=?", (str(attempt),))
        self.assertEqual(self.fx.request("GET", f"/recovery/{attempt}").status_code, 404)
        self.assertEqual(self.fx.request("POST", "/sales", attempt=attempt, payload=self.fx.sale()).status_code, 400)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sales WHERE business_id=?", (self.branch,)).fetchone()[0], 1)

    def test_legacy_cleanup_and_operator_cannot_touch_gated_evidence(self):
        attempt = uuid4()
        customer = self.fx.fx.foreign_customer
        posted = self.fx.request("POST", "/sales", branch=self.default, attempt=attempt,
                                 payload=self.fx.sale("GATED-OWNER", customer_id=customer))
        self.assertEqual(posted.status_code, 201)
        for index in range(11):
            row = self.ledger.prepare_recovery(self.fx.owner, self.default, "sale", {
                "customer_id": customer, "reference": f"LEGACY-{index}", "total": "1.01", "paid": "0", "confirmed": True,
            })
            result = self.ledger.submit_recovery(self.fx.owner, self.default, row["id"])
            self.ledger.acknowledge_recovery(self.fx.owner, self.default, row["id"], result["transaction_id"])
        visible = self.ledger.list_recovery(self.fx.owner, self.default)
        self.assertEqual(len(visible), 10)
        self.assertNotIn(str(attempt), {item["id"] for item in visible})
        self.assertEqual(self.fx.request("GET", f"/recovery/{attempt}", branch=self.default).status_code, 200)
        self.ledger.set_recovery_operator(self.default, "owner@example.test", enabled=True)
        with self.ledger.connect() as db:
            db.execute("UPDATE recovery_attempts SET stage='saved' WHERE id=?", (str(attempt),))
        self.assertEqual(self.ledger.list_operator_recovery(self.fx.owner, self.default), [])
        with self.assertRaises(RecoveryNotFound):
            self.ledger.decide_recovery(
                self.fx.owner, self.default, str(attempt), decision="confirm_committed", evidence_type="ledger_match",
                evidence_reference="SYNTH-AUDIT", evidence_notes="Synthetic evidence isolation rehearsal.", confirmed=True,
            )
        self.assertEqual(self.ledger.operator_recovery_audit(self.fx.owner, self.default, str(attempt)), [])
        with self.assertRaises(RecoveryNotFound):
            self.ledger.clear_recovery(self.fx.owner, self.default, str(attempt))

    def test_response_lost_and_simultaneous_conflicting_payloads(self):
        app = create_app(self.path)
        app.include_router(branch_writes.branch_write_router(self.ledger))

        @app.middleware("http")
        async def suppress_response(request, call_next):
            response = await call_next(request)
            if request.method == "POST" and response.status_code == 201:
                return JSONResponse({"detail": "Synthetic lost response"}, status_code=503)
            return response

        attempt = uuid4()
        with TestClient(app) as broken:
            result = self.fx.request("POST", "/sales", attempt=attempt, payload=self.fx.sale("LOST"), client=broken)
            self.assertEqual(result.status_code, 503)
        recovered = self.fx.request("GET", f"/recovery/{attempt}")
        self.assertEqual(recovered.json()["status"], "committed")
        retry = self.fx.request("POST", "/sales", attempt=attempt, payload=self.fx.sale("LOST"))
        self.assertEqual(retry.json()["id"], recovered.json()["id"])
        shared = uuid4()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda total: self.fx.request(
                "POST", "/sales", attempt=shared, payload=self.fx.sale("COLLISION", total=total),
            ).status_code, ("1.01", "1.02")))
        self.assertCountEqual(outcomes, [201, 409])
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sales WHERE business_id=?", (self.branch,)).fetchone()[0], 2)

    def test_mapping_verifier_and_mixed_schema_boundaries(self):
        for version, migrate in ((1, None), (2, migrate_staff_invitations), (3, migrate_staff_permissions)):
            with self.subTest(version=version):
                if migrate:
                    migrate(self.path)
                path = self.root / f"v{version}.sqlite"
                backup_database(self.path, path)
                self.assertTrue(verify_tenant_readiness(path)["passed"])
                # Existing compatibility provisioning reproduces the unmapped-writer risk.
                StagingLedger(path).register_owner("Unmapped synthetic", "legacy@example.test", self.fx.fx.password)
                report = verify_tenant_readiness(path)
                self.assertFalse(report["passed"])
                self.assertEqual(report["issues"]["unmapped_businesses"], 1)

        future = self.root / "unsupported.sqlite"
        backup_database(self.path, future)
        with closing(sqlite3.connect(future)) as db, db:
            db.execute("INSERT INTO kudiledger_schema_versions(version) VALUES (99)")
        self.assertFalse(verify_tenant_readiness(future)["schema_ready"])

        path = self.root / "structural-drift.sqlite"
        backup_database(self.path, path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE branches SET is_default=0 WHERE id=?", (self.default,))
            db.execute("DELETE FROM organization_memberships WHERE organization_id=? AND user_id=?",
                       (self.org, self.fx.fx.owner[0]["user_id"]))
            db.execute("CREATE TABLE assignments_copy AS SELECT * FROM branch_assignments")
            db.execute("DROP TABLE branch_assignments")
            db.execute("ALTER TABLE assignments_copy RENAME TO branch_assignments")
            db.execute("INSERT INTO branch_assignments SELECT * FROM branch_assignments LIMIT 1")
            db.execute("INSERT INTO branch_assignments VALUES (?, ?, ?, 'CASHIER')",
                       (self.org, self.fx.fx.other_branch, "synthetic-missing-user"))
        report = verify_tenant_readiness(path)
        self.assertFalse(report["passed"])
        for key in ("wrong_default_counts", "organizations_without_effective_owner",
                    "legacy_owners_on_nondefault_branches", "duplicate_branch_assignments",
                    "orphaned_assignments", "cross_organization_assignments"):
            self.assertGreater(report["issues"][key], 0, key)

        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TABLE staff_permission_audit")
        self.assertFalse(verify_tenant_readiness(path)["schema_ready"])

    def test_customer_creation_replay_risk_is_explicit(self):
        attempt = uuid4()
        payload = {"name": "Synthetic duplicated customer"}
        first = self.fx.request("POST", "/customers", attempt=attempt, payload=payload)
        second = self.fx.request("POST", "/customers", attempt=attempt, payload=payload)
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.json()["id"], second.json()["id"])
