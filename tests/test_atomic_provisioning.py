"""Synthetic provisioning, mixed-writer and cutover rehearsals."""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from app.db.migrations import migrate_legacy_database
from app.db.staff_migration import migrate_staff_invitations
from app.db.staff_permissions_migration import migrate_staff_permissions
from app.operations.pilot import backup_database, restore_database
from app.operations.tenant_readiness import CHECKS, verify_tenant_readiness
from app.services.authorization import LegacyScope
from app.services.telemetry import StagingLedger
from tests.mapping_catchup_harness import SyntheticCatchup, TestApproval


PASSWORD = "SyntheticProvisioningFixture123!"
CAPABILITY = "kld_test_writer_epoch"


class MappedLedger(StagingLedger):
    legacy_scope = LegacyScope.MAPPED_ONLY


class FencedTestLedger(MappedLedger):
    @contextmanager
    def connect(self):
        with super().connect() as db:
            db.create_function(CAPABILITY, 0, lambda: 1)
            yield db


def protected_rows(db):
    tables = [row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )]
    return {table: {tuple(row) for row in db.execute(f'SELECT * FROM "{table}"')} for table in tables}


def install_test_fence(db):
    """Rehearse a persistent connection-capability fence under the writer lock."""
    if (any(db.execute(query).fetchone()[0] for query in CHECKS.values())
            or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise ValueError("Catch-up and reconciliation must precede the test fence")
    for statement in fence_ddl(protected_rows(db)).values():
        db.execute(statement)


def fence_ddl(tables):
    statements = {}
    for index, table in enumerate(sorted(tables)):
        for action in ("INSERT", "UPDATE", "DELETE"):
            name = f"test_epoch_{index}_{action}"
            statements[name] = f"""CREATE TRIGGER {name}
                BEFORE {action} ON "{table}"
                WHEN {CAPABILITY}() IS NOT 1
                BEGIN SELECT RAISE(ABORT, 'Incompatible writer'); END"""
    return statements


class TestAtomicProvisioning(unittest.TestCase):
    def fixture(self, version):
        rehearsal = SyntheticCatchup()
        self.addCleanup(rehearsal.close)
        legacy = StagingLedger(rehearsal.database)
        initial = legacy.register_owner("Initial shop", "initial@example.test", PASSWORD)
        migrate_legacy_database(rehearsal.database)
        if version >= 2:
            migrate_staff_invitations(rehearsal.database)
        if version >= 3:
            migrate_staff_permissions(rehearsal.database)
        return rehearsal, legacy, initial

    def rows(self, ledger):
        with ledger.connect() as db:
            return protected_rows(db)

    def assert_mapping(self, ledger, account):
        with ledger.connect() as db:
            rows = db.execute("""SELECT b.id, b.organization_id, b.is_default
                FROM branches b JOIN organizations o ON o.id=b.organization_id
                JOIN organization_memberships g ON g.organization_id=o.id
                JOIN memberships m ON m.business_id=b.id AND m.user_id=g.user_id
                WHERE b.id=? AND m.user_id=? AND g.role='OWNER' AND m.role='OWNER'""",
                (account["business_id"], account["user_id"])).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["id"], account["business_id"])
            self.assertNotEqual(rows[0]["organization_id"], rows[0]["id"])
            self.assertEqual(rows[0]["is_default"], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM branch_assignments WHERE branch_id=?",
                                        (account["business_id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v1_v2_v3_owner_provisioning_preserves_existing_rows(self):
        for version in (1, 2, 3):
            with self.subTest(version=version):
                rehearsal, legacy, initial = self.fixture(version)
                business = initial["business_id"]
                token = legacy.login("initial@example.test", PASSWORD)
                customer = legacy.add_customer(token, business, "Synthetic customer")
                legacy.add_sale(token, business, customer, "SALE-SYNTH", "12.01", "0", confirmed=True)
                legacy.add_repayment(token, business, customer, "REPAY-SYNTH", "0.02", confirmed=True)
                legacy.record_expense(token, business, "EXP-SYNTH", "Travel", "Synthetic trip", "0.01", confirmed=True)
                legacy.prepare_recovery(token, business, "sale", {
                    "customer_id": customer, "reference": "PENDING", "total": "1.01", "paid": "0", "confirmed": True,
                })
                ledger_customer = legacy.add_customer(token, business, "Synthetic reversal customer")
                sale = legacy.add_sale(token, business, ledger_customer, "REVERSIBLE", "0.03", "0", confirmed=True)
                legacy.reverse_unpaid_sale(token, business, sale, "REVERSAL", "Synthetic reversal", confirmed=True)
                legacy.adjust_customer_balance(token, business, ledger_customer, "ADJUSTMENT", "0.01",
                                               "Synthetic adjustment", confirmed=True)
                if version >= 2:
                    org = legacy.list_my_organizations(token)[0]["id"]
                    _, secret = legacy.issue_staff_invitation(
                        token, org, "staff@example.test", [(business, "CASHIER")],
                    )
                    legacy.accept_staff_invitation(secret, password=PASSWORD)
                    if version == 3:
                        with legacy.connect() as db:
                            staff = db.execute("SELECT id FROM users WHERE email='staff@example.test'").fetchone()[0]
                        legacy.change_staff_branch_role(token, org, staff, business, "ACCOUNTANT")
                rehearsal.plan()
                with closing(sqlite3.connect(rehearsal.backup)) as snapshot:
                    before = protected_rows(snapshot)
                mapped = MappedLedger(rehearsal.database)
                account = mapped.register_owner("New shop", "mapped@example.test", PASSWORD)
                self.assert_mapping(mapped, account)
                after = self.rows(mapped)
                for table, rows in before.items():
                    self.assertLessEqual(rows, after[table], table)
                    if table not in {"users", "businesses", "memberships", "organizations",
                                     "branches", "organization_memberships"}:
                        self.assertEqual(rows, after[table], table)
                self.assertEqual(mapped.get_balance(token, business, customer).as_integer_ratio(), (1199, 100))
                self.assertEqual(len(mapped.list_recovery(token, business)), 1)

    def test_rollback_at_each_relationship_insert_and_retry(self):
        rehearsal, _, _ = self.fixture(3)
        mapped = MappedLedger(rehearsal.database)
        for table in ("users", "memberships", "organizations", "branches", "organization_memberships"):
            with self.subTest(table=table), mapped.connect() as db:
                db.execute(f"""CREATE TRIGGER inject_failure BEFORE INSERT ON {table}
                    BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
            before = self.rows(mapped)
            with self.assertRaisesRegex(ValueError, "could not be registered"):
                mapped.register_owner("Retry shop", "retry@example.test", PASSWORD)
            self.assertEqual(before, self.rows(mapped))
            with mapped.connect() as db:
                db.execute("DROP TRIGGER inject_failure")
        account = mapped.register_owner("Retry shop", "retry@example.test", PASSWORD)
        self.assert_mapping(mapped, account)

    def test_verified_activation_rolls_back_link_consumption_with_mapping(self):
        rehearsal, _, _ = self.fixture(3)
        mapped = MappedLedger(rehearsal.database)
        invite = mapped.create_invite("verified@example.test", "Verified shop")
        before = self.rows(mapped)
        with mapped.connect() as db:
            db.execute("""CREATE TRIGGER inject_failure BEFORE INSERT ON branches
                BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        with self.assertRaisesRegex(ValueError, "could not be registered"):
            mapped.consume_account_link("invite", invite, PASSWORD)
        self.assertEqual(before, self.rows(mapped))
        with mapped.connect() as db:
            db.execute("DROP TRIGGER inject_failure")
        mapped.consume_account_link("invite", invite, PASSWORD)
        token = mapped.login("verified@example.test", PASSWORD)
        business_id = mapped.list_my_businesses(token)[0]["id"]
        with mapped.connect() as db:
            user_id = db.execute("SELECT user_id FROM memberships WHERE business_id=?", (business_id,)).fetchone()[0]
        self.assert_mapping(mapped, {"business_id": business_id, "user_id": user_id})
        with self.assertRaisesRegex(ValueError, "invalid or expired"):
            mapped.consume_account_link("invite", invite, PASSWORD)

    def test_concurrent_registration_same_email_same_identity_and_distinct(self):
        rehearsal, _, _ = self.fixture(3)
        mapped = MappedLedger(rehearsal.database)
        for collision in ("email", "identity", "none"):
            with self.subTest(collision=collision):
                ready = Barrier(2)
                business, organization = str(uuid4()), str(uuid4())

                def attempt(index):
                    email = f"{collision}{0 if collision == 'email' else index}@example.test"
                    ready.wait(timeout=5)
                    try:
                        if collision == "identity":
                            with mapped._using_connection(immediate=True) as db:
                                user = mapped._provision_owner(db, business, "Mapped", email, PASSWORD,
                                                               organization_id=organization)
                                return {"business_id": business, "user_id": user}
                        return mapped.register_owner("Mapped", email, PASSWORD)
                    except (ValueError, sqlite3.IntegrityError):
                        return None

                before = self.rows(mapped)
                with ThreadPoolExecutor(max_workers=2) as executor:
                    accounts = [account for account in executor.map(attempt, range(2)) if account]
                self.assertEqual(len(accounts), 2 if collision == "none" else 1)
                after = self.rows(mapped)
                for table in ("users", "businesses", "memberships", "organizations", "branches",
                              "organization_memberships"):
                    self.assertEqual(len(after[table] - before[table]), len(accounts))
                for account in accounts:
                    self.assert_mapping(mapped, account)

    def test_partial_future_and_conflicting_identities_fail_closed(self):
        for damage in ("partial", "future", "identity"):
            with self.subTest(damage=damage):
                rehearsal, legacy, initial = self.fixture(3)
                mapped = MappedLedger(rehearsal.database)
                with legacy.connect() as db:
                    if damage == "partial":
                        db.execute("DROP TABLE staff_permission_audit")
                    elif damage == "future":
                        db.execute("INSERT INTO kudiledger_schema_versions(version) VALUES (4)")
                before = self.rows(mapped)
                if damage == "identity":
                    with patch("app.services.accounts.uuid4", side_effect=[str(uuid4()), initial["business_id"]]):
                        with self.assertRaisesRegex(ValueError, "could not be registered"):
                            mapped.register_owner("Conflicting", "conflicting@example.test", PASSWORD)
                else:
                    with self.assertRaises(PermissionError):
                        mapped.register_owner("Unsupported", "unsupported@example.test", PASSWORD)
                self.assertEqual(before, self.rows(mapped))

    def test_compatibility_catchup_writer_lock_fence_and_restore(self):
        rehearsal, legacy, initial = self.fixture(3)
        stranded = legacy.register_owner("Unmapped shop", "unmapped@example.test", PASSWORD)
        token = legacy.login("initial@example.test", PASSWORD)
        business = initial["business_id"]
        customer = legacy.add_customer(token, business, "Synthetic customer")
        attempt = legacy.prepare_recovery(token, business, "sale", {
            "customer_id": customer, "reference": "QUEUED", "total": "1.01", "paid": "0", "confirmed": True,
        })
        plan = rehearsal.plan()
        self.assertEqual([entry["business_id"] for entry in plan["changes"]], [stranded["business_id"]])
        approval = TestApproval(plan["manifest_sha256"], "SYNTHETIC TEST ONLY", "disposable test harness", "approve")
        self.assertEqual(rehearsal.apply(plan, approval)["applied"], 1)
        pre_fence = self.rows(legacy)
        rollback_backup = rehearsal.database.with_name("before-fence.sqlite")
        rollback_hash = backup_database(rehearsal.database, rollback_backup)["sha256"]
        started = Event()

        def waiting_writer():
            with legacy.connect() as db:
                db.set_trace_callback(lambda sql: started.set() if sql == "BEGIN IMMEDIATE" else None)
                with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
                    db.execute("BEGIN IMMEDIATE")
                    legacy.register_owner("Waiting", "waiting@example.test", PASSWORD, _db=db)

        with ThreadPoolExecutor(max_workers=1) as executor:
            with legacy._using_connection(immediate=True) as db:
                install_test_fence(db)
                waiting = executor.submit(waiting_writer)
                self.assertTrue(started.wait(5))
                self.assertFalse(waiting.done())
            waiting.result(timeout=10)

        self.assertEqual(pre_fence, self.rows(legacy))
        with closing(sqlite3.connect(rehearsal.database)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
                db.execute("INSERT INTO businesses VALUES ('base-writer', 'Blocked')")
        with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
            legacy.submit_recovery(token, business, attempt["id"])
        legacy.legacy_scope = LegacyScope.MAPPED_ONLY
        with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
            legacy.register_owner("Wrong connection", "wrong@example.test", PASSWORD)
        self.assertEqual(pre_fence, self.rows(legacy))
        fenced = FencedTestLedger(rehearsal.database)
        account = fenced.register_owner("Supported writer", "supported@example.test", PASSWORD)
        self.assert_mapping(fenced, account)
        self.assertEqual(fenced.get_balance(token, business, customer), 0)
        self.assertEqual(len(fenced.list_recovery(token, business)), 1)
        final = rehearsal.database.with_name("after-fence.sqlite")
        verified = backup_database(rehearsal.database, final)
        self.assertTrue(verify_tenant_readiness(final)["passed"])
        restored = final.with_name("restored-fence.sqlite")
        with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
            restore_database(final, restored, verified["sha256"])
        self.assertFalse(restored.exists())

        rollback = final.with_name("restored-before-fence.sqlite")
        restore_database(rollback_backup, rollback, rollback_hash)
        rollback_ledger = StagingLedger(rollback)
        self.assertFalse(rollback_ledger.is_active_session(token))
        replacement = rollback_ledger.login("initial@example.test", PASSWORD)
        self.assertEqual(rollback_ledger.list_recovery(replacement, business)[0]["id"], attempt["id"])
        # A pre-fence restore is suitable only for isolated reconciliation.
        new_legacy = rollback_ledger.register_owner("Unmapped on restore", "rollback@example.test", PASSWORD)
        self.assertNotIn(new_legacy["business_id"], {row[0] for row in self.rows(rollback_ledger)["branches"]})
