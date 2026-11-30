"""Disposable customer request registry for the unmounted branch router."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import RFC_4122, UUID, uuid4

from app.api.branch_writes import Customer
from app.operations.migration_reconciliation import FINANCIAL, _open_snapshot, _row_digest, _schema
from app.operations.pilot import verify_database
from app.services.authorization import recognized_scope_versions
from app.services.recovery import RecoveryConflict
from tests.admission_crypto import sha
from tests.replay_retention_harness import HistoryCheckpoint, PROTECTED as REPLAY_TABLES


VERSION = 1
OPERATION = "customer.create"
TABLES = ("synthetic_customer_source", "synthetic_customer_keys", "synthetic_customer_requests")
HISTORY = (*TABLES, "businesses", "organizations", "branches", "customers",
           "recovery_attempts", "recovery_operator_audit", *FINANCIAL)
SCHEMA = """
CREATE TABLE synthetic_customer_source (
    id TEXT PRIMARY KEY NOT NULL, version INTEGER NOT NULL CHECK(version=1),
    frozen INTEGER NOT NULL CHECK(frozen IN (0,1))
) STRICT;
CREATE TABLE synthetic_customer_keys (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=36),
    consumed INTEGER NOT NULL CHECK(consumed IN (0,1))
) STRICT;
CREATE TABLE synthetic_customer_requests (
    id TEXT PRIMARY KEY NOT NULL REFERENCES synthetic_customer_keys(id),
    operation TEXT NOT NULL CHECK(operation='customer.create'),
    organization_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    commitment TEXT NOT NULL CHECK(length(commitment)=64),
    customer_id TEXT NOT NULL UNIQUE CHECK(length(customer_id)=36),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    version INTEGER NOT NULL CHECK(version=1),
    status TEXT NOT NULL CHECK(status='committed'),
    digest TEXT NOT NULL CHECK(length(digest)=64),
    FOREIGN KEY (organization_id, branch_id) REFERENCES branches(organization_id, id),
    FOREIGN KEY (branch_id, customer_id) REFERENCES customers(business_id,id)
) STRICT;
CREATE TRIGGER synthetic_customer_source_freeze BEFORE UPDATE ON synthetic_customer_source
WHEN OLD.id<>NEW.id OR OLD.version<>NEW.version OR OLD.frozen<>0 OR NEW.frozen<>1
BEGIN SELECT RAISE(ABORT, 'Invalid writer transition'); END;
CREATE TRIGGER synthetic_customer_key_commit BEFORE UPDATE ON synthetic_customer_keys
WHEN OLD.id<>NEW.id OR OLD.consumed<>0 OR NEW.consumed<>1
BEGIN SELECT RAISE(ABORT, 'Invalid key transition'); END;
CREATE TRIGGER synthetic_customer_key_no_financial_reuse BEFORE INSERT ON recovery_attempts
WHEN EXISTS (SELECT 1 FROM synthetic_customer_keys WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'Customer key already reserved'); END;
"""


class CustomerRequestRejected(RecoveryConflict):
    """Redacted reason. The route uses one generic outward conflict."""


@dataclass(frozen=True)
class CustomerResult:
    customer_id: str
    classification: str


def _parse_key(headers):
    try:
        if type(headers) is not list or len(headers) != 1 or len(headers[0]) != 36:
            raise ValueError()
        candidate = UUID(headers[0])
        if str(candidate) != headers[0] or candidate.version != 4 or candidate.variant != RFC_4122:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Expected one canonical UUIDv4 Idempotency-Key") from None
    return str(candidate)


def _commitment(name):
    # Preserve the ledger's whitespace boundary and all other spelling.
    return sha([VERSION, OPERATION, {"name": name.strip()}])


def _registry_schema(db):
    schema = _schema(db)
    return sha({key: tuple(value) for key, value in schema.items() if key.startswith("synthetic_customer_")})


def _history(db):
    tables = _schema(db)
    selected = (*HISTORY, *(table for table in REPLAY_TABLES if table in tables))
    return sha({table: _row_digest(db, table).hex() for table in selected})


class CustomerRequests:
    def __init__(self, path, source_id, schema_digest, file_identity, *, restored_from=None, checkpoint=None):
        self.path = Path(path).resolve(strict=True)
        self.source_id = source_id
        self.schema_digest = schema_digest
        self.file_identity = tuple(file_identity)
        self.restored_from = restored_from
        self.checkpoint = checkpoint

    @staticmethod
    def _identity(path):
        stat = Path(path).stat()
        return stat.st_dev, stat.st_ino

    @classmethod
    def _initialize(cls, ledger):
        """Explicit setup by a trusted disposable fixture. No application startup use."""
        source = str(uuid4())
        with ledger.connect() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO synthetic_customer_source VALUES (?,1,0)", (source,))
            for table in TABLES:
                actions = ("DELETE", "UPDATE") if table == TABLES[2] else ("DELETE",)
                for verb in actions:
                    db.execute(f"""CREATE TRIGGER {table}_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'Retained customer request evidence'); END""")
                match = "1" if table == TABLES[0] else "id=NEW.id"
                if table == TABLES[2]:
                    match += " OR customer_id=NEW.customer_id"
                db.execute(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
                    WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})
                    BEGIN SELECT RAISE(ABORT, 'Retained customer request evidence'); END""")
            schema = _registry_schema(db)
        return cls(ledger.database_path, source, schema, cls._identity(ledger.database_path))

    def _source(self, db):
        path = Path(db.execute("PRAGMA database_list").fetchone()[2])
        if (path.resolve() != self.path or self._identity(path) != self.file_identity
                or not recognized_scope_versions(db) or _registry_schema(db) != self.schema_digest):
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        source = [tuple(row) for row in db.execute("SELECT * FROM synthetic_customer_source")]
        if len(source) != 1 or source[0][:2] != (self.source_id, VERSION):
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        if self.restored_from is None:
            if source[0][2]:
                raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        elif (self.checkpoint is None or self.checkpoint.source_id != self.source_id
              or self.checkpoint.backup_sha256 != self.restored_from or self.checkpoint.history_sha256 != _history(db)):
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")

    def _reject_financial_occupancy(self, db, key):
        if db.execute("SELECT 1 FROM recovery_attempts WHERE id=?", (key,)).fetchone() or (
            "synthetic_replay" in _schema(db)
            and db.execute("SELECT 1 FROM synthetic_replay WHERE attempt_id=?", (key,)).fetchone()
        ):
            raise CustomerRequestRejected("KEY_CONFLICT")

    def reject_financial_key(self, db, attempt):
        if db.execute("SELECT 1 FROM synthetic_customer_keys WHERE id=?", (str(attempt),)).fetchone():
            raise CustomerRequestRejected("KEY_CONFLICT")

    def issue(self, ledger, key):
        """Record externally approved fresh caller UUIDs in the admitted fixture."""
        parsed = _parse_key([str(key)])
        with ledger._using_connection(immediate=True) as db:
            self._source(db)
            if self.restored_from is not None:
                raise CustomerRequestRejected("UNKNOWN_OUTCOME")
            self._reject_financial_occupancy(db, parsed)
            db.execute("INSERT INTO synthetic_customer_keys VALUES (?,0)", (parsed,))

    def checkpoint_for(self, backup):
        verified = verify_database(backup)
        with closing(_open_snapshot(backup)) as db:
            if (db.execute("SELECT id,version FROM synthetic_customer_source").fetchall() != [(self.source_id, VERSION)]
                    or _registry_schema(db) != self.schema_digest):
                raise CustomerRequestRejected("UNKNOWN_OUTCOME")
            return HistoryCheckpoint(self.source_id, verified["sha256"], _history(db))

    def _lookup(self, db, scope, key, commitment):
        row = db.execute("SELECT * FROM synthetic_customer_requests WHERE id=?", (key,)).fetchone()
        if row is None:
            return None
        record = dict(row)
        digest = record.pop("digest")
        if (digest != sha(record) or record["version"] != VERSION or record["status"] != "committed"
                or record["operation"] != OPERATION):
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        if (record["organization_id"], record["branch_id"], record["actor_id"]) != (
            scope.organization_id, scope.branch_id, scope.user_id,
        ):
            raise CustomerRequestRejected("SCOPE_CONFLICT")
        if record["commitment"] != commitment:
            raise CustomerRequestRejected("KEY_CONFLICT")
        customer = db.execute("SELECT name FROM customers WHERE id=? AND business_id=?",
                              (record["customer_id"], scope.branch_id)).fetchone()
        # Check exact displayed name, including the fact that the original was stored trimmed.
        if not customer or customer[0] != customer[0].strip() or _commitment(customer[0]) != commitment:
            raise CustomerRequestRejected("CUSTOMER_LINK_MISMATCH")
        return CustomerResult(record["customer_id"], "EXACT_REPLAY")

    def _record(self, db, scope, key, commitment, customer_id):
        timestamp = db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
        evidence = dict(id=key, operation=OPERATION, organization_id=scope.organization_id, branch_id=scope.branch_id,
                        actor_id=scope.user_id, commitment=commitment, customer_id=customer_id,
                        created_at=timestamp, version=VERSION, status="committed")
        db.execute("INSERT INTO synthetic_customer_requests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (*evidence.values(), sha(evidence)))
        if db.execute("UPDATE synthetic_customer_keys SET consumed=1 WHERE id=? AND consumed=0", (key,)).rowcount != 1:
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")

    def create(self, ledger, db, scope, headers, request):
        if not db.in_transaction:
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        key = _parse_key(headers)
        name = Customer.model_validate(request).name.strip()
        if not name:
            raise ValueError("Customer name is required")
        commitment = _commitment(name)
        self._source(db)
        self._reject_financial_occupancy(db, key)
        issued = db.execute("SELECT consumed FROM synthetic_customer_keys WHERE id=?", (key,)).fetchone()
        if issued is None:
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        result = self._lookup(db, scope, key, commitment)
        if result and issued[0] == 1:
            return result
        if result or issued[0] or self.restored_from is not None:
            raise CustomerRequestRejected("UNKNOWN_OUTCOME")
        customer_id = ledger.create_customer(scope.branch_id, name, _db=db)
        self._record(db, scope, key, commitment, customer_id)
        return CustomerResult(customer_id, "CREATED")
