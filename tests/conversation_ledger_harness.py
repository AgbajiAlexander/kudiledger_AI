import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.api.branch_writes import Customer, EVIDENCE_MODELS, OPERATIONS, _save_authorized
from app.conversation.durable import _file_digest, _timestamp
from app.conversation.engine import DispatchOutcome, State, _hash
from app.conversation.parser import expense_description
from app.db.ledger import from_kobo
from app.services.financial_authorization import FinancialCapability as Cap
from app.services.financial_authorization import require_financial_permission
from app.services.recovery import RecoveryConflict
from tests.customer_idempotency_harness import CustomerRequests, _commitment
from tests.replay_retention_harness import ReplayRetention


SCHEMA = """
CREATE TABLE ledger_bindings (
    request TEXT PRIMARY KEY NOT NULL REFERENCES attempts(request_id), commitment TEXT NOT NULL,
    operation TEXT NOT NULL, organization TEXT NOT NULL, branch TEXT NOT NULL, actor TEXT NOT NULL,
    key TEXT UNIQUE, bound_at TEXT NOT NULL, replay_source TEXT NOT NULL, customer_source TEXT NOT NULL,
    digest TEXT NOT NULL
) STRICT;
CREATE TABLE ledger_post_starts (
    request TEXT PRIMARY KEY NOT NULL REFERENCES ledger_bindings(request), started_at TEXT NOT NULL
) STRICT;
CREATE TABLE ledger_results (
    request TEXT PRIMARY KEY NOT NULL REFERENCES ledger_bindings(request), state TEXT NOT NULL,
    original TEXT, verified_at TEXT NOT NULL, digest TEXT NOT NULL
) STRICT;
"""
LEDGER_LINK = """
CREATE TABLE IF NOT EXISTS synthetic_conversation_links (
    key TEXT PRIMARY KEY NOT NULL, conversation_source TEXT NOT NULL,
    request TEXT NOT NULL, binding_digest TEXT NOT NULL,
    UNIQUE(conversation_source, request)
) STRICT
"""
UNKNOWN = "FINANCIAL_OUTCOME_UNKNOWN"
COMMITTED = "FINANCIAL_COMMITTED_VERIFIED"
REJECTED = "FINANCIAL_REJECTED_VERIFIED"
DETAILS = "NEEDS_DETAILS"


@dataclass(frozen=True)
class Result:
    state: str
    original_id: str | None = None

    @property
    def text(self):
        return {
            UNKNOWN: "I can't confirm whether this was recorded. Check the transaction status before trying again.",
            COMMITTED: "The ledger confirms this record.",
            REJECTED: "The ledger rejected this request.",
            DETAILS: "An expense description is required before this can be recorded.",
        }[self.state]


@dataclass(frozen=True)
class PairedCheckpoint:
    conversation: object
    replay: object
    customer: object


