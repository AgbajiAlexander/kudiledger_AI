"""Synthetic pair capture and signed custody. No application route uses this fixture."""

import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID, uuid4

from app.conversation.durable import _file_digest, _timestamp
from app.operations.migration_reconciliation import FINANCIAL
from app.operations.pilot import backup_database
from tests.admission_crypto import canonical, sha, sign
from tests.checkpoint_custody import _signature_valid
from tests import customer_idempotency_harness as customer_registry
from tests import replay_retention_harness as replay_registry


GENESIS = "0" * 64
PROPOSAL = b"KudiLedger synthetic coordinated pair v1\0"
ACCEPTANCE = b"KudiLedger synthetic custody acceptance v1\0"
DISCLOSURE = b"KudiLedger synthetic custody disclosure v1\0"
FREEZE = b"KudiLedger synthetic custody observed pair v1\0"
STALE = "CHECKPOINT_STALE"
CONFLICT = "CHECKPOINT_CONFLICT"
UNAVAILABLE = "CUSTODY_UNAVAILABLE"
CONTINUITY = "PAIR_CONTINUITY_UNKNOWN"

CONVERSATION = ("revisions", "receipts", "reservations", "attempts", "outcomes", "transitions",
                "ledger_bindings", "ledger_post_starts", "ledger_results", "investigation_audit")
LEDGER = (*FINANCIAL, "recovery_operator_audit", "synthetic_replay", "synthetic_replay_archive",
          "synthetic_customer_requests", "synthetic_conversation_links")


class CustodyError(ValueError):
    pass


@contextmanager
def database(path, *, read=True, immutable=False):
    mode = "ro" if read else "rw"
    uri = Path(path).resolve().as_uri() + "?mode=" + mode + ("&immutable=1" if immutable else "")
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
        yield db


def append_only(db, table, match):
    for verb in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER {table}_no_{verb} BEFORE {verb} ON {table}
            BEGIN SELECT RAISE(ABORT,'Retained custody evidence'); END""")
    db.execute(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
        WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})
        BEGIN SELECT RAISE(ABORT,'Retained custody evidence'); END""")


def initialize(path, schema, table, match):
    with Path(path).open("xb"):
        pass
    with database(path, read=False) as db:
        db.execute(schema)
        append_only(db, table, match)


@dataclass(frozen=True)
class Signed:
    content: bytes
    signature: bytes

    @property
    def digest(self):
        return sha([self.content.decode("ascii"), self.signature.hex()])

    def verify(self, public, domain):
        try:
            value = json.loads(self.content)
            if type(value) is dict and canonical(value) == self.content and _signature_valid(public, domain + self.content, self.signature):
                return value
        except (ValueError, TypeError, OSError):
            pass
        raise CustodyError(CONFLICT)


def signed(private, domain, value):
    content = canonical(value)
    return Signed(content, sign(private, domain + content))


def ledger_identity(db):
    replay = db.execute("SELECT id FROM synthetic_replay_source").fetchone()[0]
    customer = db.execute("SELECT id FROM synthetic_customer_source").fetchone()[0]
    return {"ledger": sha([1, replay, customer]), "replay": replay, "customer": customer}


def snapshot(path, tables, prefixes=None):
    path = Path(path)
    try:
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise CustodyError(CONTINUITY)
        digest = _file_digest(path)
        with database(path, immutable=True) as db:
            identities = ({"conversation": db.execute("SELECT source FROM metadata").fetchone()[0]}
                          if tables is CONVERSATION else ledger_identity(db))
            histories = {} if tables is CONVERSATION else {
                "replay": replay_registry._history(db), "customer": customer_registry._history(db),
            }
            marks = {}
            for table in tables:
                rows = list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                if prefixes:
                    count, previous = prefixes[table]
                    if len(rows) < count or sha(rows[:count]) != previous:
                        raise CustodyError(CONFLICT)
                marks[table] = [len(rows), sha(rows)]
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise CustodyError(CONFLICT)
        if digest != _file_digest(path):
            raise CustodyError(CONFLICT)
        return {"sha256": digest, "identities": identities, "marks": marks, "histories": histories}
    except (OSError, sqlite3.Error) as error:
        raise CustodyError(UNAVAILABLE) from error


class Producer:
    def __init__(self, path, private):
        self.path, self.private = path, private

    def initialize(self):
        initialize(self.path, "CREATE TABLE proposals(id TEXT PRIMARY KEY, content BLOB, signature BLOB) STRICT",
                   "proposals", "id=NEW.id")

    def propose(self, freeze, public):
        value = freeze.verify(public, FREEZE)
        candidate = {**value, "id": str(uuid4()), "freeze_signature": freeze.signature.hex()}
        proposal = signed(self.private, PROPOSAL, candidate)
        with database(self.path, read=False) as db:
            self._insert(db, candidate["id"], proposal)
        return proposal

    @staticmethod
    def _insert(db, identity, proposal):
        db.execute("INSERT INTO proposals VALUES (?,?,?)", (identity, proposal.content, proposal.signature))


