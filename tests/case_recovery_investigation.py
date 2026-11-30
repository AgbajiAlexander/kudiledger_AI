"""Case-scoped recovery investigation, restricted to synthetic fixtures."""

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from app.api.branch_writes import verify_gated_attempt_snapshot
from app.operations.mapping_catchup import fingerprint
from app.operations.migration_reconciliation import _open_snapshot
from app.operations.pilot import verify_database
from app.services.authorization import recognized_scope_versions
from app.services.recovery import RecoveryConflict, RecoveryNotFound
from app.services.telemetry import StagingLedger
from tests.admission_crypto import canonical, sha, verify_signature


OPERATION = "verify_gated_commit"
AUTHORITY = "synthetic-recovery-case-review"
DOMAIN = b"KudiLedger synthetic recovery case v1\x00"
GENESIS = "0" * 64
MAX_APPROVAL_SECONDS = 900
MAX_CLOCK_SKEW = 5
SCHEMA = """
PRAGMA user_version=1;
CREATE TABLE principals (
    id TEXT PRIMARY KEY NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('operator','reviewer','other')),
    status TEXT NOT NULL CHECK(status IN ('active','disabled','revoked')),
    credential_hash TEXT UNIQUE, public_key BLOB
) STRICT;
CREATE TABLE cases (
    id TEXT PRIMARY KEY NOT NULL,
    operator TEXT NOT NULL REFERENCES principals(id),
    scope TEXT NOT NULL CHECK(json_valid(scope)),
    snapshot_identity TEXT NOT NULL CHECK(json_valid(snapshot_identity)),
    status TEXT NOT NULL CHECK(status IN ('requested','approved','closed','revoked')),
    approval_id TEXT UNIQUE,
    approval BLOB,
    CHECK((approval_id IS NULL) = (approval IS NULL))
) STRICT;
CREATE TABLE access_audit (
    sequence INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    request_id TEXT NOT NULL,
    payload TEXT NOT NULL CHECK(json_valid(payload)),
    previous TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE
) STRICT;
CREATE TRIGGER access_audit_no_update BEFORE UPDATE ON access_audit
BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER access_audit_no_delete BEFORE DELETE ON access_audit
BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER case_scope_fixed BEFORE UPDATE OF operator, scope, snapshot_identity ON cases
BEGIN SELECT RAISE(ABORT, 'case scope is immutable'); END;
CREATE TRIGGER case_state_order BEFORE UPDATE ON cases
WHEN NOT ((OLD.status='requested' AND NEW.status='approved' AND NEW.approval_id IS NOT NULL)
       OR (OLD.status IN ('requested','approved') AND NEW.status IN ('closed','revoked')
           AND NEW.approval_id IS OLD.approval_id AND NEW.approval IS OLD.approval))
BEGIN SELECT RAISE(ABORT, 'invalid case transition'); END;
CREATE TRIGGER case_no_delete BEFORE DELETE ON cases
BEGIN SELECT RAISE(ABORT, 'case history is retained'); END;
"""


class AccessDenied(PermissionError):
    pass


class AuditUnavailable(RuntimeError):
    pass


class Rejected(ValueError):
    """Internal redacted classification. Operator-facing denials are uniform."""


@dataclass(frozen=True)
class Scope:
    organization_id: str
    branch_id: str
    attempt_id: str
    snapshot_sha256: str
    operation: str = OPERATION


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def _hex(value, length):
    return type(value) is str and len(value) == length and all(c in "0123456789abcdef" for c in value)


def _scope_valid(scope):
    return (type(scope) is Scope and all(_uuid(value) for value in
                                        (scope.organization_id, scope.branch_id, scope.attempt_id))
            and _hex(scope.snapshot_sha256, 64) and scope.operation == OPERATION)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise Rejected("invalid_approval")
    return dict(pairs)


def _parse_approval(wire):
    try:
        if type(wire) is not bytes or len(wire) > 4096:
            raise ValueError()
        envelope = json.loads(wire.decode("ascii"), object_pairs_hook=_unique)
        if canonical(envelope) != wire or envelope.keys() != {"claims", "signature"}:
            raise ValueError()
        claims = envelope["claims"]
        if claims.keys() != {"case_id", "operator", "approver", "approval_id", "scope", "issued_at",
                            "expires_at", "version", "authority", "algorithm"}:
            raise ValueError()
        if not all(_uuid(claims[k]) for k in ("case_id", "operator", "approver", "approval_id")):
            raise ValueError()
        if not _scope_valid(Scope(**claims["scope"])) or not _hex(envelope["signature"], 128):
            raise ValueError()
        if not all(type(claims[k]) is int and 0 < claims[k] < 2**63 for k in ("issued_at", "expires_at")):
            raise ValueError()
        if (type(claims["version"]) is not int or claims["version"] != 1
                or claims["algorithm"] != "Ed25519" or claims["authority"] != AUTHORITY):
            raise Rejected("unsupported_approval")
    except Rejected:
        raise
    except (ValueError, TypeError, AttributeError, RecursionError):
        raise Rejected("invalid_approval") from None
    return claims, bytes.fromhex(envelope["signature"])


