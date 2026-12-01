"""Independent, append-only retention of accepted public trust commitments."""

from tests.admission_crypto import canonical, sha
from tests.conversation_archive_restoration import RestorationAudit
from tests.conversation_cross_host_trust import AUDIT, STALE, UNAVAILABLE, archive_states, validated_anchor, uuid
from tests.conversation_custody import database, initialize
from tests.conversation_identity import ZERO, checked_wire, parse, require, wire
from tests.conversation_trust_envelope import digest


RETAIN = b"KLD independent exercise retention v1\0"


class RetentionJournal:
    def __init__(self, path, anchor, identity, public, private=None):
        self.path, self.anchor = path, parse(canonical(anchor))
        uuid(identity)
        require(public not in validated_anchor(self.anchor), "UNTRUSTED_SIGNER")
        self.identity, self.public, self.private = identity, public, private

    def initialize(self):
        initialize(self.path, """CREATE TABLE independent_pins(sequence INTEGER PRIMARY KEY,
            event BLOB NOT NULL) STRICT""", "independent_pins", "sequence=NEW.sequence")

    def _history(self, db):
        head, history = ZERO, []
        for row in db.execute("SELECT sequence,event FROM independent_pins ORDER BY sequence"):
            event = parse(row["event"])
            body = checked_wire(event, self.public, RETAIN)
            require(set(body) == {"version", "sequence", "previous", "retainer", "signer",
                                 "domain", "sources", "commitments", "result"}
                    and body["version"] == 1 and body["sequence"] == row["sequence"] == len(history) + 1
                    and body["previous"] == head and body["retainer"] == self.identity
                    and body["signer"] == digest(self.public) and body["domain"] == self.anchor["domain"]
                    and body["sources"] == self.anchor["sources"]
                    and body["result"] == "EXTERNALLY_ACCEPTED", AUDIT)
            head = sha(event)
            history.append(event)
        return head, history

    def current(self, expected):
        require(expected not in {None, ZERO}, UNAVAILABLE)
        with database(self.path) as db:
            head, history = self._history(db)
            require(head == expected, STALE)
            return history[-1]

    def retain(self, records, archive_head, expected, *, restoration=None, audit_head=ZERO):
        states = archive_states(records, {**self.anchor, "head": archive_head})
        current = states[-1]
        require(current.vector is not None, UNAVAILABLE)
        audits = []
        if restoration is not None:
            require(isinstance(restoration, RestorationAudit) and
                    all(restoration.anchor[field] == self.anchor[field] for field in ("domain", "archive", "observer", "sources")),
                    AUDIT)
            with database(restoration.path) as db:
                actual, audits = restoration._history(db)
                require(actual == audit_head and audit_head != ZERO, AUDIT)
                for event in audits:
                    claim = event["body"]["approval"]["body"]
                    origin = next((state for state in states if state.head == claim["trusted"]), None)
                    require(origin is not None and claim["epoch"] == len(origin.epochs)
                            and all(claim[field] == origin.vector[field]
                                    for field in ("registry", "witness", "custody", "audit")), AUDIT)
        else:
            require(audit_head == ZERO, AUDIT)
        vector = {"archive": current.head, "archive_seq": current.sequence, "restoration": audit_head,
                  "epoch": len(current.epochs), "eligible": sorted(set(self.anchor["approvers"]) - set(current.disabled)),
                  "phase": current.phase, "incident": current.incident, **current.vector}
        with database(self.path, read=False) as db:
            head, history = self._history(db)
            if history:
                last = history[-1]["body"]
                if last["commitments"] == vector:
                    require(expected in {head, last["previous"]}, STALE)
                    return history[-1]
                prior = last["commitments"]
                require(any(state.head == prior["archive"] for state in states), STALE)
                require(prior["restoration"] in {ZERO, *(sha(event) for event in audits)}, AUDIT)
            require(head == expected and expected is not None, STALE)
            event = wire(self.private, RETAIN, {"version": 1, "sequence": len(history) + 1, "previous": head,
                                               "retainer": self.identity, "signer": digest(self.public),
                                               "domain": self.anchor["domain"], "sources": self.anchor["sources"],
                                               "commitments": vector, "result": "EXTERNALLY_ACCEPTED"})
            checked_wire(event, self.public, RETAIN)
            self._insert(db, event)
        return event

    @staticmethod
    def _insert(db, event):
        db.execute("INSERT INTO independent_pins VALUES (?,?)", (event["body"]["sequence"], canonical(event)))