@dataclass(frozen=True)
class Trust:
    identity: str
    producer: bytes
    custodian: bytes
    conversation: str
    replay: str
    customer: str


class CustodyReader:
    def __init__(self, path, trust, latest_witness):
        if trust.producer == trust.custodian:
            raise CustodyError(CONFLICT)
        self.path, self.trust, self.latest_witness = path, trust, latest_witness

    def _history(self, db):
        head, previous = GENESIS, None
        history = []
        for i, row in enumerate(db.execute("SELECT * FROM custody ORDER BY sequence"), 1):
            proposal = Signed(row["proposal"], row["producer_signature"])
            receipt = Signed(row["receipt"], row["custodian_signature"])
            value = proposal.verify(self.trust.producer, PROPOSAL)
            statement = receipt.verify(self.trust.custodian, ACCEPTANCE)
            if (row["sequence"] != i or row["id"] != value["id"]
                    or value["version"] != 1 or value["sequence"] != i or value["previous"] != head
                    or statement != self.statement(value, proposal, statement.get("accepted_at"))):
                raise CustodyError(CONFLICT)
            self._sources(value)
            head, previous = receipt.digest, value
            history.append((head, previous, receipt))
        return history

    def statement(self, value, proposal, accepted_at):
        return {
            "version": 1, "custodian": self.trust.identity, "status": "accepted",
            "checkpoint": proposal.digest, "sequence": value["sequence"], "previous": value["previous"],
            "accepted_at": accepted_at, "conversation": self.trust.conversation,
            "ledger": sha([1, self.trust.replay, self.trust.customer]),
            "replay": self.trust.replay, "customer": self.trust.customer,
        }

    def _sources(self, value):
        if (value["conversation"]["identities"] != {"conversation": self.trust.conversation}
                or value["ledger"]["identities"] != {"ledger": sha([1, self.trust.replay, self.trust.customer]),
                                                       "replay": self.trust.replay, "customer": self.trust.customer}):
            raise CustodyError(CONFLICT)

    @contextmanager
    def current(self):
        with ExitStack() as stack:
            try:
                history = self._history(stack.enter_context(database(self.path)))
                if not history or history[-1][0] != self.latest_witness():
                    raise CustodyError(UNAVAILABLE)
            except (OSError, sqlite3.Error) as error:
                raise CustodyError(UNAVAILABLE) from error
            yield history[-1]

    def history(self):
        try:
            with database(self.path) as db:
                history = self._history(db)
                if not history or history[-1][0] != self.latest_witness():
                    raise CustodyError(UNAVAILABLE)
                return tuple(item[2] for item in history)
        except (OSError, sqlite3.Error) as error:
            raise CustodyError(UNAVAILABLE) from error

    def pair(self, current, history, paths):
        head, value, _ = current
        if history is None or history.checkpoint is None:
            raise CustodyError(CONTINUITY)
        if asdict(history.checkpoint) != value["checkpoints"]:
            raise CustodyError(STALE)
        if tuple(map(Path, paths)) != (history.conversation.path, history.replay.path):
            raise CustodyError(CONTINUITY)
        for path, name in zip(paths, ("conversation", "ledger"), strict=True):
            try:
                if _file_digest(Path(path)) != value[name]["sha256"]:
                    raise CustodyError(CONFLICT)
            except OSError as error:
                raise CustodyError(UNAVAILABLE) from error
        return head


