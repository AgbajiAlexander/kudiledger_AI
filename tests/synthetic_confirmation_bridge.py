"""Disposable fixture only. No application route imports this module."""

import hashlib
import hmac
import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from app.api.branch_writes import EVIDENCE_MODELS, OPERATIONS, _attempt, _save_authorized, _verify_commit
from app.conversation.parser import expense_description
from app.conversation.transaction_drafts import draft
from app.db.ledger import from_kobo, to_kobo
from app.services.financial_authorization import FinancialCapability as Cap, require_financial_permission
from app.services.recovery import RecoveryConflict, RecoveryNotFound
from tests.replay_retention_harness import ReplayRejected, ReplayRetention


@dataclass(frozen=True)
class Preview:
    draft_id: str
    revision: int
    digest: str
    organization: str
    branch: str
    kind: str
    fields: dict
    expires: int


@dataclass(frozen=True)
class Outcome:
    state: str
    transaction_id: str | None = None


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


class SyntheticConfirmation:
    def __init__(self, ledger, fixture, transport, link_epoch, clock, *, enabled=False):
        if type(fixture) is not ReplayRetention or fixture.restored_from is not None:
            raise PermissionError("Disposable replay fixture required")
        self.ledger, self.fixture, self.transport = ledger, fixture, transport
        self.link_epoch, self.clock, self.enabled = link_epoch, clock, enabled is True

    def initialize(self):
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.fixture._source(db)
            db.execute("""CREATE TABLE IF NOT EXISTS synthetic_confirmation_drafts_v1 (
                id TEXT PRIMARY KEY, source TEXT NOT NULL UNIQUE, actor TEXT NOT NULL,
                organization TEXT NOT NULL, branch TEXT NOT NULL, epoch INTEGER NOT NULL,
                kind TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('ready','cancelled','committed'))
            ) STRICT""")
            db.execute("""CREATE TABLE IF NOT EXISTS synthetic_confirmation_revisions_v1 (
                id TEXT NOT NULL REFERENCES synthetic_confirmation_drafts_v1(id),
                revision INTEGER NOT NULL, fields TEXT NOT NULL, expires INTEGER NOT NULL,
                PRIMARY KEY(id,revision)
            ) STRICT""")
            db.execute("""CREATE TABLE IF NOT EXISTS synthetic_confirmation_results_v1 (
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, digest TEXT NOT NULL,
                transaction_id TEXT NOT NULL, confirmed_at INTEGER NOT NULL,
                FOREIGN KEY(id,revision) REFERENCES synthetic_confirmation_revisions_v1(id,revision)
            ) STRICT""")
            db.execute("""CREATE TABLE IF NOT EXISTS synthetic_confirmation_approvals_v1 (
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, digest TEXT NOT NULL,
                FOREIGN KEY(id,revision) REFERENCES synthetic_confirmation_revisions_v1(id,revision)
            ) STRICT""")
            for table in ("synthetic_confirmation_revisions_v1", "synthetic_confirmation_results_v1",
                          "synthetic_confirmation_approvals_v1"):
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{verb}
                        BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'Immutable approval evidence'); END""")

    def _scope(self, db, token, actor, organization, branch, capability):
        self.fixture._source(db)
        scope = require_financial_permission(db, token, organization, branch, capability)
        if (scope.role, scope.user_id) != ("OWNER", actor):
            raise PermissionError("Owner authorization required")
        return scope

    def _load(self, db, draft_id, token, now, *, posting=False):
        row = db.execute("SELECT * FROM synthetic_confirmation_drafts_v1 WHERE id=?", (draft_id,)).fetchone()
        if row is None:
            raise PermissionError("Draft unavailable")
        scope = self._scope(db, token, row["actor"], row["organization"], row["branch"], OPERATIONS[row["kind"]])
        if self.link_epoch(db, row["source"], scope, now) != row["epoch"]:
            raise PermissionError("Actor link unavailable")
        capability = Cap.RECOVERY_CHANGE_OWN if posting else Cap.RECOVERY_READ_OWN
        require_financial_permission(db, token, scope.organization_id, scope.branch_id, capability)
        revision = db.execute("""SELECT revision,fields,expires FROM synthetic_confirmation_revisions_v1
                                 WHERE id=? ORDER BY revision DESC LIMIT 1""", (draft_id,)).fetchone()
        if revision is None:
            raise RecoveryConflict()
        digest = hashlib.sha256(canonical([draft_id, row["source"], row["actor"], row["organization"],
                                          row["branch"], row["epoch"], row["kind"], *revision]).encode()).hexdigest()
        preview = Preview(draft_id, revision["revision"], digest, row["organization"], row["branch"],
                          row["kind"], json.loads(revision["fields"]), revision["expires"])
        return row, scope, preview

    def _fields(self, db, scope, kind, fields):
        expected = {"sale": {"total_kobo", "paid_kobo", "customer_id"},
                    "repayment": {"amount_kobo", "customer_id"},
                    "expense": {"amount_kobo", "category", "description"}}[kind]
        if fields.keys() != expected:
            raise ValueError("Incomplete financial preview")
        for name in expected:
            if name.endswith("_kobo"):
                value = fields[name]
                if type(value) is not int or value < 0 or to_kobo(from_kobo(value)) != value:
                    raise ValueError("Invalid kobo")
                if name != "paid_kobo" and value == 0:
                    raise ValueError("Zero amount")
        if kind == "sale" and fields["paid_kobo"] > fields["total_kobo"]:
            raise ValueError("Invalid payment")
        if kind == "expense":
            if (fields["category"] not in {"fuel", "transport", "rent", "supplies"}
                    or not fields["description"] or expense_description(fields["description"]) != fields["description"]):
                raise ValueError("Invalid expense details")
        elif not db.execute("SELECT 1 FROM customers WHERE business_id=? AND id=?",
                            (scope.branch_id, fields["customer_id"])).fetchone():
            raise PermissionError("Customer unavailable")

    def prepare(self, claim, token, *, description=None):
        now = self.clock()
        review = self.transport.deliver(claim, now=now)
        if review is None:
            raise PermissionError("Review claim unavailable")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            channel = review.channel
            scope = self._scope(db, token, review.actor_id, channel.organization_id,
                                channel.branch_id, Cap.CUSTOMER_READ)
            epoch = self.link_epoch(db, review.correlation_id, scope, now)
            if type(epoch) is not int or epoch != review.linked_at:
                raise PermissionError("Actor link unavailable")
            existing = db.execute("SELECT id FROM synthetic_confirmation_drafts_v1 WHERE source=?",
                                  (review.correlation_id,)).fetchone()
            if existing:
                return self._load(db, existing["id"], token, now)[2]

            def find(name):
                return [row[0] for row in db.execute(
                    "SELECT id,name FROM customers WHERE business_id=?", (scope.branch_id,)
                ) if row["name"].casefold() == name.casefold()]

            proposal = draft(review.text, find)
            kind = proposal.get("kind")
            issues = proposal["issues"]
            if kind not in OPERATIONS or (issues and not (kind == "expense" and set(issues) == {"description"} and description)):
                raise ValueError("Review requires details")
            require_financial_permission(db, token, scope.organization_id, scope.branch_id, OPERATIONS[kind])
            fields = {name: proposal[name] for name in
                      ("total_kobo", "paid_kobo", "amount_kobo", "customer_id", "category") if name in proposal}
            if kind == "expense":
                fields["description"] = description
            self._fields(db, scope, kind, fields)
            draft_id = str(uuid4())
            db.execute("INSERT INTO synthetic_confirmation_drafts_v1 VALUES (?,?,?,?,?,?,?,'ready')",
                       (draft_id, review.correlation_id, scope.user_id, scope.organization_id, scope.branch_id,
                        epoch, kind))
            db.execute("INSERT INTO synthetic_confirmation_revisions_v1 VALUES (?,1,?,?)",
                       (draft_id, canonical(fields), now + 120))
            return self._load(db, draft_id, token, now)[2]

    def amend(self, preview, token, fields=None):
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            row, scope, current = self._load(db, preview.draft_id, token, now)
            if current != preview or row["state"] != "ready" or now >= current.expires:
                raise ValueError("Draft cannot be changed")
            if fields is None:
                db.execute("UPDATE synthetic_confirmation_drafts_v1 SET state='cancelled' WHERE id=?",
                           (current.draft_id,))
                return None
            self._fields(db, scope, current.kind, fields)
            db.execute("INSERT INTO synthetic_confirmation_revisions_v1 VALUES (?,?,?,?)",
                       (current.draft_id, current.revision + 1, canonical(fields), now + 120))
            return self._load(db, current.draft_id, token, now)[2]

    @staticmethod
    def _payload(preview):
        values = {}
        for name, value in preview.fields.items():
            if name.endswith("_kobo"):
                values[name[:-5]] = format(from_kobo(value), ".2f")
            else:
                values[name] = value
        return EVIDENCE_MODELS[preview.kind](**values, reference="SYN-" + preview.draft_id,
                                            confirmed=True).model_dump()

    def _recover(self, db, scope, current):
        result = db.execute("SELECT * FROM synthetic_confirmation_results_v1 WHERE id=?",
                            (current.draft_id,)).fetchone()
        approval = db.execute("SELECT revision,digest FROM synthetic_confirmation_approvals_v1 WHERE id=?",
                              (current.draft_id,)).fetchone()
        if (tuple(approval or ()) != (current.revision, current.digest) or result is None
                or (result["revision"], result["digest"]) != (current.revision, current.digest)):
            return Outcome("reconciliation_required")
        row, payload = _attempt(db, scope, current.draft_id)
        if row["kind"] != current.kind or payload != {
            **self._payload(current), "_transaction_id": result["transaction_id"],
        }:
            return Outcome("reconciliation_required")
        verified = _verify_commit(self.ledger, db, row, payload)
        return Outcome("committed", verified["id"])

    def _approve(self, db, current):
        if db.execute("SELECT 1 FROM recovery_attempts WHERE id=?", (current.draft_id,)).fetchone():
            raise RecoveryConflict()
        db.execute("INSERT INTO synthetic_confirmation_approvals_v1 VALUES (?,?,?)",
                   (current.draft_id, current.revision, current.digest))

    def _save(self, db, scope, current):
        return _save_authorized(self.ledger, db, scope, current.draft_id, current.kind,
                                self._payload(current))["id"]

    def _persist(self, db, current, transaction_id, now):
        db.execute("INSERT INTO synthetic_confirmation_results_v1 VALUES (?,?,?,?,?)",
                   (current.draft_id, current.revision, current.digest, transaction_id, now))
        db.execute("UPDATE synthetic_confirmation_drafts_v1 SET state='committed' WHERE id=?", (current.draft_id,))

    def confirm(self, draft_id, revision, digest, token, *, recover_only=False):
        if not self.enabled:
            return Outcome("disabled")
        if type(revision) is not int or not isinstance(digest, str) or not digest.isascii() or len(digest) != 64:
            return Outcome("rejected")
        try:
            with self.ledger.connect() as db:
                db.execute("BEGIN" if recover_only else "BEGIN IMMEDIATE")
                now = self.clock()
                row, scope, current = self._load(db, draft_id, token, now, posting=not recover_only)
                if revision != current.revision or not hmac.compare_digest(current.digest, digest):
                    return Outcome("rejected")
                if recover_only or row["state"] == "committed":
                    return self._recover(db, scope, current)
                if row["state"] != "ready" or now >= current.expires:
                    return Outcome("rejected")
                self._fields(db, scope, current.kind, current.fields)
                self._approve(db, current)
                transaction_id = self._save(db, scope, current)
                self._persist(db, current, transaction_id, now)
                result = self._recover(db, scope, current)
                if result.state != "committed":
                    raise RecoveryConflict()
            return result
        except PermissionError:
            return Outcome("denied")
        except (OSError, sqlite3.Error, ReplayRejected, RecoveryConflict, RecoveryNotFound):
            return Outcome("reconciliation_required")
        except ValueError:
            return Outcome("rejected")