@lru_cache(maxsize=256)
def _valid_signature(public_key, message, signature):
    return verify_signature(public_key, message, signature)


def _credential_hash(credential):
    if type(credential) is str and 20 <= len(credential) <= 256:
        return hashlib.sha256(credential.encode()).hexdigest()
    return None


def _audit_head(db):
    previous = GENESIS
    for expected, (sequence, event, request, payload, prior, digest) in enumerate(
        db.execute("SELECT * FROM access_audit ORDER BY sequence"), 1,
    ):
        fields = json.loads(payload)
        if (sequence != expected or prior != previous
                or digest != sha([1, sequence, event, request, fields, prior])):
            raise AuditUnavailable("audit_chain_invalid")
        previous = digest
    return previous


def _identity(path):
    stat = path.stat()
    if not path.is_file() or path.is_symlink() or stat.st_nlink != 1:
        raise Rejected("snapshot_replaced")
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _snapshot_sql(action, table, column, database, source):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_TRANSACTION and table in {"BEGIN", "ROLLBACK"}:
        return sqlite3.SQLITE_OK
    # SQLite can report a table-only read with an empty column and no schema.
    main_read = database == "main" or (database is None and column == "")
    if action == sqlite3.SQLITE_READ and main_read and table in {
        "sqlite_master", "sqlite_schema", "kudiledger_schema_versions", "branches", "recovery_attempts",
        "sales", "repayments", "expenses", "businesses", "customers", "sale_reversals",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class CaseInvestigation:
    """Trusted fixture paths and clock are supplied by the test controller."""

    def __init__(self, root, clock):
        self.root = Path(root).resolve(strict=True)
        self.snapshot = self.root / "approved.sqlite"
        self.controls = self.root / "investigation.sqlite"
        self.clock = clock

    @classmethod
    def _initialize(cls, root, clock):
        instance = cls(root, clock)
        with instance.controls.open("xb"):
            pass
        with instance._transaction() as db:
            db.executescript(SCHEMA)
        return instance

    @contextmanager
    def _transaction(self):
        try:
            if (self.controls.is_symlink() or not self.controls.is_file()
                    or self.controls.stat().st_nlink != 1):
                raise AuditUnavailable("audit_unavailable")
            with closing(sqlite3.connect(self.controls.as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA recursive_triggers=ON")
                db.execute("BEGIN IMMEDIATE")
                yield db
        except (OSError, sqlite3.Error):
            raise AuditUnavailable("audit_unavailable") from None

    def _provision(self, role, *, public_key=None, status="active"):
        actor = str(uuid4())
        secret = secrets.token_urlsafe(32) if role in {"operator", "other"} else None
        with self._transaction() as db:
            db.execute("INSERT INTO principals VALUES (?,?,?,?,?)",
                       (actor, role, status, _credential_hash(secret), public_key))
        return actor, secret

    def _revoke_principal(self, actor):
        with self._transaction() as db:
            db.execute("UPDATE principals SET status='revoked' WHERE id=?", (actor,))

    def _end_case(self, case_id, *, revoke=False):
        with self._transaction() as db:
            db.execute("UPDATE cases SET status=? WHERE id=?", ("revoked" if revoke else "closed", case_id))

    def _actor(self, db, credential):
        return db.execute("SELECT id,role,status FROM principals WHERE credential_hash=?",
                          (_credential_hash(credential),)).fetchone()

    def _case(self, db, case_id):
        return db.execute("SELECT * FROM cases WHERE id=?", (case_id if _uuid(case_id) else None,)).fetchone()

    def _audit(self, db, request, case_id, actor, claims, scope, decision, outcome):
        previous = _audit_head(db)
        sequence = db.execute("SELECT count(*)+1 FROM access_audit").fetchone()[0]
        event = str(uuid4())
        known_case = case_id if _uuid(case_id) else None
        fields = {"case_id": known_case, "operator": actor["id"] if actor else None,
                  "approver": claims["approver"] if claims else None,
                  "approval_evidence_sha256": claims["evidence_sha256"] if claims else None,
                  "scope_commitment": sha(asdict(scope)) if scope else None,
                  "snapshot_sha256": scope.snapshot_sha256 if scope else None,
                  "operation": scope.operation if scope else OPERATION,
                  "decision": decision, "outcome": outcome, "timestamp": self.clock()}
        digest = sha([1, sequence, event, request, fields, previous])
        db.execute("INSERT INTO access_audit VALUES (?,?,?,?,?,?)",
                   (sequence, event, request, canonical(fields).decode(), previous, digest))
        return event

    def _audit_export(self):
        with self._transaction() as db:
            head = _audit_head(db)
            rows = [json.loads(row["payload"]) for row in db.execute("SELECT payload FROM access_audit ORDER BY sequence")]
        return {"events": rows, "head": head}

    def request_case(self, credential, scope):
        with self._transaction() as db:
            actor = self._actor(db, credential)
            allowed = actor and actor["role"] == "operator" and actor["status"] == "active" and _scope_valid(scope)
            if allowed:
                case_id = str(uuid4())
                identity = _identity(self.snapshot)
                db.execute(
                    "INSERT INTO cases(id,operator,scope,snapshot_identity,status) VALUES (?,?,?,?,'requested')",
                    (case_id, actor["id"], canonical(asdict(scope)).decode(), canonical(identity).decode()),
                )
                self._audit(db, str(uuid4()), case_id, actor, None, scope, "requested", "pending_approval")
            else:
                self._audit(db, str(uuid4()), None, actor, None, None, "denied", "case_request_denied")
        if not allowed:
            raise AccessDenied("investigation_denied")
        return case_id

    def _validate_approval(self, db, wire, case, scope):
        claims, signature = _parse_approval(wire)
        if claims["approver"] == claims["operator"]:
            raise Rejected("self_approval")
        reviewer = db.execute("SELECT * FROM principals WHERE id=?", (claims["approver"],)).fetchone()
        if not reviewer or reviewer["role"] != "reviewer" or reviewer["status"] != "active" or not reviewer["public_key"]:
            raise Rejected("untrusted_approver")
        if not _valid_signature(reviewer["public_key"], DOMAIN + canonical(claims), signature):
            raise Rejected("invalid_signature")
        now = self.clock()
        if (claims["issued_at"] > now + MAX_CLOCK_SKEW or claims["expires_at"] <= now
                or not 0 < claims["expires_at"] - claims["issued_at"] <= MAX_APPROVAL_SECONDS):
            raise Rejected("approval_outside_window")
        if (not case or claims["case_id"] != case["id"] or claims["operator"] != case["operator"]
                or claims["scope"] != asdict(scope)):
            raise Rejected("approval_binding_mismatch")
        return {**claims, "evidence_sha256": hashlib.sha256(wire).hexdigest()}

    def approve(self, case_id, wire):
        rejected = None
        with self._transaction() as db:
            case = self._case(db, case_id)
            scope = Scope(**json.loads(case["scope"])) if case else None
            claims = None
            try:
                claims = self._validate_approval(db, wire, case, scope)
                if case["status"] != "requested" or db.execute(
                    "SELECT 1 FROM cases WHERE approval_id=?", (claims["approval_id"],),
                ).fetchone():
                    raise Rejected("approval_already_used")
                db.execute("UPDATE cases SET approval_id=?, approval=?, status='approved' WHERE id=?",
                           (claims["approval_id"], wire, case_id))
            except Rejected as error:
                rejected = str(error)
            self._audit(db, str(uuid4()), case_id, None, claims, scope,
                        "denied" if rejected else "approved", rejected or "case_approved")
        if rejected:
            raise AccessDenied("investigation_denied")

    def _authorization(self, db, credential, case_id, assertion, request, *, reserve=False):
        actor = self._actor(db, credential)
        case = self._case(db, case_id)
        scope = claims = None
        try:
            if not actor:
                raise Rejected("unknown_operator")
            if actor["role"] != "operator" or actor["status"] != "active":
                raise Rejected(f"operator_{actor['status']}" if actor["role"] == "operator" else "operator_role_denied")
            if not case or case["operator"] != actor["id"]:
                raise Rejected("case_unavailable")
            scope = Scope(**json.loads(case["scope"]))
            if case["status"] != "approved":
                raise Rejected(f"case_{case['status']}")
            claims = self._validate_approval(db, case["approval"], case, scope)
            if assertion is not None:
                if type(assertion) is not Scope:
                    raise Rejected("invalid_scope_assertion")
                for field in ("organization_id", "branch_id", "attempt_id", "snapshot_sha256", "operation"):
                    if getattr(scope, field) != getattr(assertion, field):
                        raise Rejected(f"wrong_{field}")
        except Rejected as error:
            self._audit(db, request, case_id, actor, claims, scope, "denied", str(error))
            return None
        if reserve:
            self._audit(db, request, case_id, actor, claims, scope, "reserved", "before_snapshot")
        return actor, claims, scope, tuple(json.loads(case["snapshot_identity"]))

    def _read_result(self, scope, snapshot):
        try:
            verify_database(snapshot)
        except (ValueError, OSError, sqlite3.Error):
            raise Rejected("snapshot_corrupt") from None
        with closing(_open_snapshot(snapshot)) as db:
            db.row_factory = sqlite3.Row
            db.set_authorizer(_snapshot_sql)
            db.execute("BEGIN")
            try:
                known_schema = recognized_scope_versions(db)
            except PermissionError:
                known_schema = ()
            if not known_schema:
                raise Rejected("unsupported_snapshot_schema")
            if not db.execute("SELECT 1 FROM branches WHERE id=? AND organization_id=?",
                              (scope.branch_id, scope.organization_id)).fetchone():
                raise Rejected("snapshot_scope_missing")
            # Reuse the exact financial verification with no writable ledger construction.
            ledger = object.__new__(StagingLedger)
            try:
                verify_gated_attempt_snapshot(ledger, db, scope.organization_id, scope.branch_id, scope.attempt_id)
            except RecoveryNotFound:
                return "unresolved_or_missing"
            except RecoveryConflict:
                return "inconsistent"
            except sqlite3.DatabaseError as error:
                if getattr(error, "sqlite_errorcode", None) in {sqlite3.SQLITE_AUTH, sqlite3.SQLITE_READONLY}:
                    raise Rejected("unauthorized_snapshot_write") from None
                raise Rejected("snapshot_corrupt") from None
            return "committed_match"

    def _verified_copy(self, scope, expected_identity, copy):
        original = self.snapshot
        if original != self.root / "approved.sqlite" or original.resolve() != original:
            raise Rejected("snapshot_replaced")
        identity = _identity(original)
        if identity != expected_identity:
            raise Rejected("snapshot_replaced")
        if any(Path(str(original) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise Rejected("snapshot_not_standalone")
        with original.open("rb") as source, copy.open("xb") as target:
            stat = os.fstat(source.fileno())
            if (stat.st_dev, stat.st_ino) != identity[:2]:
                raise Rejected("snapshot_replaced")
            shutil.copyfileobj(source, target)
        if _identity(original) != identity or fingerprint(copy) != scope.snapshot_sha256:
            raise Rejected("snapshot_fingerprint_mismatch")
        return identity

    def investigate(self, credential, case_id, *, assertion=None):
        request = str(uuid4())
        with self._transaction() as db:
            access = self._authorization(db, credential, case_id, assertion, request, reserve=True)
        if not access:
            raise AccessDenied("investigation_denied")
        _, _, approved_scope, approved_identity = access
        failure = None
        result = identity = None
        try:
            with TemporaryDirectory(prefix="kld-case-read-", dir=self.root) as folder:
                snapshot = Path(folder) / "verified.sqlite"
                with self._transaction() as db:
                    access = self._authorization(db, credential, case_id, assertion, request)
                if not access:
                    raise AccessDenied("investigation_denied")
                identity = self._verified_copy(approved_scope, approved_identity, snapshot)
                with self._transaction() as db:
                    access = self._authorization(db, credential, case_id, assertion, request)
                if not access:
                    raise AccessDenied("investigation_denied")
                result = self._read_result(approved_scope, snapshot)
                if result not in {"committed_match", "unresolved_or_missing", "inconsistent"}:
                    raise Rejected("invalid_verification_result")
                if fingerprint(snapshot) != approved_scope.snapshot_sha256:
                    raise Rejected("snapshot_replaced")
        except AuditUnavailable:
            raise
        except AccessDenied:
            raise
        except Rejected as error:
            failure = str(error)
        except (OSError, ValueError, sqlite3.Error):
            failure = "snapshot_unavailable"

        with self._transaction() as db:
            access = self._authorization(db, credential, case_id, assertion, request)
            if access:
                actor, claims, scope, _ = access
                try:
                    if identity is not None and (_identity(self.snapshot) != identity
                                                 or fingerprint(self.snapshot) != scope.snapshot_sha256):
                        failure = "snapshot_replaced"
                except (OSError, Rejected):
                    failure = "snapshot_replaced"
                event = self._audit(db, request, case_id, actor, claims, scope,
                                    "failed" if failure else "completed", failure or result)
        if not access or failure:
            raise AccessDenied("investigation_denied")
        return {"case_id": case_id, "classification": result, "committed_match": result == "committed_match",
                "snapshot_sha256": approved_scope.snapshot_sha256, "verified_at": self.clock(), "audit_id": event}