class Custodian(CustodyReader):
    def __init__(self, path, trust, latest_witness, private, clock, *, live=None):
        super().__init__(path, trust, latest_witness)
        self.private, self.clock, self.live = private, clock, live

    def initialize(self):
        initialize(self.path, """CREATE TABLE custody(
            sequence INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, proposal BLOB NOT NULL,
            producer_signature BLOB NOT NULL, receipt BLOB NOT NULL, custodian_signature BLOB NOT NULL
        ) STRICT""", "custody", "sequence=NEW.sequence OR id=NEW.id")

    def observe_pair(self, conversation, ledger, sequence, previous):
        adapter = self.live
        if adapter is None or adapter.checkpoint is not None:
            raise CustodyError(CONTINUITY)
        # Pair observations are signed only from an independently coordinated capture.
        # The locks follow the existing posting order and never mutate the ledger.
        with adapter.conversation._transaction(), adapter._ledger(write=True):
            conversation_checkpoint = adapter.conversation.backup_fixture(conversation)
            ledger_backup = backup_database(adapter.replay.path, ledger)
        value = {
            "version": 1, "sequence": sequence, "previous": previous,
            "created_at": _timestamp(self.clock()), "capture": "paired-writer-freeze-v1",
            "conversation": snapshot(conversation, CONVERSATION), "ledger": snapshot(ledger, LEDGER),
            "checkpoints": {
                "conversation": asdict(conversation_checkpoint),
                "replay": asdict(adapter.replay.checkpoint_for(ledger)),
                "customer": asdict(adapter.customers.checkpoint_for(ledger)),
            },
        }
        self._sources(value)
        if (value["conversation"]["sha256"] != conversation_checkpoint.sha256
                or value["ledger"]["sha256"] != ledger_backup["sha256"]):
            raise CustodyError(CONFLICT)
        return signed(self.private, FREEZE, value)

    def accept(self, proposal, conversation, ledger):
        value = proposal.verify(self.trust.producer, PROPOSAL)
        try:
            if (type(value["version"]) is not int or value["version"] != 1 or value["capture"] != "paired-writer-freeze-v1"
                    or type(value["sequence"]) is not int or value["sequence"] <= 0
                    or str(UUID(value["id"])) != value["id"]):
                raise CustodyError(CONFLICT)
            self._sources(value)
            observation = {name: item for name, item in value.items() if name not in {"id", "freeze_signature"}}
            Signed(canonical(observation), bytes.fromhex(value["freeze_signature"])).verify(self.trust.custodian, FREEZE)
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise CustodyError(CONFLICT) from error
        with database(self.path, read=False) as db:
            history = self._history(db)
            head, prior = history[-1][:2] if history else (GENESIS, None)
            for _, accepted, receipt in history:
                if value["id"] == accepted["id"]:
                    if proposal.digest != receipt.verify(self.trust.custodian, ACCEPTANCE)["checkpoint"]:
                        raise CustodyError(CONFLICT)
                    return receipt
            if head != self.latest_witness():
                raise CustodyError(UNAVAILABLE)
            if value["previous"] != head or value["sequence"] != len(history) + 1:
                raise CustodyError(STALE)
            for path, tables, name in ((conversation, CONVERSATION, "conversation"), (ledger, LEDGER, "ledger")):
                if snapshot(path, tables, prior[name]["marks"] if prior else None) != value[name]:
                    raise CustodyError(CONFLICT)
            checkpoints = value["checkpoints"]
            if (checkpoints["conversation"] != {"source": self.trust.conversation,
                                                "sha256": value["conversation"]["sha256"]}
                    or checkpoints["replay"]["source_id"] != self.trust.replay
                    or checkpoints["customer"]["source_id"] != self.trust.customer
                    or any(checkpoints[k]["backup_sha256"] != value["ledger"]["sha256"]
                           or checkpoints[k]["history_sha256"] != value["ledger"]["histories"][k]
                           for k in ("replay", "customer"))):
                raise CustodyError(CONFLICT)
            receipt = signed(self.private, ACCEPTANCE, self.statement(value, proposal, _timestamp(self.clock())))
            receipt.verify(self.trust.custodian, ACCEPTANCE)
            self._insert(db, value, proposal, receipt)
        return receipt

    def approve(self, case, reviewer, grant, reveal):
        with self.current() as (head, _, _):
            return signed(self.private, DISCLOSURE, disclosure(self.trust, head, case, reviewer, grant, reveal))

    @staticmethod
    def _insert(db, value, proposal, receipt):
        db.execute("INSERT INTO custody VALUES (?,?,?,?,?,?)", (value["sequence"], value["id"], proposal.content,
                   proposal.signature, receipt.content, receipt.signature))


def disclosure(trust, head, case, reviewer, grant, reveal):
    return {"version": 1, "custodian": trust.identity, "checkpoint": head,
            "case": case, "reviewer": reviewer, "grant": grant, "reveal": bool(reveal)}


class Witness:
    """Separate synthetic latest-head register. Only a valid next acceptance can advance it."""

    def __init__(self, path, trust):
        self.path, self.trust = path, trust

    def initialize(self):
        initialize(self.path, """CREATE TABLE witness(sequence INTEGER PRIMARY KEY, digest TEXT UNIQUE,
            receipt BLOB NOT NULL, signature BLOB NOT NULL) STRICT""", "witness",
            "sequence=NEW.sequence OR digest=NEW.digest")

    def _head(self, db):
        sequence, head = 0, GENESIS
        for row in db.execute("SELECT * FROM witness ORDER BY sequence"):
            receipt = Signed(row["receipt"], row["signature"])
            statement = receipt.verify(self.trust.custodian, ACCEPTANCE)
            sequence += 1
            self._check(statement, sequence, head)
            if row["sequence"] != sequence or row["digest"] != receipt.digest:
                raise CustodyError(CONFLICT)
            head = receipt.digest
        return sequence, head

    def _check(self, statement, sequence, head):
        if (statement.get("sequence") != sequence or statement.get("previous") != head
                or statement.get("version") != 1 or statement.get("status") != "accepted"
                or statement.get("custodian") != self.trust.identity
                or statement.get("conversation") != self.trust.conversation
                or statement.get("ledger") != sha([1, self.trust.replay, self.trust.customer])
                or statement.get("replay") != self.trust.replay
                or statement.get("customer") != self.trust.customer):
            raise CustodyError(CONFLICT)

    def latest(self):
        with database(self.path) as db:
            return self._head(db)[1]

    def advance(self, receipt):
        statement = receipt.verify(self.trust.custodian, ACCEPTANCE)
        with database(self.path, read=False) as db:
            sequence, head = self._head(db)
            if receipt.digest == head:
                return
            self._check(statement, sequence + 1, head)
            db.execute("INSERT INTO witness VALUES (?,?,?,?)",
                       (sequence + 1, receipt.digest, receipt.content, receipt.signature))
