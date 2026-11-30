"""Explicitly initialized SQLite store for disposable synthetic conversations."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.conversation.engine import (
    ConversationEngine, DispatchOutcome, Draft, Envelope, MessageConflict, Reply, Route, State, _acknowledge, _hash,
    _validate_envelope,
)


SCHEMA = """
CREATE TABLE metadata (source TEXT PRIMARY KEY) STRICT;
CREATE TABLE enrollment (
    stream TEXT PRIMARY KEY NOT NULL, route TEXT NOT NULL, credential_digest TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), intents TEXT NOT NULL
) STRICT;
CREATE TABLE directory (
    organization TEXT NOT NULL, branch TEXT NOT NULL, customer TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY(organization, branch, customer)
) STRICT;
CREATE TABLE revisions (
    id TEXT PRIMARY KEY NOT NULL, stream TEXT NOT NULL REFERENCES enrollment(stream),
    revision INTEGER NOT NULL CHECK(revision > 0), draft TEXT NOT NULL, expires TEXT NOT NULL, evidence TEXT NOT NULL,
    UNIQUE(stream,revision), UNIQUE(stream,id)
) STRICT;
CREATE TABLE current (
    stream TEXT PRIMARY KEY NOT NULL REFERENCES enrollment(stream), draft_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('awaiting_details','awaiting_customer_selection',
        'awaiting_confirmation','confirmation_reserved','confirmed','cancelled','rejected','expired','outcome_unknown')),
    changed TEXT NOT NULL, token_required INTEGER NOT NULL CHECK(token_required IN (0,1)),
    FOREIGN KEY(stream,draft_id) REFERENCES revisions(stream,id)
) STRICT;
CREATE TABLE receipts (
    stream TEXT NOT NULL REFERENCES enrollment(stream), message TEXT NOT NULL,
    content_digest TEXT NOT NULL, received TEXT NOT NULL, reply TEXT NOT NULL, draft_id TEXT,
    PRIMARY KEY(stream,message), FOREIGN KEY(stream,draft_id) REFERENCES revisions(stream,id)
) STRICT;
CREATE TABLE reservations (
    draft_id TEXT PRIMARY KEY NOT NULL, request_id TEXT NOT NULL UNIQUE,
    stream TEXT NOT NULL, message TEXT NOT NULL, reserved_at TEXT NOT NULL, commitment TEXT NOT NULL,
    UNIQUE(stream,message), FOREIGN KEY(stream,draft_id) REFERENCES revisions(stream,id),
    FOREIGN KEY(stream,message) REFERENCES receipts(stream,message)
) STRICT;
CREATE TABLE attempts (
    request_id TEXT PRIMARY KEY NOT NULL REFERENCES reservations(request_id), started_at TEXT NOT NULL
) STRICT;
CREATE TABLE outcomes (
    request_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts(request_id),
    result TEXT NOT NULL CHECK(result IN ('acknowledged','unknown','rejected')),
    recorded_at TEXT NOT NULL, evidence_digest TEXT NOT NULL
) STRICT;
CREATE TABLE transitions (
    sequence INTEGER PRIMARY KEY, stream TEXT NOT NULL REFERENCES enrollment(stream),
    draft_id TEXT NOT NULL REFERENCES revisions(id), state TEXT NOT NULL, changed TEXT NOT NULL
) STRICT;
CREATE TRIGGER current_insert_audit AFTER INSERT ON current
BEGIN INSERT INTO transitions(stream,draft_id,state,changed)
VALUES(NEW.stream,NEW.draft_id,NEW.state,NEW.changed); END;
CREATE TRIGGER current_update_audit AFTER UPDATE ON current
BEGIN INSERT INTO transitions(stream,draft_id,state,changed)
VALUES(NEW.stream,NEW.draft_id,NEW.state,NEW.changed); END;
CREATE TRIGGER current_no_delete BEFORE DELETE ON current
BEGIN SELECT RAISE(ABORT,'Retained conversation state'); END;
CREATE TRIGGER current_state_guard BEFORE UPDATE ON current
WHEN NOT (
    (OLD.draft_id=NEW.draft_id AND (
        (OLD.state IN ('awaiting_details','awaiting_customer_selection','awaiting_confirmation')
         AND NEW.state IN ('cancelled','rejected','expired'))
        OR (OLD.state='awaiting_confirmation' AND NEW.state='confirmation_reserved')
        OR (OLD.state='confirmation_reserved' AND NEW.state IN ('confirmed','rejected','outcome_unknown'))
    ))
    OR (OLD.draft_id<>NEW.draft_id AND OLD.state NOT IN ('confirmation_reserved','outcome_unknown')
        AND NEW.state IN ('awaiting_details','awaiting_customer_selection','awaiting_confirmation'))
)
BEGIN SELECT RAISE(ABORT,'Invalid conversation transition'); END;
"""


@dataclass(frozen=True)
class Checkpoint:
    source: str
    sha256: str


@dataclass(frozen=True)
class DispatchRequest:
    request_id: str
    draft: Draft


@dataclass(frozen=True)
class ReceiptStatus:
    draft_persisted: bool
    confirmation_pending: bool
    reserved: bool
    attempt_started: bool
    acknowledged: bool
    outcome_unknown: bool


def _stream(route):
    return _hash([1, route.account_id, route.sender_id, route.conversation_id])


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _timestamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _file_digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class _Planner(ConversationEngine):
    def _confirm(self, draft, now):
        reserved = replace(draft, state=State.RESERVED, updated_at=now)
        self._drafts[draft.route] = reserved
        return Reply(State.UNKNOWN, "Confirmation reserved. The synthetic outcome is uncertain.", reserved)


class DurableConversation:
    """Trusted fixture supplies source identity, clock and separate live enrollment."""

    def __init__(self, path, source, *, clock=lambda: datetime.now(timezone.utc),
                 ttl=timedelta(minutes=10), dispatch=None, restored=None, live_authority=None):
        self.path = Path(path).resolve(strict=True)
        self.source = source
        self.clock = clock
        self.ttl = ttl
        self.dispatch = dispatch or (lambda request: _acknowledge(request.draft))
        self.restored = restored
        self.live_authority = live_authority
        if restored is not None and (live_authority is None or live_authority.restored is not None
                                     or live_authority.source != source or live_authority.path == self.path):
            raise ValueError("A separate live enrollment authority is required")
        identity = self.path.stat()
        self.identity = (identity.st_dev, identity.st_ino)

    @classmethod
    def initialize_fixture(cls, path, **options):
        path = Path(path).resolve()
        with path.open("xb"):
            pass
        source = str(uuid4())
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO metadata VALUES (?)", (source,))
            for table in ("metadata", "revisions", "receipts", "reservations", "attempts", "outcomes", "transitions"):
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER {table}_no_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT,'Immutable conversation evidence'); END""")
        return cls(path, source, **options)

    @contextmanager
    def _transaction(self, *, read=False):
        stat = self.path.stat()
        if self.path.is_symlink() or (stat.st_dev, stat.st_ino) != self.identity:
            raise PermissionError("Conversation source unavailable")
        if self.restored is not None:
            if not read:
                raise PermissionError("Conversation history unavailable")
            self._verify_restored()
        mode = "ro" if read else "rw"
        uri = self.path.as_uri() + "?mode=" + mode
        if self.restored is not None:
            uri += "&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if not read:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA recursive_triggers=ON")
            db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            if [row[0] for row in db.execute("SELECT source FROM metadata")] != [self.source]:
                raise PermissionError("Conversation source unavailable")
            yield db
            if self.restored is not None:
                self._verify_restored()

    def _verify_restored(self):
        if (self.restored.source != self.source
                or any(Path(str(self.path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
                or _file_digest(self.path) != self.restored.sha256):
            raise PermissionError("Conversation history unavailable")

    def enroll_fixture(self, credential, route, intents):
        with self._transaction() as db:
            db.execute("INSERT INTO enrollment VALUES (?,?,?,1,?)",
                       (_stream(route), _json(asdict(route)), _hash(credential), _json(sorted(intents))))

    def _authorization(self, db, credential, route):
        if self.restored is not None:
            with self.live_authority._transaction(read=True) as live:
                return self.live_authority._authorization(live, credential, route)
        stream = _stream(route)
        entry = db.execute("SELECT * FROM enrollment WHERE stream=?", (stream,)).fetchone()
        if (not entry or not entry["enabled"] or entry["route"] != _json(asdict(route))
                or entry["credential_digest"] != _hash(credential)):
            raise PermissionError("Conversation access denied")
        return stream, set(json.loads(entry["intents"]))

    def _draft(self, db, stream, route, draft_id, state, changed):
        row = db.execute("SELECT draft,expires,revision,evidence FROM revisions WHERE stream=? AND id=?", (stream, draft_id)).fetchone()
        if row is None:
            raise ValueError("Conversation draft unavailable")
        data = json.loads(row["draft"])
        fields = tuple(map(tuple, data["fields"]))
        commitment = _hash([1, draft_id, asdict(route), data["intent"], dict(fields), data["missing"]])
        if (commitment != data["commitment"]
                or row["evidence"] != _hash([stream, draft_id, row["revision"], data, row["expires"]])):
            raise ValueError("Conversation draft integrity failure")
        draft = Draft(1, draft_id, route, data["message_id"], data["intent"], fields, tuple(data["missing"]),
                      State(state), commitment, datetime.fromisoformat(data["created_at"]),
                      datetime.fromisoformat(changed))
        return draft, datetime.fromisoformat(row["expires"])

    def _store_draft(self, db, stream, draft):
        data = {key: value for key, value in asdict(draft).items() if key not in {"route", "state", "updated_at"}}
        data["created_at"] = _timestamp(draft.created_at)
        revision = db.execute("SELECT coalesce(max(revision),0)+1 FROM revisions WHERE stream=?", (stream,)).fetchone()[0]
        expires = _timestamp(draft.created_at + self.ttl)
        db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?)",
                   (draft.id, stream, revision, _json(data), expires, _hash([stream, draft.id, revision, data, expires])))

    def _receipt(self, db, stream, message):
        return db.execute("SELECT * FROM receipts WHERE stream=? AND message=?", (stream, message)).fetchone()

    def _save_receipt(self, db, stream, envelope, digest, reply):
        draft = reply.draft
        payload = [reply.state.value, reply.text, reply.choices,
                   draft.state.value if draft else None, _timestamp(draft.updated_at) if draft else None]
        db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?)",
                   (stream, envelope.message_id, digest, _timestamp(envelope.received_at), _json(payload),
                    draft.id if draft else None))

    def _reservation(self, db, stream, message):
        return db.execute("""SELECT r.*, a.started_at, o.result, o.recorded_at, o.evidence_digest
            FROM reservations r LEFT JOIN attempts a USING(request_id) LEFT JOIN outcomes o USING(request_id)
            WHERE r.stream=? AND r.message=?""", (stream, message)).fetchone()

    def _reply(self, db, stream, route, receipt, allowed):
        state, text, choices, draft_state, changed = json.loads(receipt["reply"])
        draft = None
        if receipt["draft_id"]:
            draft, _ = self._draft(db, stream, route, receipt["draft_id"], draft_state, changed)
            if draft.intent not in allowed:
                raise PermissionError("Conversation access denied")
        if draft is not None:
            directory = self._disclosure_directory(db, route)
            if dict(draft.fields).get("customer_id"):
                self._check_customer(draft, directory)
            if choices:
                name = dict(draft.fields)["name"].casefold()
                current_choices = {customer for customer, label in directory if label.casefold() == name}
                if not set(choices).issubset(current_choices):
                    raise PermissionError("Customer selection unavailable")
        reservation = self._reservation(db, stream, receipt["message"])
        if reservation:
            if draft is None or reservation["commitment"] != draft.commitment:
                raise ValueError("Reservation scope integrity failure")
            return self._outcome_reply(reservation, draft)
        return Reply(State(state), text, draft, tuple(choices))

    @staticmethod
    def _outcome_reply(reservation, draft):
        result = reservation["result"]
        if result and reservation["evidence_digest"] != _hash([
            1, reservation["request_id"], draft.commitment, result, reservation["recorded_at"],
        ]):
            raise ValueError("Outcome evidence integrity failure")
        if result == "acknowledged":
            state, text = State.CONFIRMED, "Draft confirmed. Synthetic dispatch acknowledged."
        elif result == "rejected":
            state, text = State.REJECTED, "Synthetic dispatch was rejected."
        else:
            state, text = State.UNKNOWN, "The synthetic outcome is uncertain. No retry was sent."
        timestamp = reservation["recorded_at"] or reservation["reserved_at"]
        return Reply(state, text, replace(draft, state=state, updated_at=datetime.fromisoformat(timestamp)))

    def _directory(self, db, route):
        return tuple(map(tuple, db.execute("SELECT customer,name FROM directory WHERE organization=? AND branch=?",
                                           (route.organization_id, route.branch_id))))

    def _disclosure_directory(self, db, route):
        if self.restored is not None:
            with self.live_authority._transaction(read=True) as live:
                return self.live_authority._directory(live, route)
        return self._directory(db, route)

    @staticmethod
    def _check_customer(draft, customers):
        fields = dict(draft.fields)
        if draft.intent in {"sale", "repayment"} and not any(
            customer == fields.get("customer_id") and name.casefold() == fields["name"].casefold()
            for customer, name in customers
        ):
            raise PermissionError("Customer selection unavailable")

    def receive(self, credential, envelope, *, _dispatch=None):
        if type(envelope) is not Envelope or type(envelope.route) is not Route:
            raise ValueError("Invalid synthetic envelope")
        _validate_envelope(envelope)
        route = envelope.route
        digest = _hash([asdict(route), envelope.text])
        reservation = None
        with self._transaction(read=self.restored is not None) as db:
            stream, allowed = self._authorization(db, credential, route)
            prior = self._receipt(db, stream, envelope.message_id)
            if prior:
                if prior["content_digest"] != digest:
                    raise MessageConflict("Message identity conflicts")
                return self._reply(db, stream, route, prior, allowed)
            if self.restored is not None:
                return Reply(State.UNKNOWN, "No receipt in the restored history. Reconciliation is required.")
            now = self.clock()
            customers = self._directory(db, route)
            planner = _Planner({}, {route: customers}, draft_ttl=self.ttl)
            current = db.execute("SELECT * FROM current WHERE stream=?", (stream,)).fetchone()
            previous = None
            if current:
                previous, expires = self._draft(db, stream, route, current["draft_id"], current["state"], current["changed"])
                if previous.intent not in allowed:
                    raise PermissionError("Conversation access denied")
                planner._drafts[route] = replace(previous, state=State.UNKNOWN) if previous.state is State.RESERVED else previous
                planner._ttl = expires - previous.updated_at
                if current["token_required"]:
                    planner._requires_token.add(route)
            reply = planner._handle(envelope, now)
            draft = planner._drafts.get(route)
            if draft and draft.intent not in allowed:
                raise PermissionError("Conversation access denied")
            if draft and (previous is None or draft.id != previous.id):
                self._store_draft(db, stream, draft)
            if draft and draft != previous and not (previous and previous.state is State.RESERVED):
                db.execute("""INSERT INTO current VALUES (?,?,?,?,?) ON CONFLICT(stream) DO UPDATE SET
                    draft_id=excluded.draft_id,state=excluded.state,changed=excluded.changed,
                    token_required=excluded.token_required""",
                           (stream, draft.id, draft.state.value, _timestamp(draft.updated_at),
                            int(route in planner._requires_token)))
            self._save_receipt(db, stream, envelope, digest, reply)
            if draft and draft.state is State.RESERVED:
                self._check_customer(draft, customers)
                reservation = DispatchRequest(str(uuid5(NAMESPACE_URL, "kudiledger:confirmed:v1:" + draft.commitment)),
                                              replace(draft, state=State.CONFIRMED))
                db.execute("INSERT INTO reservations VALUES (?,?,?,?,?,?)",
                           (draft.id, reservation.request_id, stream, envelope.message_id,
                            _timestamp(now), draft.commitment))
        if reservation:
            if _dispatch is None:
                return self._dispatch_reserved(credential, route, envelope.message_id, reservation)
            return self._dispatch_reserved(credential, route, envelope.message_id, reservation, dispatch=_dispatch)
        return reply

    def _dispatch_reserved(self, credential, route, message, request, *, dispatch=None):
        result = "unknown"
        with self._transaction() as db:
            stream, allowed = self._authorization(db, credential, route)
            if request.draft.intent not in allowed:
                raise PermissionError("Conversation access denied")
            self._check_customer(request.draft, self._directory(db, route))
            reservation = self._reservation(db, stream, message)
            if (reservation is None or reservation["request_id"] != request.request_id
                    or reservation["commitment"] != request.draft.commitment):
                raise ValueError("Reservation scope integrity failure")
            db.execute("INSERT INTO attempts VALUES (?,?)", (request.request_id, _timestamp(self.clock())))
        try:
            outcome = (dispatch or self.dispatch)(request)
        except Exception:
            outcome = DispatchOutcome.UNKNOWN
        if outcome is DispatchOutcome.ACKNOWLEDGED:
            result = "acknowledged"
        elif outcome is DispatchOutcome.REJECTED:
            result = "rejected"
        self._record_outcome(stream, request, result)
        with self._transaction(read=True) as db:
            stream, allowed = self._authorization(db, credential, route)
            return self._reply(db, stream, route, self._receipt(db, stream, message), allowed)

    def _record_outcome(self, stream, request, result):
        now = _timestamp(self.clock())
        with self._transaction() as db:
            db.execute("INSERT INTO outcomes VALUES (?,?,?,?)",
                       (request.request_id, result, now,
                        _hash([1, request.request_id, request.draft.commitment, result, now])))
            state = {"acknowledged": State.CONFIRMED, "unknown": State.UNKNOWN, "rejected": State.REJECTED}[result]
            changed = db.execute("UPDATE current SET state=?,changed=? WHERE stream=? AND draft_id=? AND state=?",
                                 (state.value, now, stream, request.draft.id, State.RESERVED.value))
            if changed.rowcount != 1:
                raise ValueError("Reservation state unavailable")

    def recover(self, credential, route, message):
        with self._transaction(read=True) as db:
            stream, allowed = self._authorization(db, credential, route)
            receipt = self._receipt(db, stream, message)
            if receipt is None:
                return None
            reply = self._reply(db, stream, route, receipt, allowed)
            reservation = self._reservation(db, stream, message)
            active = db.execute("SELECT draft_id,state FROM current WHERE stream=?", (stream,)).fetchone()
            pending = (reply.draft is not None and active is not None
                       and active["draft_id"] == reply.draft.id and active["state"] == State.CONFIRMATION.value
                       and self.clock() < self._draft(db, stream, route, reply.draft.id, reply.draft.state,
                                                      _timestamp(reply.draft.updated_at))[1])
            return ReceiptStatus(reply.draft is not None, pending, reservation is not None,
                                 bool(reservation and reservation["started_at"]),
                                 bool(reservation and reservation["result"] == "acknowledged"),
                                 bool(reservation and reservation["result"] in {None, "unknown"}))

    def backup_fixture(self, destination):
        destination = Path(destination).resolve()
        with destination.open("xb"):
            pass
        with self._transaction(read=True) as source, closing(sqlite3.connect(destination)) as copy:
            source.backup(copy)
        return Checkpoint(self.source, _file_digest(destination))
