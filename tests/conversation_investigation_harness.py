"""Case-scoped investigation for disposable two-store conversation fixtures."""

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import uuid4

from app.conversation.durable import _stream, _timestamp
from app.conversation.engine import Route, _hash
from app.services.authorization import active_user, require_branch_permission
from app.services.financial_authorization import FinancialScope
from app.services.recovery import RecoveryConflict
from tests.conversation_ledger_harness import COMMITTED, REJECTED
from tests.customer_idempotency_harness import _commitment


VERIFIED_COMMITTED = "VERIFIED_COMMITTED"
VERIFIED_REJECTED = "VERIFIED_REJECTED"
UNRESOLVED = "UNRESOLVED"
CONFLICT = "EVIDENCE_CONFLICT"
CONTINUITY_UNKNOWN = "RESTORE_CONTINUITY_UNKNOWN"

CASE_SCHEMA = """CREATE TABLE investigation_cases (
    id TEXT PRIMARY KEY NOT NULL, reviewer TEXT NOT NULL, route TEXT NOT NULL,
    conversation_source TEXT NOT NULL, financial_source TEXT NOT NULL, customer_source TEXT NOT NULL,
    request TEXT NOT NULL REFERENCES reservations(request_id), message TEXT NOT NULL, attempt TEXT,
    expires TEXT NOT NULL, reveal INTEGER NOT NULL CHECK(reveal IN (0,1)),
    digest TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1))
) STRICT"""
AUDIT_SCHEMA = """CREATE TABLE investigation_audit (
    case_id TEXT NOT NULL REFERENCES investigation_cases(id), evidence TEXT NOT NULL,
    reviewer TEXT NOT NULL, grant_digest TEXT NOT NULL, classification TEXT NOT NULL,
    confirmed_at TEXT NOT NULL, confirmation TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(case_id,evidence)
) STRICT"""


@dataclass(frozen=True)
class Finding:
    classification: str
    evidence: str
    original_id: str | None = None


