import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import patch

from app.db.migrations import migrate_legacy_database
from app.db.staff_migration import migrate_staff_invitations
from app.db.staff_permissions_migration import migrate_staff_permissions
from app.operations.mapping_catchup import plan_snapshot, state
from app.operations.pilot import backup_database
from app.operations.tenant_readiness import verify_tenant_readiness
from app.services.telemetry import StagingLedger
from tests import mapping_catchup_harness as harness


class TestMappingCatchup(unittest.TestCase):
    password = "SyntheticCatchUpFixture123!"

    def fixture(self, version=3, unmapped=2):
        rehearsal = harness.SyntheticCatchup()
        self.addCleanup(rehearsal.close)
        ledger = StagingLedger(rehearsal.database)
        ledger.register_owner("Initial synthetic shop", "base@example.test", self.password)
        migrate_legacy_database(rehearsal.database)
        migrate_staff_invitations(rehearsal.database)
        if version == 3:
            migrate_staff_permissions(rehearsal.database)
        owners = [ledger.register_owner(f"Synthetic shop {i}", f"shop{i}@example.test", self.password)
                  for i in range(unmapped)]
        return rehearsal, ledger, owners

    def approval(self, manifest):
        return harness.TestApproval(manifest["manifest_sha256"], "SYNTHETIC TEST ONLY",
                                    "disposable test harness", "approve")

    def read_state(self, path):
        with closing(sqlite3.connect(path)) as db:
            return state(db)

    def test_v2_single_and_v3_multiple_apply_and_reconcile(self):
        for version, size in ((2, 1), (3, 2)):
            with self.subTest(version=version):
                rehearsal, ledger, owners = self.fixture(version, size)
                business = owners[0]["business_id"]
                token = ledger.login("shop0@example.test", self.password)
                customer = ledger.add_customer(token, business, "Synthetic Customer")
                ledger.add_sale(token, business, customer, "SYNTH-SALE", "10.01", "0", confirmed=True)
                ledger.add_repayment(token, business, customer, "SYNTH-REPAY", "0.01", confirmed=True)
                ledger.record_expense(token, business, "SYNTH-EXP", "Travel", "Synthetic expense note",
                                      "0.01", confirmed=True)
                ledger.prepare_recovery(token, business, "sale", {
                    "customer_id": customer, "reference": "PENDING", "total": "1.01", "paid": "0", "confirmed": True,
                })
                ledger.adjust_customer_balance(token, business, customer, "SYNTH-ADJ", "-0.01",
                                               "Synthetic adjustment", confirmed=True)
                reversal_customer = ledger.add_customer(token, business, "Synthetic Reversal Customer")
                sale = ledger.add_sale(token, business, reversal_customer, "SYNTH-REVERSIBLE", "0.02", "0", confirmed=True)
                ledger.reverse_unpaid_sale(token, business, sale, "SYNTH-REVERSAL", "Synthetic reversal", confirmed=True)
                base_token = ledger.login("base@example.test", self.password)
                organization = ledger.list_my_organizations(base_token)[0]["id"]
                branch = ledger.list_my_businesses(base_token)[0]["id"]
                _, secret = ledger.issue_staff_invitation(
                    base_token, organization, "staff@example.test", [(branch, "CASHIER")],
                )
                ledger.accept_staff_invitation(secret, password=self.password)
                staff = ledger.login("staff@example.test", self.password)
                if version == 3:
                    with ledger.connect() as db:
                        staff_id = db.execute("SELECT id FROM users WHERE email='staff@example.test'").fetchone()[0]
                    ledger.change_staff_branch_role(base_token, organization, staff_id, branch, "ACCOUNTANT")
                plan = rehearsal.plan()
                snapshot_bytes = rehearsal.backup.read_bytes()
                self.assertEqual(plan_snapshot(rehearsal.backup), plan)
                self.assertEqual(rehearsal.backup.read_bytes(), snapshot_bytes)
                self.assertEqual(len(plan["changes"]), size)
                before = self.read_state(rehearsal.database)
                with self.assertRaisesRegex(ValueError, "approval"):
                    rehearsal.apply(plan, None)
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    rehearsal.apply({**plan, "changes": []}, self.approval(plan))
                audit = rehearsal.apply(plan, self.approval(plan))
                self.assertEqual(audit["applied"], size)
                self.assertEqual(self.read_state(rehearsal.database)[0], before[0])
                self.assertEqual(rehearsal.apply(plan, self.approval(plan))["applied"], 0)
                self.assertEqual(ledger.get_balance(token, business, customer).as_integer_ratio(), (999, 100))
                with self.assertRaises(PermissionError):
                    ledger.get_balance(staff, business, customer)
                self.assertEqual(ledger.list_my_businesses(token)[0]["id"], business)
                self.assertEqual(len(ledger.list_recovery(token, business)), 1)
                after = rehearsal.database.with_name("verified-after.sqlite")
                backup_database(rehearsal.database, after)
                self.assertTrue(verify_tenant_readiness(after)["passed"])
                self.evidence = (plan, audit, verify_tenant_readiness(rehearsal.backup), verify_tenant_readiness(after))

    def test_fully_mapped_v2_v3_and_multibranch(self):
        for version in (2, 3):
            rehearsal, ledger, _ = self.fixture(version, 0)
            with ledger.connect() as db:
                organization = db.execute("SELECT id FROM organizations").fetchone()[0]
                branch = str(version)
                db.execute("INSERT INTO businesses VALUES (?, 'Synthetic second branch')", (branch,))
                db.execute("INSERT INTO branches VALUES (?, ?, 0)", (branch, organization))
            plan = rehearsal.plan()
            self.assertEqual({row["classification"] for row in plan["entries"]}, {"already_mapped"})
            self.assertTrue(rehearsal.apply(plan, self.approval(plan))["noop"])

    def test_multiple_missing_and_conflicting_ownership_block(self):
        for scenario in ("multiple", "missing", "conflicting", "partial"):
            with self.subTest(scenario=scenario):
                rehearsal, ledger, owners = self.fixture(unmapped=1)
                business = owners[0]["business_id"]
                with ledger.connect() as db:
                    if scenario == "multiple":
                        known = db.execute("SELECT id FROM users WHERE email='base@example.test'").fetchone()[0]
                        db.execute("INSERT INTO memberships VALUES (?, ?, 'OWNER')", (known, business))
                    elif scenario == "missing":
                        db.execute("DELETE FROM memberships WHERE business_id=?", (business,))
                    elif scenario == "conflicting":
                        db.execute("INSERT INTO organizations VALUES (?, 'Synthetic conflict')", (business,))
                    else:
                        org = db.execute("SELECT id FROM organizations").fetchone()[0]
                        db.execute("INSERT INTO branches VALUES (?, ?, 0)", (business, org))
                plan = rehearsal.plan()
                entry = next(row for row in plan["entries"] if row["business_id"] == business)
                self.assertIn(entry["classification"], {"ambiguous", "structurally_invalid"})
                before = self.read_state(rehearsal.database)
                with self.assertRaisesRegex(ValueError, "investigation"):
                    rehearsal.apply(plan, self.approval(plan))
                self.assertEqual(self.read_state(rehearsal.database), before)

    def test_corrupt_or_unsupported_snapshots_report_blockers(self):
        for scenario in ("future", "partial", "orphan", "assignments"):
            with self.subTest(scenario=scenario):
                rehearsal, _, owners = self.fixture()
                backup_database(rehearsal.database, rehearsal.backup)
                with closing(sqlite3.connect(rehearsal.backup)) as db, db:
                    if scenario == "future":
                        db.execute("INSERT INTO kudiledger_schema_versions(version) VALUES (99)")
                    elif scenario == "partial":
                        db.execute("DROP TABLE staff_permission_audit")
                    elif scenario == "orphan":
                        db.execute("INSERT INTO memberships VALUES ('missing-user', ?, 'OWNER')", (owners[0]["business_id"],))
                    else:
                        db.execute("DROP TABLE branch_assignments")
                        db.execute("CREATE TABLE branch_assignments(organization_id, branch_id, user_id, role)")
                        db.executemany("INSERT INTO branch_assignments VALUES ('foreign','missing','unknown','CASHIER')",
                                       [(), ()])
                plan = plan_snapshot(rehearsal.backup)
                self.assertTrue(plan["blockers"])
                if scenario == "assignments":
                    self.assertIn("duplicate_branch_assignments", plan["blockers"])

    def test_injected_failure_rolls_back_and_concurrent_apply_is_idempotent(self):
        rehearsal, _, _ = self.fixture()
        plan = rehearsal.plan()
        approve = self.approval(plan)
        before = self.read_state(rehearsal.database)
        real = harness._apply_mapping

        def fail_after_first(db, change):
            real(db, change)
            raise RuntimeError("Synthetic failure after first mapping")

        with patch.object(harness, "_apply_mapping", side_effect=fail_after_first):
            with self.assertRaisesRegex(RuntimeError, "Synthetic failure"):
                rehearsal.apply(plan, approve)
        self.assertEqual(self.read_state(rehearsal.database), before)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: rehearsal.apply(plan, approve)["applied"], range(2)))
        self.assertCountEqual(results, [0, 2])

    def test_writer_ahead_of_executor_causes_stale_approval_rejection(self):
        rehearsal, _, owners = self.fixture()
        plan = rehearsal.plan()
        started = Event()
        begin = harness._begin

        def mark(db):
            started.set()
            begin(db)

        with closing(sqlite3.connect(rehearsal.database)) as db, ThreadPoolExecutor(max_workers=1) as pool:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM memberships WHERE business_id=?", (owners[0]["business_id"],))
            with patch.object(harness, "_begin", mark):
                pending = pool.submit(rehearsal.apply, plan, self.approval(plan))
                try:
                    self.assertTrue(started.wait(5))
                finally:
                    db.commit()
                with self.assertRaisesRegex(ValueError, "stale or conflicting"):
                    pending.result(timeout=10)
        self.assertEqual(len(self.read_state(rehearsal.database)[1]["branches"]), 1)
