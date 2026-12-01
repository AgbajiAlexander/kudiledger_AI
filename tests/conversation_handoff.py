"""Case-scoped disclosure and acknowledgement of independently witnessed evidence."""

from dataclasses import dataclass, replace
from uuid import uuid4

from app.conversation.durable import _stream, _timestamp
from tests.admission_crypto import canonical, sha
from tests.conversation_custody import (
    DISCLOSURE, CONFLICT, CONTINUITY, CustodyError, append_only, disclosure,
)
from tests.conversation_investigation_harness import CONTINUITY_UNKNOWN


@dataclass(frozen=True)
class Bundle:
    handoff: str
    commitment: str
    case: str
    checkpoint: str
    manifest: bytes
    approval: bytes
    approval_signature: bytes
    attestation: bytes
    signature: bytes
    classification: str
    investigation_evidence: str
    original_id: str | None


class Handoff:
    def __init__(self, investigator, custody):
        self.investigator, self.custody = investigator, custody
        self.live = investigator.live

    def initialize(self):
        with self.live.conversation._transaction() as db:
            db.execute("""CREATE TABLE evidence_handoffs (
                id TEXT PRIMARY KEY NOT NULL, case_id TEXT NOT NULL REFERENCES investigation_cases(id),
                reviewer TEXT NOT NULL, custodian TEXT NOT NULL, checkpoint TEXT NOT NULL,
                bundle TEXT NOT NULL, disclosure INTEGER NOT NULL, created TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status='delivered'), version INTEGER NOT NULL, digest TEXT NOT NULL,
                UNIQUE(case_id,bundle)
            ) STRICT""")
            db.execute("""CREATE TABLE evidence_acknowledgements (
                id TEXT PRIMARY KEY NOT NULL REFERENCES evidence_handoffs(id), reviewer TEXT NOT NULL,
                bundle TEXT NOT NULL, accepted TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL
            ) STRICT""")
            append_only(db, "evidence_handoffs", "id=NEW.id OR (case_id=NEW.case_id AND bundle=NEW.bundle)")
            append_only(db, "evidence_acknowledgements", "id=NEW.id")

    def _bundle(self, financial, case, route, current, history, approval):
        case_id = case["id"]
        if history is None or history.live is not self.live:
            raise CustodyError(CONTINUITY)
        checkpoint = self.custody.pair(current, history, (history.conversation.path, history.replay.path))
        expected = disclosure(self.custody.trust, checkpoint, case_id, case["reviewer"], case["digest"],
                              case["reveal"])
        if approval.verify(self.custody.trust.custodian, DISCLOSURE) != expected:
            raise CustodyError(CONFLICT)
        with history.conversation._transaction(read=True) as conversation, history._ledger() as ledger:
            finding = self.investigator._inspect(history, conversation, ledger, financial, case, route)
            if finding.classification == CONTINUITY_UNKNOWN:
                raise CustodyError(CONTINUITY)
            reservation, draft, _ = history._reservation_draft(conversation, _stream(route), route, case["message"])
            if reservation is None or reservation["request_id"] != case["request"]:
                raise CustodyError(CONFLICT)
        receipt = current[2]
        manifest = {
            "version": 1, "case": case_id, "checkpoint": checkpoint, "approval": approval.digest,
            "receipt": receipt.digest, "scope": case["digest"],
            "reservation": sha(case["request"]), "draft": draft.commitment,
            "attempt": sha(case["attempt"]), "classification": finding.classification,
            "evidence": finding.evidence, "original_id": finding.original_id,
        }
        return Bundle("", sha(manifest), case_id, checkpoint, canonical(manifest), approval.content,
                      approval.signature, receipt.content, receipt.signature, finding.classification,
                      finding.evidence, finding.original_id)

    def _operation(self, action, case_id, token, history, approval, handoff=None, confirmation=None, *, export=None):
        # Ledger and conversation lock ordering matches dispatch and coordinated capture.
        with self.custody.current() as current, self.live.conversation._transaction(read=action == "retrieve") as db, \
                self.live._ledger() as financial:
            try:
                case, route = self.investigator._authorize(db, financial, case_id, token)
            except PermissionError:
                raise PermissionError("HANDOFF_REVOKED") from None
            bundle = self._bundle(financial, case, route, current, history, approval)
            if action == "deliver":
                row = db.execute("SELECT * FROM evidence_handoffs WHERE case_id=? AND bundle=?",
                                 (case_id, bundle.commitment)).fetchone()
                if row is None:
                    handoff = str(uuid4())
                    record = (handoff, case_id, case["reviewer"], self.custody.trust.identity, bundle.checkpoint,
                              bundle.commitment, case["reveal"], _timestamp(self.live.conversation.clock()),
                              "delivered", 1)
                    self._record(db, record)
                else:
                    handoff = row["id"]
            row = db.execute("SELECT * FROM evidence_handoffs WHERE id=? AND case_id=?", (handoff, case_id)).fetchone()
            if (row is None or row["digest"] != sha(tuple(row)[:-1]) or row["reviewer"] != case["reviewer"]
                    or row["custodian"] != self.custody.trust.identity or row["checkpoint"] != bundle.checkpoint
                    or row["bundle"] != bundle.commitment or row["disclosure"] != case["reveal"]
                    or row["version"] != 1):
                raise CustodyError(CONFLICT)
            previous = db.execute("SELECT * FROM evidence_acknowledgements WHERE id=?", (handoff,)).fetchone()
            if previous is not None and (previous["digest"] != sha(tuple(previous)[:-1])
                    or tuple(previous)[1:3] != (case["reviewer"], bundle.commitment) or previous["version"] != 1):
                raise CustodyError(CONFLICT)
            if action == "ack":
                if confirmation != "acknowledge " + bundle.commitment:
                    raise CustodyError(CONFLICT)
                if previous is None:
                    record = (handoff, case["reviewer"], bundle.commitment,
                              _timestamp(self.live.conversation.clock()), 1)
                    db.execute("INSERT INTO evidence_acknowledgements VALUES (?,?,?,?,?,?)", (*record, sha(record)))
            released = replace(bundle, handoff=handoff)
            if export is not None:
                if case["reveal"] or previous is None:
                    raise PermissionError("DISCLOSURE_UNAUTHORIZED")
                return export(released, case["reviewer"], case["digest"], row["digest"], previous["digest"])
            return released

    @staticmethod
    def _record(db, record):
        db.execute("INSERT INTO evidence_handoffs VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*record, sha(record)))

    def deliver(self, case, token, history, approval):
        return self._operation("deliver", case, token, history, approval)

    def retrieve(self, case, token, history, approval, handoff):
        return self._operation("retrieve", case, token, history, approval, handoff)

    def acknowledge(self, case, token, history, approval, handoff, confirmation):
        return self._operation("ack", case, token, history, approval, handoff, confirmation)

    def export_redacted(self, case, token, history, approval, handoff, export):
        """Run the fixture exporter before releasing the live authorization snapshot."""
        return self._operation("retrieve", case, token, history, approval, handoff, export=export)