class InvestigationFixture:
    def __init__(self, live):
        if live.checkpoint is not None:
            raise ValueError("A live synthetic reviewer authority is required")
        self.live = live

    def initialize(self):
        with self.live.conversation._transaction() as db:
            db.execute(CASE_SCHEMA)
            db.execute(AUDIT_SCHEMA)
            for verb in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER investigation_audit_no_{verb} BEFORE {verb} ON investigation_audit
                    BEGIN SELECT RAISE(ABORT,'Retained investigation audit'); END""")
            db.execute("""CREATE TRIGGER investigation_case_update BEFORE UPDATE ON investigation_cases
                WHEN NOT (OLD.revoked=0 AND NEW.revoked=1 AND OLD.id=NEW.id AND OLD.digest=NEW.digest
                    AND OLD.reviewer=NEW.reviewer AND OLD.route=NEW.route AND OLD.request=NEW.request
                    AND OLD.conversation_source=NEW.conversation_source AND OLD.financial_source=NEW.financial_source
                    AND OLD.customer_source=NEW.customer_source AND OLD.message=NEW.message
                    AND OLD.attempt IS NEW.attempt AND OLD.expires=NEW.expires AND OLD.reveal=NEW.reveal)
                BEGIN SELECT RAISE(ABORT,'Only case revocation is supported'); END""")
            db.execute("""CREATE TRIGGER investigation_case_no_delete BEFORE DELETE ON investigation_cases
                BEGIN SELECT RAISE(ABORT,'Retained investigation scope'); END""")
            db.execute("""CREATE TRIGGER investigation_case_no_replace BEFORE INSERT ON investigation_cases
                WHEN EXISTS (SELECT 1 FROM investigation_cases WHERE id=NEW.id)
                BEGIN SELECT RAISE(ABORT,'Retained investigation scope'); END""")
            db.execute("""CREATE TRIGGER investigation_audit_no_replace BEFORE INSERT ON investigation_audit
                WHEN EXISTS (SELECT 1 FROM investigation_audit WHERE case_id=NEW.case_id AND evidence=NEW.evidence)
                BEGIN SELECT RAISE(ABORT,'Retained investigation audit'); END""")

    def enroll_case(self, route, message, reviewer, expires, *, reveal=False):
        """Trusted fixture provisioning, never callable with a trader session."""
        live = self.live
        if reviewer == route.actor_id or expires <= live.conversation.clock():
            raise PermissionError("An independent, active reviewer grant is required")
        with live.conversation._transaction() as db:
            reservation, draft, _ = live._reservation_draft(db, _stream(route), route, message)
            if reservation is None:
                raise PermissionError("Reservation unavailable")
            binding = live._binding(db, reservation, draft)
            case_id = str(uuid4())
            grant = (case_id, reviewer, json.dumps(asdict(route), sort_keys=True), live.conversation.source,
                     live.replay.source_id, live.customers.source_id, reservation["request_id"], message,
                     binding["key"] if binding else None, _timestamp(expires), int(reveal))
            db.execute("INSERT INTO investigation_cases VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)", (*grant, _hash(grant)))
            return case_id

    def revoke_case(self, case_id):
        with self.live.conversation._transaction() as db:
            db.execute("UPDATE investigation_cases SET revoked=1 WHERE id=? AND revoked=0", (case_id,))

    def _authorize(self, db, financial, case_id, token):
        reviewer = active_user(financial, token)
        case = db.execute("SELECT * FROM investigation_cases WHERE id=?", (case_id,)).fetchone()
        if (case is None or case["reviewer"] != reviewer or case["revoked"]
                or _hash(tuple(case)[:-2]) != case["digest"]
                or self.live.conversation.clock() >= datetime.fromisoformat(case["expires"])):
            raise PermissionError("Investigation access denied")
        route = Route(**json.loads(case["route"]))
        if reviewer == route.actor_id:
            raise PermissionError("Investigation access denied")
        require_branch_permission(financial, reviewer, route.organization_id, route.branch_id, "read")
        return case, route

    def inspect(self, case_id, token, *, history=None, latest=None):
        with self.live.conversation._transaction(read=True) as db, self.live._ledger() as financial:
            case, route = self._authorize(db, financial, case_id, token)
            if history is None:
                if latest is not None:
                    return self._finding(case, CONTINUITY_UNKNOWN)
                return self._inspect(self.live, db, financial, financial, case, route)
            if history.live is not self.live or latest is None or history.checkpoint != latest:
                return self._finding(case, CONTINUITY_UNKNOWN)
            try:
                with history.conversation._transaction(read=True) as snapshot, history._ledger() as ledger:
                    return self._inspect(history, snapshot, ledger, financial, case, route)
            except (OSError, PermissionError, ValueError, sqlite3.Error):
                return self._finding(case, CONTINUITY_UNKNOWN)

    @staticmethod
    def _finding(case, classification, *evidence, original_id=None):
        digest = _hash([1, case["digest"], classification, evidence, original_id])
        return Finding(classification, digest, original_id if case["reveal"] else None)

    def _inspect(self, source, db, financial, authority, case, route):
        try:
            for record in db.execute("SELECT * FROM investigation_audit WHERE case_id=?", (case["id"],)):
                if (record["digest"] != _hash(tuple(record)[:-1]) or record["reviewer"] != case["reviewer"]
                        or record["grant_digest"] != case["digest"] or record["version"] != 1
                        or record["confirmation"] != "confirm " + record["evidence"]):
                    return self._finding(case, CONFLICT)
            return self._evidence(source, db, financial, authority, case, route)
        except (RecoveryConflict, PermissionError, ValueError, sqlite3.Error, KeyError, TypeError):
            return self._finding(case, CONFLICT)

    def _evidence(self, source, db, financial, authority, case, route):
        if (source.conversation.source, source.replay.source_id, source.customers.source_id) != (
            case["conversation_source"], case["financial_source"], case["customer_source"],
        ):
            return self._finding(case, CONFLICT)
        source.replay._source(financial)
        source.customers._source(financial)
        reservation, draft, _ = source._reservation_draft(db, _stream(route), route, case["message"])
        if reservation is None or reservation["request_id"] != case["request"]:
            return self._finding(case, CONFLICT)
        receipt = source.conversation._receipt(db, _stream(route), case["message"])
        evidence = [_hash(tuple(receipt)), _hash(tuple(reservation)), draft.commitment]
        if reservation["result"]:
            source.conversation._outcome_reply(reservation, draft)
        binding = source._binding(db, reservation, draft)
        if (binding["key"] if binding else None) != case["attempt"]:
            return self._finding(case, CONFLICT, *evidence)
        if binding is None:
            state = CONFLICT if reservation["result"] in {"acknowledged", "rejected"} else UNRESOLVED
            return self._finding(case, state, *evidence)
        evidence.append(binding["digest"])
        started = db.execute("SELECT started_at FROM ledger_post_starts WHERE request=?", (case["request"],)).fetchone()
        stored = db.execute("SELECT * FROM ledger_results WHERE request=?", (case["request"],)).fetchone()
        evidence.append(started[0] if started else None)
        if stored is not None:
            if stored["digest"] != _hash([binding["digest"], tuple(stored)[:-1]]):
                return self._finding(case, CONFLICT, *evidence)
            evidence.append(stored["digest"])
        key = binding["key"]
        if key is None:
            return self._finding(case, UNRESOLVED, *evidence)
        source.conversation._check_customer(draft, source.conversation._disclosure_directory(db, route))
        source._customer(authority, route, draft)
        source._customer(financial, route, draft)
        scope = FinancialScope(route.actor_id, route.organization_id, route.branch_id, "EVIDENCE_ONLY")
        link = financial.execute("SELECT * FROM synthetic_conversation_links WHERE key=?", (key,)).fetchone()
        payload = source._payload(draft)
        if draft.intent == "customer":
            record = source.customers._lookup(financial, scope, key, _commitment(payload.name.strip()))
            key_state = financial.execute("SELECT consumed FROM synthetic_customer_keys WHERE id=?", (key,)).fetchone()
            if key_state and key_state[0] and record is None:
                return self._finding(case, CONFLICT, *evidence)
        else:
            record = source.replay.lookup(source.ledger, financial, scope, key, kind=draft.intent, payload=payload)
        evidence.append(_hash(tuple(link)) if link else None)
        if link or record:
            verified = source._verify(financial, scope, draft, binding)
            if (not started or not reservation["started_at"] or verified.state != COMMITTED
                    or (stored is not None and (stored["state"], stored["original"]) != (
                        COMMITTED, verified.original_id,
                    )) or reservation["result"] == "rejected"):
                return self._finding(case, CONFLICT, *evidence)
            if draft.intent == "customer" and not authority.execute(
                "SELECT 1 FROM customers WHERE id=? AND business_id=? AND name=?",
                (verified.original_id, route.branch_id, payload.name.strip()),
            ).fetchone():
                return self._finding(case, CONFLICT, *evidence)
            return self._finding(case, VERIFIED_COMMITTED, *evidence, original_id=verified.original_id)
        if reservation["result"] == "acknowledged" or (stored and stored["state"] == COMMITTED):
            return self._finding(case, CONFLICT, *evidence)
        if started and reservation["started_at"] and stored and stored["state"] == REJECTED and stored["original"] is None:
            return self._finding(case, VERIFIED_REJECTED, *evidence)
        return self._finding(case, UNRESOLVED, *evidence)

    def decide(self, case_id, token, classification, confirmation):
        """Commit one explicitly confirmed decision per evidence version in the live audit only."""
        with self.live.conversation._transaction() as db, self.live._ledger() as financial:
            case, route = self._authorize(db, financial, case_id, token)
            finding = self._inspect(self.live, db, financial, financial, case, route)
            if finding.classification != classification or confirmation != "confirm " + finding.evidence:
                raise ValueError("Confirm the current evidence and classification")
            prior = db.execute("SELECT * FROM investigation_audit WHERE case_id=? AND evidence=?",
                               (case_id, finding.evidence)).fetchone()
            if prior is not None:
                if _hash(tuple(prior)[:-1]) != prior["digest"] or (prior["reviewer"], prior["grant_digest"],
                    prior["classification"], prior["confirmation"], prior["version"]) != (
                    case["reviewer"], case["digest"], classification, confirmation, 1,
                ):
                    raise ValueError("Investigation audit conflicts")
                return finding
            record = (case_id, finding.evidence, case["reviewer"], case["digest"], classification,
                      _timestamp(self.live.conversation.clock()), confirmation, 1)
            self._insert(db, record)
        return finding

    @staticmethod
    def _insert(db, record):
        db.execute("INSERT INTO investigation_audit VALUES (?,?,?,?,?,?,?,?,?)", (*record, _hash(record)))
