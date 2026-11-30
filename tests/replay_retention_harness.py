"""Disposable replay guard, archive and continuity policy for the unmounted router."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.api.branch_writes import EVIDENCE_MODELS, _attempt, _verify_commit
from app.db.ledger import to_kobo
from app.operations.mapping_catchup import fingerprint
from app.operations.migration_reconciliation import FINANCIAL, _open_snapshot, _row_digest
from app.services.authorization import recognized_scope_versions
from app.services.recovery import RecoveryConflict, RecoveryNotFound
from tests.admission_crypto import canonical, sha


SCHEMA = """
CREATE TABLE synthetic_replay_source (id TEXT PRIMARY KEY NOT NULL) STRICT;
CREATE TABLE synthetic_replay (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    organization_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('sale','repayment','expense')),
    transaction_id TEXT NOT NULL,
    reference TEXT NOT NULL,
    commitment TEXT NOT NULL CHECK(length(commitment)=64),
    ledger_digest TEXT NOT NULL CHECK(length(ledger_digest)=64),
    journal_id TEXT NOT NULL CHECK(journal_id=attempt_id),
    committed_at TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version=1),
    status TEXT NOT NULL CHECK(status='committed'),
    retention TEXT NOT NULL CHECK(retention='retain'),
    digest TEXT NOT NULL CHECK(length(digest)=64),
    UNIQUE(branch_id,kind,reference),
    UNIQUE(kind,transaction_id),
    FOREIGN KEY(organization_id,branch_id) REFERENCES branches(organization_id,id)
) STRICT;
CREATE TABLE synthetic_replay_archive (
    attempt_id TEXT PRIMARY KEY REFERENCES synthetic_replay(attempt_id),
    archive_id TEXT NOT NULL UNIQUE,
    manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64)
) STRICT;
CREATE TABLE synthetic_replay_hold (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN ('legal','investigation','dispute'))
) STRICT;
CREATE TRIGGER synthetic_gated_uuid_not_reassigned BEFORE INSERT ON recovery_attempts
WHEN EXISTS (SELECT 1 FROM synthetic_replay WHERE attempt_id=NEW.id)
BEGIN SELECT RAISE(ABORT,'Retained replay UUID'); END;
"""
PROTECTED = ("synthetic_replay_source", "synthetic_replay", "synthetic_replay_archive", "synthetic_replay_hold")
INSERT_GUARDS = {
    "synthetic_replay_source": "1",
    "synthetic_replay": ("attempt_id=NEW.attempt_id OR (kind=NEW.kind AND transaction_id=NEW.transaction_id)"
                         " OR (branch_id=NEW.branch_id AND kind=NEW.kind AND reference=NEW.reference)"),
    "synthetic_replay_archive": "attempt_id=NEW.attempt_id OR archive_id=NEW.archive_id",
    "synthetic_replay_hold": "attempt_id=NEW.attempt_id",
}
HISTORY_TABLES = (*PROTECTED, "businesses", "customers", "organizations", "branches",
                  "recovery_attempts", "recovery_operator_audit", *FINANCIAL)


class ReplayRejected(RecoveryConflict):
    """Redacted classifications. The router maps these to a generic conflict."""


def _payload_commitment(kind, validated):
    item = EVIDENCE_MODELS[kind].model_validate(validated).model_dump()
    if not item.pop("confirmed"):
        raise ValueError("Confirmation required")
    item["reference"] = item["reference"].strip()
    keys = ("total", "paid") if kind == "sale" else ("amount",)
    for key in keys:
        item[key] = to_kobo(item[key])
    for key in ("category", "description"):
        if key in item:
            item[key] = item[key].strip()
    return sha([1, kind, item])


def _ledger_projection(kind, row):
    request = {"confirmed": True, "reference": row["reference"]}
    if kind == "sale":
        request.update(customer_id=row["customer_id"], total=_naira(row["total_kobo"]), paid=_naira(row["paid_kobo"]))
    elif kind == "repayment":
        request.update(customer_id=row["customer_id"], amount=_naira(row["amount_kobo"]))
    else:
        request.update(amount=_naira(row["amount_kobo"]), category=row["category"], description=row["description"])
    return _payload_commitment(kind, request)


def _naira(kobo):
    whole, fraction = divmod(kobo, 100)
    return f"{whole}.{fraction:02d}"


def _history(db):
    return sha({table: _row_digest(db, table).hex() for table in HISTORY_TABLES})


@dataclass(frozen=True)
class HistoryCheckpoint:
    source_id: str
    backup_sha256: str
    history_sha256: str


@dataclass(frozen=True)
class ArchiveEvidence:
    manifest: dict
    manifest_sha256: str


def verify_archive(path, expected):
    """Validate exact content against a separately retained current commitment."""
    manifest = expected.manifest
    try:
        wire = path.read_bytes()
        content = json.loads(wire)
        records = content["records"]
        if (sha(manifest) != expected.manifest_sha256 or manifest["version"] != 1
                or wire != canonical(content) or content.keys() != {"archive_id", "records"}
                or content["archive_id"] != manifest["archive_id"]
                or hashlib.sha256(wire).hexdigest() != manifest["content_sha256"]
                or len(records) != manifest["count"]
                or sha(records) != manifest["records_sha256"]
                or sha([record["ledger_digest"] for record in records]) != manifest["ledger_links_sha256"]
                or [record["attempt_id"] for record in records] != manifest["attempt_ids"]
                or len({record["attempt_id"] for record in records}) != len(records)
                or sha([[r["organization_id"], r["branch_id"]] for r in records]) != manifest["scope_sha256"]
                or any(r["digest"] != sha({k: v for k, v in r.items() if k != "digest"}) for r in records)):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        raise ReplayRejected("ARCHIVE_INTEGRITY_FAILURE") from None
    return records


class ReplayRetention:
    def __init__(self, path, source_id, archive_root, *, issued=(), archives=None, checkpoint=None,
                 restored_from=None):
        self.path = Path(path).resolve(strict=True)
        self.source_id = source_id
        stat = self.path.stat()
        self.file_identity = (stat.st_dev, stat.st_ino)
        self.archive_root = Path(archive_root).resolve(strict=True)
        self.issued = set(map(str, issued))
        self.archives = dict(archives or {})
        self.checkpoint = checkpoint
        self.restored_from = restored_from

    @classmethod
    def _initialize(cls, ledger, archive_root):
        source = str(uuid4())
        with ledger.connect() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO synthetic_replay_source VALUES (?)", (source,))
            for verb in ("UPDATE", "DELETE"):
                for table in PROTECTED:
                    db.execute(f"""CREATE TRIGGER {table}_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT,'Retained replay evidence'); END""")
                db.execute(f"""CREATE TRIGGER synthetic_journal_{verb} BEFORE {verb} ON recovery_attempts
                    WHEN EXISTS (SELECT 1 FROM synthetic_replay WHERE attempt_id=OLD.id)
                      OR EXISTS (SELECT 1 FROM synthetic_replay_hold WHERE attempt_id=OLD.id)
                    BEGIN SELECT RAISE(ABORT,'Retained journal evidence'); END""")
            for table, match in INSERT_GUARDS.items():
                db.execute(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
                    WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})
                    BEGIN SELECT RAISE(ABORT,'Retained replay evidence'); END""")
        return cls(ledger.database_path, source, archive_root)

    def mint(self):
        attempt = uuid4()
        self.issued.add(str(attempt))
        return attempt

    def _source(self, db):
        try:
            filename = db.execute("PRAGMA database_list").fetchone()[2]
            stat = self.path.stat()
            if (Path(filename).resolve() != self.path or (stat.st_dev, stat.st_ino) != self.file_identity
                    or not recognized_scope_versions(db)
                    or [row[0] for row in db.execute("SELECT id FROM synthetic_replay_source")] != [self.source_id]):
                raise ReplayRejected("UNKNOWN_OUTCOME")
            if self.restored_from is not None and (
                self.checkpoint is None or self.checkpoint.source_id != self.source_id
                or self.checkpoint.backup_sha256 != self.restored_from
                or _history(db) != self.checkpoint.history_sha256
            ):
                raise ReplayRejected("UNKNOWN_OUTCOME")
        except (OSError, sqlite3.Error, ValueError):
            raise ReplayRejected("UNKNOWN_OUTCOME") from None

    def require_new(self, db, attempt):
        if self.restored_from is not None or str(attempt) not in self.issued:
            raise ReplayRejected("UNKNOWN_OUTCOME")

    def checkpoint_for(self, backup):
        with closing(_open_snapshot(backup)) as db:
            if db.execute("SELECT id FROM synthetic_replay_source").fetchall() != [(self.source_id,)]:
                raise ReplayRejected("UNKNOWN_OUTCOME")
            return HistoryCheckpoint(self.source_id, fingerprint(backup), _history(db))

    def _guard(self, db, attempt):
        row = db.execute("SELECT * FROM synthetic_replay WHERE attempt_id=?", (str(attempt),)).fetchone()
        if row is None:
            return None
        record = dict(row)
        if record["digest"] != sha({key: value for key, value in record.items() if key != "digest"}):
            raise ReplayRejected("REPLAY_INTEGRITY_FAILURE")
        return record

    def _link(self, ledger, db, record):
        kind = record["kind"]
        row = ledger._find_transaction(db, record["branch_id"], kind, record["transaction_id"], by_id=True)
        if row is None:
            raise ReplayRejected("FINANCIAL_LINK_MISMATCH")
        commitment = _ledger_projection(kind, row)
        link = sha([record["branch_id"], kind, row["id"], row["created_at"], commitment])
        if commitment != record["commitment"] or record["ledger_digest"] != link:
            raise ReplayRejected("FINANCIAL_LINK_MISMATCH")

    def record(self, ledger, db, scope, attempt, kind, payload, transaction_id):
        row = ledger._find_transaction(db, scope.branch_id, kind, transaction_id, by_id=True)
        commitment = _payload_commitment(kind, payload)
        if row is None or _ledger_projection(kind, row) != commitment:
            raise ReplayRejected("FINANCIAL_LINK_MISMATCH")
        created = db.execute("SELECT created_at FROM recovery_attempts WHERE id=?", (str(attempt),)).fetchone()[0]
        record = dict(attempt_id=str(attempt), organization_id=scope.organization_id, branch_id=scope.branch_id,
                      actor_id=scope.user_id, kind=kind, transaction_id=transaction_id, reference=row["reference"],
                      commitment=commitment, ledger_digest=sha([scope.branch_id, kind, transaction_id,
                                                                row["created_at"], commitment]),
                      journal_id=str(attempt), committed_at=created, version=1, status="committed", retention="retain")
        data = (*record.values(), sha(record))
        db.execute("INSERT INTO synthetic_replay VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", data)

    def lookup(self, ledger, db, scope, attempt, *, kind=None, payload=None, authorize_kind=None):
        self._source(db)
        active = db.execute("SELECT 1 FROM recovery_attempts WHERE id=?", (str(attempt),)).fetchone()
        record = self._guard(db, attempt)
        if record is None:
            if active:
                raise ReplayRejected("UNKNOWN_OUTCOME")
            return None
        if (record["organization_id"], record["branch_id"], record["actor_id"]) != (
            scope.organization_id, scope.branch_id, scope.user_id,
        ):
            raise ReplayRejected("SCOPE_CONFLICT")
        if authorize_kind is not None:
            authorize_kind(record["kind"])
        if kind is not None and (kind != record["kind"] or _payload_commitment(kind, payload) != record["commitment"]):
            raise ReplayRejected("PAYLOAD_CONFLICT")
        archived = db.execute("SELECT archive_id,manifest_sha256 FROM synthetic_replay_archive WHERE attempt_id=?",
                              (str(attempt),)).fetchone()
        if archived:
            expected = self.archives.get(archived[0])
            if (expected is None or expected.manifest_sha256 != archived[1]
                    or expected.manifest["source_id"] != self.source_id
                    or expected.manifest["source_schema"] != list(recognized_scope_versions(db))
                    or verify_archive(self.archive_root / (archived[0] + ".json"), expected) != [record]):
                raise ReplayRejected("ARCHIVE_INTEGRITY_FAILURE")
            # Archived projection deliberately does not consult the active journal payload.
        elif active:
            try:
                row, original = _attempt(db, scope, attempt)
                verified = _verify_commit(ledger, db, row, original)
                if verified["id"] != record["transaction_id"]:
                    raise RecoveryConflict()
            except (RecoveryNotFound, RecoveryConflict):
                raise ReplayRejected("UNKNOWN_OUTCOME") from None
        else:
            raise ReplayRejected("UNKNOWN_OUTCOME")
        self._link(ledger, db, record)
        return {"id": record["transaction_id"], "status": "committed"}

    def archive(self, ledger, attempt, *, archive_id=None):
        """Trusted disposable maintenance, one committed attempt per archive."""
        archive_id = str(archive_id or uuid4())
        if str(UUID(archive_id)) != archive_id:
            raise ReplayRejected("ARCHIVE_INTEGRITY_FAILURE")
        target = self.archive_root / (archive_id + ".json")
        staged = None
        accepted = None
        try:
            with ledger.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self._source(db)
                if self.restored_from is not None or db.execute(
                    "SELECT 1 FROM synthetic_replay_hold WHERE attempt_id=?", (str(attempt),),
                ).fetchone():
                    raise ReplayRejected("HELD_OR_UNRECONCILED")
                record = self._guard(db, attempt)
                if record is None or db.execute(
                    "SELECT 1 FROM synthetic_replay_archive WHERE attempt_id=? OR archive_id=?",
                    (str(attempt), archive_id),
                ).fetchone():
                    raise ReplayRejected("ARCHIVE_CASE_UNAVAILABLE")
                scope = SimpleNamespace(organization_id=record["organization_id"],
                                        branch_id=record["branch_id"], user_id=record["actor_id"])
                try:
                    row, original = _attempt(db, scope, attempt)
                    if _verify_commit(ledger, db, row, original)["id"] != record["transaction_id"]:
                        raise RecoveryConflict()
                except (RecoveryNotFound, RecoveryConflict):
                    raise ReplayRejected("UNKNOWN_OUTCOME") from None
                self._link(ledger, db, record)
                records = [record]
                wire = canonical({"archive_id": archive_id, "records": records})
                manifest = dict(version=1, archive_id=archive_id, source_id=self.source_id,
                                source_schema=list(recognized_scope_versions(db)),
                                created_at=datetime.now(timezone.utc).isoformat(),
                                attempt_ids=[str(attempt)], count=1, records_sha256=sha(records),
                                scope_sha256=sha([[record["organization_id"], record["branch_id"]]]),
                                ledger_links_sha256=sha([record["ledger_digest"]]),
                                content_sha256=hashlib.sha256(wire).hexdigest(),
                                source_history_sha256=_history(db), retention="retain", verification="verified")
                expected = ArchiveEvidence(manifest, sha(manifest))
                with NamedTemporaryFile(dir=self.archive_root, delete=False) as temporary:
                    staged = Path(temporary.name)
                    temporary.write(wire)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                if verify_archive(staged, expected) != records:
                    raise ReplayRejected("ARCHIVE_INTEGRITY_FAILURE")
                os.link(staged, target)
                db.execute("INSERT INTO synthetic_replay_archive VALUES (?,?,?)",
                           (str(attempt), archive_id, expected.manifest_sha256))
                self.archives[archive_id] = accepted = expected
            return expected
        except Exception:
            if accepted is not None:
                self.archives.pop(archive_id, None)
            raise
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