class ConversationLedgerFixture:
    """Explicitly composed test harness. Neither it nor its contracts are mounted or shipped."""

    def __init__(self, conversation, ledger, replay, customers, *, checkpoint=None, live=None):
        if type(replay) is not ReplayRetention or type(customers) is not CustomerRequests:
            raise ValueError("Both synthetic issuance authorities are required")
        if conversation.path in (replay.path, customers.path) or replay.path != customers.path:
            raise ValueError("Separate conversation and ledger stores are required")
        self.conversation, self.ledger, self.replay, self.customers = conversation, ledger, replay, customers
        self.checkpoint, self.live = checkpoint, live
        if conversation.restored is not None or any(
            item.restored_from is not None for item in (replay, customers)
        ):
            if (live is None or live.checkpoint is not None or checkpoint is None
                    or conversation.live_authority is not live.conversation
                    or conversation.restored != checkpoint.conversation
                    or replay.checkpoint != checkpoint.replay or customers.checkpoint != checkpoint.customer
                    or replay.source_id != live.replay.source_id or customers.source_id != live.customers.source_id
                    or replay.path == live.replay.path):
                raise PermissionError("Paired restore continuity unavailable")
        elif checkpoint is not None or live is not None:
            raise ValueError("Restore witnesses require restored stores")
        with self._ledger() as db:
            replay._source(db)
            customers._source(db)

    def initialize(self):
        if self.checkpoint is not None:
            raise PermissionError("Restored histories are read-only")
        with self.conversation._transaction() as db:
            for statement in SCHEMA.strip().split(";"):
                if statement.strip():
                    db.execute(statement)
            for table in ("ledger_bindings", "ledger_post_starts", "ledger_results"):
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER {table}_no_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT,'Immutable ledger association'); END""")

        with self._ledger(write=True) as db:
            db.execute(LEDGER_LINK)
            for verb in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS synthetic_conversation_links_no_{verb}
                    BEFORE {verb} ON synthetic_conversation_links
                    BEGIN SELECT RAISE(ABORT,'Immutable conversation effect'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS synthetic_conversation_links_no_replace
                BEFORE INSERT ON synthetic_conversation_links
                WHEN EXISTS (SELECT 1 FROM synthetic_conversation_links WHERE key=NEW.key OR
                    (conversation_source=NEW.conversation_source AND request=NEW.request))
                BEGIN SELECT RAISE(ABORT,'Immutable conversation effect'); END""")

    @contextmanager
    def _ledger(self, *, write=False):
        if self.checkpoint is not None:
            if write or _file_digest(self.replay.path) != self.checkpoint.replay.backup_sha256:
                raise PermissionError("Restored ledger history unavailable")
            with closing(sqlite3.connect(self.replay.path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                yield db
                if _file_digest(self.replay.path) != self.checkpoint.replay.backup_sha256:
                    raise PermissionError("Restored ledger history unavailable")
            return
        with self.ledger.connect() as db:
            if not write:
                db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _scope(self, db, token, route, kind, *, posting=False):
        capability = Cap.CUSTOMER_CREATE if kind == "customer" else OPERATIONS[kind]
        scope = require_financial_permission(db, token, route.organization_id, route.branch_id, capability)
        if scope.user_id != route.actor_id:
            raise PermissionError("Conversation actor does not match financial session")
        if kind in {"customer", "sale", "repayment"}:
            require_financial_permission(db, token, scope.organization_id, scope.branch_id, Cap.CUSTOMER_READ)
        if kind != "customer":
            recovery = Cap.RECOVERY_CHANGE_OWN if posting else Cap.RECOVERY_READ_OWN
            require_financial_permission(db, token, scope.organization_id, scope.branch_id, recovery)
        return scope

    @staticmethod
    def _customer(db, route, draft, choices=()):
        fields = dict(draft.fields)
        selected = fields.get("customer_id")
        for customer in (*choices, *((selected,) if selected else ())):
            row = db.execute("SELECT name FROM customers WHERE business_id=? AND id=?",
                             (route.branch_id, customer)).fetchone()
            if not row or row[0].casefold() != fields["name"].casefold():
                raise PermissionError("Customer selection unavailable")

    def _confirmed(self, db, credential, route, message, *, posting=False):
        stream, allowed = self.conversation._authorization(db, credential, route)
        reservation, draft, expires = self._reservation_draft(db, stream, route, message)
        if reservation is None:
            return None, None
        if draft.intent not in allowed:
            raise PermissionError("Confirmed reservation unavailable")
        if posting:
            current = db.execute("SELECT draft_id,state FROM current WHERE stream=?", (stream,)).fetchone()
            if (not reservation["started_at"] or reservation["result"] is not None
                    or tuple(current or ()) != (draft.id, State.RESERVED.value)
                    or self.conversation.clock() >= expires):
                raise PermissionError("Dispatch window unavailable")
        self.conversation._check_customer(draft, self.conversation._disclosure_directory(db, route))
        return reservation, draft

    def _reservation_draft(self, db, stream, route, message):
        reservation = self.conversation._reservation(db, stream, message)
        if reservation is None:
            return None, None, None
        receipt = self.conversation._receipt(db, stream, message)
        draft, expires = self.conversation._draft(db, stream, route, reservation["draft_id"],
                                                  State.CONFIRMED.value, reservation["reserved_at"])
        expected = str(uuid5(NAMESPACE_URL, "kudiledger:confirmed:v1:" + draft.commitment))
        if (draft.missing or receipt is None or receipt["draft_id"] != draft.id
                or reservation["request_id"] != expected or reservation["commitment"] != draft.commitment):
            raise PermissionError("Confirmed reservation unavailable")
        return reservation, draft, expires

    @staticmethod
    def _payload(draft):
        data = dict(draft.fields)
        kind = draft.intent
        if kind == "customer":
            return Customer(name=data["name"].strip())
        if kind == "expense":
            if not data.get("description"):
                return None  # Retained incomplete reservations from older synthetic fixtures.
            if expense_description(data["description"]) != data["description"]:
                raise ValueError("Expense description conflicts")
            if data["category"].casefold() not in {"fuel", "transport", "rent", "supplies"}:
                raise ValueError("Expense category conflicts")
        money = ("total", "paid") if kind == "sale" else ("amount",)
        values = {}
        for field in money:
            kobo = data[field + "_kobo"]
            if type(kobo) is not int or kobo < 0:
                raise ValueError("Invalid integer kobo")
            values[field] = format(from_kobo(kobo), ".2f")
        for field in (("category", "description") if kind == "expense" else ("customer_id",)):
            values[field] = data[field]
        return EVIDENCE_MODELS[kind](**values, reference=data["reference"], confirmed=True).model_dump()

    def _bind(self, credential, route, message, token, request):
        with self.conversation._transaction() as db:
            reservation, draft = self._confirmed(db, credential, route, message, posting=True)
            if reservation is None or request.request_id != reservation["request_id"] or request.draft != draft:
                raise PermissionError("Dispatch does not match confirmation")
            if self._binding(db, reservation, draft) is not None:
                raise PermissionError("Dispatch is already bound")
            payload = self._payload(draft)
            kind = draft.intent
            with self._ledger() as financial:
                self._scope(financial, token, route, kind, posting=True)
                self._customer(financial, route, draft)
                self.replay._source(financial)
                self.customers._source(financial)
            key = None if payload is None else str(uuid4() if kind == "customer" else self.replay.mint())
            binding = (request.request_id, draft.commitment, kind, route.organization_id,
                       route.branch_id, route.actor_id, key, _timestamp(self.conversation.clock()),
                       self.replay.source_id, self.customers.source_id)
            db.execute("INSERT INTO ledger_bindings VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*binding, _hash(binding)))
        return key

    def _binding(self, db, reservation, draft):
        row = db.execute("SELECT * FROM ledger_bindings WHERE request=?", (reservation["request_id"],)).fetchone()
        if row is not None:
            route = draft.route
            if (_hash(tuple(row)[:-1]) != row["digest"] or tuple(row)[1:6] != (
                draft.commitment, draft.intent, route.organization_id, route.branch_id, route.actor_id,
            ) or (row["replay_source"], row["customer_source"]) != (
                self.replay.source_id, self.customers.source_id,
            )):
                raise PermissionError("Ledger association conflicts")
        return row

    def _claim(self, credential, route, message, key):
        with self.conversation._transaction() as db:
            reservation, draft = self._confirmed(db, credential, route, message, posting=True)
            binding = self._binding(db, reservation, draft)
            if binding is None or binding["key"] != key:
                raise PermissionError("No approved dispatch binding")
            db.execute("INSERT INTO ledger_post_starts VALUES (?,?)",
                       (binding["request"], _timestamp(self.conversation.clock())))

    def _post(self, credential, route, message, token, key):
        self._claim(credential, route, message, key)
        # Serialize live conversation changes against the financial write. No cross-store commit is assumed.
        with self.conversation._transaction() as db:
            reservation, draft = self._confirmed(db, credential, route, message, posting=True)
            binding = self._binding(db, reservation, draft)
            if binding is None or binding["key"] != key:
                raise PermissionError("No approved dispatch binding")
            kind, payload = draft.intent, self._payload(draft)
            if payload is None:
                return Result(DETAILS)
            if kind == "customer":
                self.customers.issue(self.ledger, key)
            try:
                with self._ledger(write=True) as financial:
                    scope = self._scope(financial, token, route, kind, posting=True)
                    self._customer(financial, route, draft)
                    self._link_attempt(financial, scope, kind, payload, binding)
                    if kind == "customer":
                        self.customers.create(self.ledger, financial, scope, [key], payload)
                    else:
                        _save_authorized(self.ledger, financial, scope, key, kind, payload,
                                         replay=self.replay, customer_requests=self.customers)
            except ValueError:
                # A deterministic business validation failure rolled back this writer.
                return Result(REJECTED)
            with self._ledger() as financial:
                return self._verify(financial, self._scope(financial, token, route, kind), draft, binding)

    def _link_attempt(self, db, scope, kind, payload, binding):
        key = binding["key"]
        if kind != "customer" and self.replay.lookup(self.ledger, db, scope, key, kind=kind, payload=payload):
            raise RecoveryConflict()
        db.execute("INSERT INTO synthetic_conversation_links VALUES (?,?,?,?)",
                   (key, self.conversation.source, binding["request"], binding["digest"]))

    def _verify(self, db, scope, draft, binding):
        link = db.execute("""SELECT conversation_source,request,binding_digest
            FROM synthetic_conversation_links WHERE key=?""", (binding["key"],)).fetchone()
        if tuple(link or ()) != (self.conversation.source, binding["request"], binding["digest"]):
            return Result(UNKNOWN)
        kind = draft.intent
        self._customer(db, draft.route, draft)
        payload = self._payload(draft)
        if kind == "customer":
            self.customers._source(db)
            key = binding["key"]
            issued = db.execute("SELECT consumed FROM synthetic_customer_keys WHERE id=?", (key,)).fetchone()
            record = self.customers._lookup(db, scope, key, _commitment(payload.name.strip()))
            original = record.customer_id if issued and issued[0] == 1 and record else None
        else:
            record = self.replay.lookup(self.ledger, db, scope, binding["key"], kind=kind, payload=payload)
            original = record["id"] if record else None
        return Result(COMMITTED, original) if original else Result(UNKNOWN)

    def _persist(self, request, result):
        with self.conversation._transaction() as db:
            binding = db.execute("SELECT digest FROM ledger_bindings WHERE request=?", (request,)).fetchone()
            evidence = (request, result.state, result.original_id, _timestamp(self.conversation.clock()))
            db.execute("INSERT INTO ledger_results VALUES (?,?,?,?,?)", (*evidence, _hash([binding[0], evidence])))

    def _dispatch(self, credential, route, message, token, request):
        key = self._bind(credential, route, message, token, request)
        result = self._post(credential, route, message, token, key)
        self._persist(request.request_id, result)
        return {COMMITTED: DispatchOutcome.ACKNOWLEDGED, UNKNOWN: DispatchOutcome.UNKNOWN,
                REJECTED: DispatchOutcome.REJECTED, DETAILS: DispatchOutcome.REJECTED}[result.state]

    def receive(self, credential, envelope, token):
        def dispatch(request):
            return self._dispatch(credential, envelope.route, envelope.message_id, token, request)

        authority = self.live or self
        with authority._ledger() as db:
            scope = require_financial_permission(db, token, envelope.route.organization_id, envelope.route.branch_id,
                                                 Cap.CUSTOMER_READ)
            if scope.user_id != envelope.route.actor_id:
                raise PermissionError("Conversation actor does not match financial session")
        reply = self.conversation.receive(credential, envelope, _dispatch=dispatch)
        result = self.recover(credential, envelope.route, envelope.message_id, token)
        if result is not None:
            return result
        if reply.draft is not None:
            with authority._ledger() as db:
                authority._scope(db, token, envelope.route, reply.draft.intent)
                self._customer(db, envelope.route, reply.draft, reply.choices)
        return reply

    def recover(self, credential, route, message, token):
        with self.conversation._transaction(read=True) as db:
            reservation, draft = self._confirmed(db, credential, route, message)
            if reservation is None:
                return None
            binding = self._binding(db, reservation, draft)
            with self._ledger() as financial:
                if self.live is not None:
                    with self.live._ledger() as live:
                        scope = self.live._scope(live, token, route, draft.intent)
                        self._customer(live, route, draft)
                else:
                    scope = self._scope(financial, token, route, draft.intent)
                self._customer(financial, route, draft)
                if binding is None:
                    return Result(UNKNOWN)
                stored = db.execute("SELECT * FROM ledger_results WHERE request=?", (binding["request"],)).fetchone()
                if stored is not None and stored["digest"] != _hash([binding["digest"], tuple(stored)[:-1]]):
                    raise PermissionError("Outcome evidence conflicts")
                if binding["key"] is None:
                    return Result(DETAILS) if self._payload(draft) is None else Result(UNKNOWN)
                if db.execute("SELECT 1 FROM ledger_post_starts WHERE request=?", (binding["request"],)).fetchone() is None:
                    return Result(UNKNOWN)
                try:
                    verified = self._verify(financial, scope, draft, binding)
                except RecoveryConflict:
                    return Result(UNKNOWN)
                if verified.state == COMMITTED:
                    if stored is None or (stored["state"], stored["original"]) == (COMMITTED, verified.original_id):
                        return verified
                    return Result(UNKNOWN)
                return Result(REJECTED) if stored is not None and stored["state"] == REJECTED else verified
