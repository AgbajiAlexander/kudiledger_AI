"""Closed, disposable fixture for fence-aware restore and admission. No CLI or app wiring."""

import json
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from app.api.branch_writes import verify_gated_attempt_snapshot
from app.operations.mapping_catchup import digest, fingerprint
from app.operations.migration_reconciliation import FINANCIAL, _metrics, _open_snapshot, _schema
from app.operations.pilot import _publish, _sanitize_restore, verify_database
from app.operations.tenant_readiness import verify_tenant_readiness
from app.services.authorization import LegacyScope, recognized_scope_versions
from app.services.recovery import RecoveryConflict, RecoveryNotFound
from app.services.telemetry import StagingLedger
from tests.test_atomic_provisioning import CAPABILITY, MappedLedger, fence_ddl, protected_rows


APPROVED_REVISION = "954a6730eb5f96aa35a841a0e8ba9f03c2f7adc7"
TEST_AUTHORITY = "SYNTHETIC TEST ONLY"
EPOCH = 1


class RestoreRejected(ValueError):
    def __init__(self, reason, *, missing_transactions=()):
        super().__init__(reason)
        self.missing_transactions = missing_transactions


@dataclass(frozen=True)
class FenceManifest:
    epoch: int
    versions: tuple
    runtime: str
    schema: tuple

    @property
    def sha256(self):
        return digest((self.epoch, self.versions, self.runtime, self.schema))


def capture_fixture_manifest(path):
    """Capture expected DDL from the fixture directly after trusted fence installation."""
    with closing(_open_snapshot(path)) as db:
        return FenceManifest(EPOCH, recognized_scope_versions(db), sqlite3.sqlite_version,
                             tuple(sorted(map(tuple, _schema(db).values()))))


def _verify_fence(db, manifest):
    if manifest.epoch != EPOCH or recognized_scope_versions(db) != manifest.versions:
        raise RestoreRejected("schema_or_epoch_mismatch")
    if manifest.versions not in ((1,), (1, 2), (1, 2, 3)):
        raise RestoreRejected("unsupported_schema")
    schema = _schema(db)
    tables = sorted(row[1] for row in schema.values() if row[0] == "table")
    expected = fence_ddl(tables)
    actual = {name: row[3] for name, row in schema.items()
              if row[0] == "trigger" and name.startswith("test_epoch_")}
    if actual != expected or tuple(sorted(map(tuple, schema.values()))) != manifest.schema:
        raise RestoreRejected("fence_inventory_mismatch")


def _verify_runtime():
    with closing(sqlite3.connect(":memory:")) as db:
        if db.execute("PRAGMA trusted_schema").fetchone() != (1,):
            raise RestoreRejected("unsupported_sqlite_runtime")
        db.executescript(f"""CREATE TABLE probe (id);
            CREATE TRIGGER probe_fence BEFORE INSERT ON probe
            WHEN {CAPABILITY}() IS NOT 1 BEGIN SELECT RAISE(ABORT, 'Writer denied'); END;""")
        try:
            db.execute("INSERT INTO probe VALUES (1)")
        except sqlite3.OperationalError:
            pass
        else:
            raise RestoreRejected("capability_probe_failed")
        db.create_function(CAPABILITY, 0, lambda: 1)
        db.execute("INSERT INTO probe VALUES (1)")


