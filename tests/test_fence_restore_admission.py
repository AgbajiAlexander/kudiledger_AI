import shutil
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from uuid import uuid4
from unittest.mock import patch

from app.db.migrations import migrate_legacy_database
from app.db.staff_migration import migrate_staff_invitations
from app.db.staff_permissions_migration import migrate_staff_permissions
from app.operations.mapping_catchup import fingerprint
from app.operations.pilot import backup_database, restore_database
from app.services.authorization import LegacyScope
from app.services.financial_authorization import FinancialCapability as Cap
from app.services.financial_authorization import require_financial_permission
from app.services.telemetry import StagingLedger
from tests import fence_restore_harness as restore
from tests import test_branch_writes as fixtures
from tests.test_atomic_provisioning import CAPABILITY, FencedTestLedger, install_test_fence


class TestFenceRestoreAdmission(unittest.TestCase):
    def setUp(self):
        self.lab = restore.FenceRestoreRehearsal()
        self.addCleanup(self.lab.close)
        self.fx = fixtures.TestGatedBranchWrites()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.path = self.fx.fx.path
        self.business = self.fx.fx.default
        self.customer = self.fx.fx.foreign_customer
        self.password = self.fx.fx.password
        self.owner = self.fx.owner
        self.org = self.fx.fx.org
        self.branch = self.fx.fx.branch
        migrate_staff_invitations(self.path)
        migrate_staff_permissions(self.path)

    def seed_and_fence(self):
        self.ledger.reverse_unpaid_sale(self.owner, self.business, self.fx.fx.foreign_sale,
                                       "SYNTH-REV", "Synthetic reversal", confirmed=True)
        self.ledger.add_sale(self.owner, self.business, self.customer, "SYNTH-CREDIT", "100.01", "20.01", True)
        self.ledger.add_repayment(self.owner, self.business, self.customer, "SYNTH-REPAY", "5.01", True)
        self.ledger.adjust_customer_balance(self.owner, self.business, self.customer, "SYNTH-ADJ", "-0.01",
                                            "Synthetic adjustment", True)
        self.ledger.record_expense(self.owner, self.business, "SYNTH-EXP", "Travel", "Synthetic note", "1.01", True)
        legacy = dict(customer_id=self.customer, reference="SYNTH-CREDIT", total="1.01", paid="0", confirmed=True)
        attempt = self.ledger.prepare_recovery(self.owner, self.business, "sale", legacy)
        self.ledger.submit_recovery(self.owner, self.business, attempt["id"])
        self.ledger.set_recovery_operator(self.business, "owner@example.test", enabled=True)
        self.ledger.decide_recovery(
            self.owner, self.business, attempt["id"], decision="release_failed", evidence_type="ledger_conflict",
            evidence_reference="AUDIT-SYNTH", evidence_notes="Synthetic conflict review.", confirmed=True,
        )
        self.pending_recovery = self.ledger.prepare_recovery(
            self.owner, self.business, "sale", {**legacy, "reference": "SYNTH-PREPARED"},
        )["id"]
        self.attempt_id = uuid4()
        result = self.fx.request("POST", "/sales", token=self.fx.manager, attempt=self.attempt_id,
                                 payload=self.fx.sale("SYNTH-GATED"))
        self.assertEqual(result.status_code, 201)
        self.committed_id = result.json()["id"]
        self.account_link = self.ledger.create_invite("invite@example.test", "Synthetic invited shop")
        self.reset_link = self.ledger.request_password_reset("owner@example.test")
        self.invitation, self.staff_link = self.ledger.issue_staff_invitation(
            self.owner, self.org, "invite-staff@example.test", [(self.branch, "CASHIER")],
        )
        cashier = self.fx.fx.staff["CASHIER"][0]["user_id"]
        self.ledger.revoke_staff_branch(self.owner, self.org, cashier, self.branch)
        self.ledger.login("owner@example.test", self.password)
        with self.ledger._using_connection(immediate=True) as db:
            db.execute("UPDATE sessions SET expires_at=0 WHERE token_hash=(SELECT token_hash FROM sessions "
                       "WHERE user_id=(SELECT id FROM users WHERE email='owner@example.test') ORDER BY rowid DESC LIMIT 1)")
            install_test_fence(db)
        return FencedTestLedger(self.path)

    def backup(self):
        return backup_database(self.path, self.lab.backup)["sha256"]

    def frozen(self):
        return backup_database(self.path, self.lab.frozen)["sha256"]

    def approval(self, backup, frozen, manifest):
        return restore.TestAdmission(restore.admission_hash(backup, frozen, manifest),
                                     restore.APPROVED_REVISION, restore.TEST_AUTHORITY, "approve")

    def inputs(self):
        self.seed_and_fence()
        backup, frozen = self.backup(), self.frozen()
        manifest = restore.capture_fixture_manifest(self.lab.backup)
        return backup, frozen, manifest, self.approval(backup, frozen, manifest)

    def assert_denial(self, code, args, *, expected_target=None):
        before = (fingerprint(self.lab.backup), fingerprint(self.lab.frozen))
        files = set(self.lab.root.iterdir())
        with self.assertRaisesRegex(restore.RestoreRejected, f"^{code}$") as result:
            self.lab.restore(*args)
        self.assertEqual((fingerprint(self.lab.backup), fingerprint(self.lab.frozen)), before)
        self.assertEqual(set(self.lab.root.iterdir()), files)
        if expected_target is None:
            self.assertFalse(self.lab.destination.exists())
        else:
            self.assertEqual(self.lab.destination.read_bytes(), expected_target)
        return result.exception

    def test_fenced_restore_sanitizes_reconciles_and_preserves_user_authorization(self):
        args = self.inputs()
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            self.lab.issue_writer()
        result = self.lab.restore(*args)
        legacy = StagingLedger(self.lab.destination)
        self.assertFalse(legacy.is_active_session(self.owner))
        self.assertFalse(legacy.is_active_session(self.fx.manager))
        with self.assertRaisesRegex(sqlite3.OperationalError, CAPABILITY):
            legacy.login("owner@example.test", self.password)
        with closing(sqlite3.connect(self.lab.destination)) as direct:
            direct.execute("PRAGMA foreign_keys=OFF")
            for wrong in (None, 0):
                if wrong is not None:
                    direct.create_function(CAPABILITY, 0, lambda: wrong)
                with self.assertRaises(sqlite3.Error):
                    direct.execute("DELETE FROM recovery_attempts WHERE id=?", (str(self.attempt_id),))
        writer = self.lab.issue_writer()
        with patch.object(writer, "legacy_scope", LegacyScope.COMPATIBILITY):
            with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
                writer.register_owner("Denied", "denied@example.test", self.password)
        owner = writer.login("owner@example.test", self.password)
        cashier = writer.login("cashier@example.test", self.password)
        self.assertEqual(writer.get_balance(owner, self.business, self.customer).as_integer_ratio(), (3749, 50))
        with writer._using_connection() as db:
            db.execute("BEGIN")
            self.assertEqual(restore.verify_gated_attempt_snapshot(
                writer, db, self.org, self.branch, self.attempt_id,
            )["id"], self.committed_id)
            with self.assertRaises(PermissionError):
                require_financial_permission(db, cashier, self.org, self.branch, Cap.CUSTOMER_READ)
        self.assertEqual(writer.list_recovery(owner, self.business)[0]["id"], self.pending_recovery)
        for purpose, link in (("invite", self.account_link), ("reset", self.reset_link)):
            with self.assertRaisesRegex(ValueError, "invalid or expired"):
                writer.consume_account_link(purpose, link, self.password)
        with self.assertRaises(ValueError):
            writer.accept_staff_invitation(self.staff_link, password=self.password)
        self.assertEqual(result["staff_invites_revoked"], 1)
        self.assertEqual(result["account_links_invalidated"], 2)
        self.assertGreaterEqual(result["sessions_revoked"], 7)
        account = writer.register_owner("Restored synthetic shop", "restored@example.test", self.password)
        self.assertIn(account["business_id"], {row["id"] for row in writer.list_my_businesses(
            writer.login("restored@example.test", self.password),
        )})
        self.evidence = {**result, "balance_kobo": 7498, "gated_uuid_association_preserved": True,
                         "revoked_grant_denied": True, "legacy_and_raw_writers_denied": True}
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            self.lab.issue_writer()
        self.assert_denial("destination_exists", args, expected_target=self.lab.destination.read_bytes())

    def test_post_backup_write_is_reported_and_quarantined(self):
        writer = self.seed_and_fence()
        backup = self.backup()
        later = writer.record_expense(self.owner, self.business, "AFTER-BACKUP", "Travel", "Private synthetic note",
                                      "0.11", confirmed=True)
        frozen = self.frozen()
        manifest = restore.capture_fixture_manifest(self.lab.backup)
        args = (backup, frozen, manifest, self.approval(backup, frozen, manifest))
        error = self.assert_denial("source_reconciliation_required", args)
        self.assertEqual(error.missing_transactions, ({"table": "expenses", "transaction_id": later,
                                                       "business_id": self.business, "reference": "AFTER-BACKUP"},))
        with closing(sqlite3.connect(self.lab.backup)) as db:
            self.assertIsNone(db.execute("SELECT id FROM expenses WHERE id=?", (later,)).fetchone())
        self.discrepancy = error.missing_transactions
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            self.lab.issue_writer()

    def test_rejects_untrusted_backup_fence_and_approval(self):
        backup, frozen, manifest, approval = args = self.inputs()
        self.assert_denial("checksum_mismatch", ("0" * 64, frozen, manifest, approval))
        self.assert_denial("admission_approval_required", (backup, frozen, manifest, None))
        self.assert_denial("admission_approval_required", (backup, frozen, manifest, replace(approval, revision="old")))
        for field, value, code in (("epoch", 2, "schema_or_epoch_mismatch"),
                                   ("runtime", "old", "unsupported_sqlite_runtime"),
                                   ("schema", (), "fence_inventory_mismatch")):
            changed = replace(manifest, **{field: value})
            self.assert_denial("admission_approval_required", (backup, frozen, changed, approval))
            self.assert_denial(code, (backup, frozen, changed, self.approval(backup, frozen, changed)))
        self.lab.destination.write_bytes(b"existing undisclosed destination")
        self.assert_denial("destination_exists", args, expected_target=self.lab.destination.read_bytes())
        self.lab.destination.unlink()
        self.lab.backup.write_bytes(b"not SQLite")
        self.assert_denial("backup_validation_failed", args)

    def test_missing_altered_and_unreviewed_schema_stays_quarantined(self):
        backup, frozen, manifest, _ = self.inputs()
        name = next(row[1] for row in manifest.schema if row[1].startswith("test_epoch_"))
        for change in ("missing", "altered", "new_table", "missing_table", "unsupported"):
            with self.subTest(change=change):
                shutil.copyfile(self.lab.frozen, self.lab.backup)
                with closing(sqlite3.connect(self.lab.backup)) as db, db:
                    if change in {"missing", "altered"}:
                        db.execute(f"DROP TRIGGER {name}")
                        if change == "altered":
                            db.execute(f"CREATE TRIGGER {name} BEFORE INSERT ON sessions BEGIN SELECT 1; END")
                    elif change == "new_table":
                        db.execute("CREATE TABLE unreviewed (id)")
                    elif change == "missing_table":
                        db.execute("DROP TABLE staff_permission_audit")
                    else:
                        db.create_function(CAPABILITY, 0, lambda: 1)
                        db.execute("INSERT INTO kudiledger_schema_versions (version) VALUES (4)")
                sha = fingerprint(self.lab.backup)
                code = ("schema_or_epoch_mismatch" if change in {"unsupported", "missing_table"}
                        else "fence_inventory_mismatch")
                self.assert_denial(code, (sha, frozen, manifest, self.approval(sha, frozen, manifest)))

    def test_failure_injection_never_publishes_partial_sanitation(self):
        args = self.inputs()
        real = restore._sanitation_authorizer
        for table, operation in (("sessions", sqlite3.SQLITE_DELETE), ("account_links", sqlite3.SQLITE_DELETE),
                                 ("staff_invitations", sqlite3.SQLITE_UPDATE),
                                 ("staff_invitation_audit", sqlite3.SQLITE_INSERT)):
            with self.subTest(table=table):
                def deny_step(action, name, *rest):
                    return sqlite3.SQLITE_DENY if (action, name) == (operation, table) else real(action, name, *rest)

                with patch.object(restore, "_sanitation_authorizer", side_effect=deny_step):
                    self.assert_denial("sanitation_failed", args)
        for table, code in (("expenses", "protected_rows_mismatch"), ("recovery_attempts", "recovery_mismatch")):
            with self.subTest(table=table):
                sanitize = restore._sanitize

                def alter_after(path, now):
                    sanitize(path, now)
                    with closing(sqlite3.connect(path)) as db, db:
                        db.create_function(CAPABILITY, 0, lambda: 1)
                        if table == "expenses":
                            db.execute("""INSERT INTO expenses
                                (id, business_id, expense_reference, category, description, amount_kobo, created_at)
                                SELECT ?, business_id, 'SYNTH-UNEXPECTED', category, description, amount_kobo, created_at
                                FROM expenses LIMIT 1""", (str(uuid4()),))
                        else:
                            db.execute("DELETE FROM recovery_attempts")

                with patch.object(restore, "_sanitize", side_effect=alter_after):
                    self.assert_denial(code, args)
        with patch.object(restore.shutil, "copyfile", side_effect=InterruptedError):
            self.assert_denial("staging_failed", args)
        with patch("app.operations.pilot.os.link", side_effect=OSError):
            self.assert_denial("publication_failed", args)
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            self.lab.issue_writer()

    def test_pre_fence_restore_and_unowned_target_are_not_admitted(self):
        backup, frozen = self.backup(), self.frozen()
        manifest = restore.capture_fixture_manifest(self.lab.backup)
        args = (backup, frozen, manifest, self.approval(backup, frozen, manifest))
        self.assert_denial("fence_inventory_mismatch", args)
        quarantine = self.lab.root / "isolated-pre-fence.sqlite"
        restore_database(self.lab.backup, quarantine, backup)
        self.assertFalse(StagingLedger(quarantine).is_active_session(self.owner))
        external = self.path.with_name("unowned.sqlite")
        external.write_bytes(b"unchanged")
        original = self.lab.destination
        self.lab.destination = external
        self.assert_denial("unowned_path", args, expected_target=b"unchanged")
        self.lab.destination = original
        with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
            self.lab.issue_writer()

    def test_unchanged_but_unresolved_recovery_blocks_admission(self):
        writer = self.seed_and_fence()
        with writer.connect() as db:
            db.execute("UPDATE recovery_attempts SET stage='sending' WHERE id=?", (self.pending_recovery,))
        backup, frozen = self.backup(), self.frozen()
        manifest = restore.capture_fixture_manifest(self.lab.backup)
        self.assert_denial("unresolved_recovery_evidence", (backup, frozen, manifest,
                                                            self.approval(backup, frozen, manifest)))


    def test_v1_and_v2_fenced_snapshots_use_existing_sanitation_policy(self):
        for version in (1, 2):
            with self.subTest(version=version):
                lab = restore.FenceRestoreRehearsal()
                self.addCleanup(lab.close)
                source = lab.root / "vintage.sqlite"
                ledger = StagingLedger(source)
                owner = ledger.register_owner("Synthetic vintage", "vintage@example.test", self.password)
                session = ledger.login("vintage@example.test", self.password)
                migrate_legacy_database(source)
                if version == 2:
                    migrate_staff_invitations(source)
                    org = ledger.list_my_organizations(session)[0]["id"]
                    ledger.issue_staff_invitation(session, org, "vintage-staff@example.test",
                                                  [(owner["business_id"], "CASHIER")])
                with ledger._using_connection(immediate=True) as db:
                    install_test_fence(db)
                backup = backup_database(source, lab.backup)["sha256"]
                frozen = backup_database(source, lab.frozen)["sha256"]
                manifest = restore.capture_fixture_manifest(lab.backup)
                result = lab.restore(backup, frozen, manifest, self.approval(backup, frozen, manifest))
                self.assertEqual(result["schema_versions"], tuple(range(1, version + 1)))
                self.assertEqual(result["staff_invites_revoked"], version - 1)
                self.assertFalse(lab.issue_writer().is_active_session(session))