def _sanitation_authorizer(action, table, column, database, source):
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_TRANSACTION}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and column == CAPABILITY:
        return sqlite3.SQLITE_OK
    if database == "main" and source is None and (
        (action == sqlite3.SQLITE_DELETE and table in {"sessions", "account_links"})
        or (action == sqlite3.SQLITE_UPDATE and table == "staff_invitations" and column == "revoked_at")
        or (action == sqlite3.SQLITE_INSERT and table == "staff_invitation_audit")
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _sanitize(path, now):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.create_function(CAPABILITY, 0, lambda: 1)
        db.set_authorizer(_sanitation_authorizer)
        db.execute("BEGIN IMMEDIATE")
        _sanitize_restore(db, now)


def _verify_sanitation(before, after, now):
    if before.keys() != after.keys() or after["sessions"] or after["account_links"]:
        raise RestoreRejected("sanitation_mismatch")
    excluded = {"sessions", "account_links", "staff_invitations", "staff_invitation_audit"}
    for table in before.keys() - excluded:
        if before[table] != after[table]:
            reason = "recovery_mismatch" if table.startswith("recovery_") else "protected_rows_mismatch"
            raise RestoreRejected(reason)
    pending = {row[0] for row in before.get("staff_invitations", ())
               if row[7] is None and row[9] is None}
    expected = {(*row[:9], now) if row[0] in pending else row
                for row in before.get("staff_invitations", ())}
    if after.get("staff_invitations", set()) != expected:
        raise RestoreRejected("sanitation_mismatch")
    old_audit = before.get("staff_invitation_audit", set())
    new_audit = after.get("staff_invitation_audit", set())
    added = new_audit - old_audit
    if (not old_audit <= new_audit or len(added) != len(pending)
            or {row[1:] for row in added} != {(key, None, "restore_revoked", now) for key in pending}):
        raise RestoreRejected("sanitation_audit_mismatch")
    return {"sessions_revoked": len(before["sessions"]), "account_links_invalidated": len(before["account_links"]),
            "staff_invites_revoked": len(pending)}


def _verify_recovery(db):
    db.row_factory = sqlite3.Row
    # This adapter only reads through the immutable snapshot connection.
    ledger = object.__new__(StagingLedger)
    db.execute("BEGIN")
    for row in db.execute("""SELECT r.*, b.organization_id FROM recovery_attempts r
                             LEFT JOIN branches b ON b.id=r.business_id"""):
        try:
            payload = json.loads(row["payload"])
            if not isinstance(payload, dict) or row["stage"] in {"sending", "conflict"}:
                raise RecoveryConflict()
            if "_gated" in payload:
                verify_gated_attempt_snapshot(ledger, db, row["organization_id"], row["business_id"], row["id"])
            elif row["stage"] in {"verified", "saved"}:
                saved = ledger._find_transaction(db, row["business_id"], row["kind"], row["reference"])
                if not saved or not ledger._matches(row["kind"], payload, saved):
                    raise RecoveryConflict()
        except (RecoveryConflict, RecoveryNotFound, ValueError, TypeError, KeyError):
            raise RestoreRejected("unresolved_recovery_evidence") from None


def _missing_financial_rows(backup, frozen):
    missing = []
    for table, (reference, _) in FINANCIAL.items():
        query = f"SELECT id, business_id, {reference} FROM {table}"
        for transaction_id, business_id, ref in sorted(set(frozen.execute(query)) - set(backup.execute(query))):
            missing.append({"table": table, "transaction_id": transaction_id, "business_id": business_id,
                            "reference": ref})
    return tuple(missing)


@dataclass(frozen=True)
class TestAdmission:
    evidence_sha256: str
    revision: str
    authority: str
    decision: str


def admission_hash(backup_sha, frozen_sha, manifest):
    return digest((backup_sha, frozen_sha, manifest.sha256, APPROVED_REVISION))


class FenceRestoreRehearsal:
    def __init__(self):
        self._folder = tempfile.TemporaryDirectory(prefix="kld-test-fenced-restore-")
        self.root = Path(self._folder.name).resolve()
        self.backup = self.root / "backup.sqlite"
        self.frozen = self.root / "frozen.sqlite"
        self.destination = self.root / "restored.sqlite"
        self._published = None
        self._issued = False
        self._admission_lock = Lock()

    def close(self):
        self._folder.cleanup()

    def _owned(self, path, name):
        expected = Path(self._folder.name).resolve() / name
        if path != expected or path.is_symlink() or path.resolve() != expected:
            raise RestoreRejected("unowned_path")
        if path.exists() and path.stat().st_nlink != 1:
            raise RestoreRejected("unowned_path")

    def restore(self, backup_sha, frozen_sha, manifest, approval):
        self._owned(self.backup, "backup.sqlite")
        self._owned(self.frozen, "frozen.sqlite")
        self._owned(self.destination, "restored.sqlite")
        if self.destination.exists():
            raise RestoreRejected("destination_exists")
        phase = "backup_validation"
        try:
            if verify_database(self.backup)["sha256"] != backup_sha or verify_database(self.frozen)["sha256"] != frozen_sha:
                raise RestoreRejected("checksum_mismatch")
            phase = "admission"
            expected = TestAdmission(admission_hash(backup_sha, frozen_sha, manifest),
                                     APPROVED_REVISION, TEST_AUTHORITY, "approve")
            if type(approval) is not TestAdmission or approval != expected:
                raise RestoreRejected("admission_approval_required")
            if sqlite3.sqlite_version != manifest.runtime:
                raise RestoreRejected("unsupported_sqlite_runtime")
            _verify_runtime()
            with closing(_open_snapshot(self.backup)) as snapshot, closing(_open_snapshot(self.frozen)) as frozen:
                _verify_fence(snapshot, manifest)
                _verify_fence(frozen, manifest)
                before = protected_rows(snapshot)
                missing = _missing_financial_rows(snapshot, frozen)
                if missing or before != protected_rows(frozen):
                    raise RestoreRejected("source_reconciliation_required", missing_transactions=missing)
                metrics = _metrics(snapshot)
                _verify_recovery(snapshot)
            if not verify_tenant_readiness(self.backup)["passed"]:
                raise RestoreRejected("tenant_not_ready")

            def staged_restore(staged):
                nonlocal phase
                phase = "staging"
                shutil.copyfile(self.backup, staged)
                if fingerprint(staged) != backup_sha:
                    raise RestoreRejected("checksum_mismatch")
                now = int(time.time())
                phase = "sanitation"
                _sanitize(staged, now)
                phase = "reconciliation"
                with closing(_open_snapshot(staged)) as db:
                    _verify_fence(db, manifest)
                    evidence.update(_verify_sanitation(before, protected_rows(db), now))
                    if _metrics(db) != metrics:
                        raise RestoreRejected("financial_reconciliation_failed")
                if not verify_tenant_readiness(staged)["passed"]:
                    raise RestoreRejected("tenant_not_ready")
                if fingerprint(self.backup) != backup_sha or fingerprint(self.frozen) != frozen_sha:
                    raise RestoreRejected("source_changed")
                phase = "publication"

            evidence = {"manifest_sha256": manifest.sha256, "epoch": manifest.epoch,
                        "schema_versions": manifest.versions, "trigger_count": sum(
                            row[0] == "trigger" and row[1].startswith("test_epoch_") for row in manifest.schema),
                        "revision": expected.revision, "approval_authority": expected.authority,
                        "admission_sha256": expected.evidence_sha256, "snapshot": metrics}
            published = _publish(self.destination, staged_restore)
            self._published = (published["sha256"], manifest)
            return evidence
        except (OSError, ValueError, sqlite3.Error) as error:
            if isinstance(error, RestoreRejected):
                raise
            raise RestoreRejected(f"{phase}_failed") from None

    def issue_writer(self):
        with self._admission_lock:
            return self._issue_writer()

    def _publication_digest(self):
        if self._published is None:
            raise RestoreRejected("writer_admission_required")
        checksum, _ = self._published
        self._owned(self.destination, "restored.sqlite")
        if not self.destination.is_file() or fingerprint(self.destination) != checksum:
            raise RestoreRejected("published_snapshot_changed")
        return checksum

    def _issue_writer(self):
        if self._issued:
            raise RestoreRejected("writer_admission_required")
        self._publication_digest()
        _, manifest = self._published
        destination = self.destination

        fixture = self

        class AdmittedLedger(MappedLedger):
            @contextmanager
            def connect(self):
                if self.legacy_scope is not LegacyScope.MAPPED_ONLY:
                    raise RestoreRejected("writer_admission_required")
                if Path(self.database_path) != destination:
                    raise RestoreRejected("unowned_path")
                fixture._owned(destination, "restored.sqlite")
                with super().connect() as db:
                    _verify_fence(db, manifest)
                    db.create_function(CAPABILITY, 0, lambda: 1)
                    yield db

        # Bind the only issued adapter to the verified fixture file.
        writer = AdmittedLedger(destination)
        self._issued = True
        return writer
