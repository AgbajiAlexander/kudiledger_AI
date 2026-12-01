"""Synthetic staged archive admission and incident signing under archived root epochs."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from tests.admission_crypto import canonical, sha
from tests.conversation_cross_host_recovery import ExternalArchive, Observer, RootCeremony
from tests.conversation_cross_host_trust import (
    AUDIT, RECOVERY_REQUIRED, TRANSITION, UNAVAILABLE, archive_states, validated_anchor,
)
from tests.conversation_custody import append_only, database, initialize
from tests.conversation_identity import ZERO, VerificationError, checked_wire, parse, public_key, raw_hex, require, wire
from tests.conversation_sandbox_recovery import INCIDENT, Emergency
from tests.conversation_trust_envelope import digest, utc


RESTORE = b"KLD independent archive restoration approval v1\0"
AUDITED = b"KLD archive restoration audit acceptance v1\0"


class EpochEmergency(Emergency):
    """Write using an epoch authorized by an independently supplied archive head."""

    def __init__(self, registry, continuity, clock, ceremony, expected):
        super().__init__(registry, continuity, clock)
        self.ceremony, self.expected = ceremony, expected

    def _states(self):
        archive = self.ceremony.archive
        return archive_states(archive.records(), {**archive.anchor, "head": self.expected})

    def _verify_incident(self, event):
        body = event["body"]
        states = self._states()
        first = next((state for state in states if len(state.epochs) == 1 and state.phase == "activated"), None)
        if body["version"] == 1:
            require(first is None or body["sequence"] <= first.vector["audit_seq"], AUDIT)
            return super()._verify_incident(event)
        require(body["version"] == 2, AUDIT)
        pinned = next((state for state in states if state.head == body["archive"]), None)
        require(pinned is not None and pinned.phase == "active" and pinned.epochs
                and body["epoch"] == len(pinned.epochs)
                and pinned.vector["audit_seq"] == body["sequence"] - 1
                and pinned.vector["audit"] == body["previous"]
                and pinned.vector["registry"] == body["registry_before"]
                and pinned.vector["witness"] == body["witness"], AUDIT)
        following = next((state for state in states
                          if state.phase == "activated" and len(state.epochs) > body["epoch"]), None)
        require(following is None or body["sequence"] <= following.vector["audit_seq"], AUDIT)
        return checked_wire(event, pinned.root, INCIDENT)

    def _check_epoch(self, events):
        state = self._states()[-1]
        require(all(item.get("epoch", 0) == len(state.epochs) for item in events.values()), TRANSITION)

    def _seal_incident(self, record):
        state = self._states()[-1]
        record.update(version=2, epoch=len(state.epochs), archive=state.head)
        event = wire(self.registry.private, INCIDENT, record)
        self._verify_incident(event)
        return event

    def _advance(self, incident, policy, step, request):
        archive = self.ceremony.archive
        with database(archive.path) as db:
            state = archive.current(self.expected, db)
            require(state.phase == "active" and state.epochs and self.registry.epochs == state.epochs, TRANSITION)
            with self.registry._db() as audit_db:
                rows, _ = self._read(audit_db)
            prior = next((row for row in rows if row["incident"] == incident and row["step"] == step), None)
            if prior is not None:
                require(prior.get("epoch") == len(state.epochs) and
                        prior["request"] == sha([policy["registry"], policy["witness"], request]), RECOVERY_REQUIRED)
                return prior
            self.ceremony._matches(policy, state)
            return super()._advance(incident, policy, step, request)


def archive_schema(db):
    return db.execute("SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name").fetchall()


def candidate_state(candidate, expected):
    require(expected not in {None, ZERO}, UNAVAILABLE)
    path = Path(candidate.path)
    try:
        require(not any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")),
                RECOVERY_REQUIRED)
        require(path.stat().st_size <= 8 * 1024 * 1024, RECOVERY_REQUIRED)
        before = digest(path.read_bytes())
        with closing(sqlite3.connect(":memory:")) as template, database(path, immutable=True) as db:
            template.execute(ExternalArchive.SCHEMA)
            append_only(template, "retained", ExternalArchive.GUARD)
            require(archive_schema(template) == list(map(tuple, archive_schema(db))) and
                    db.execute("PRAGMA quick_check").fetchone()[0] == "ok", RECOVERY_REQUIRED)
            state = candidate.current(expected, db)
        require(digest(path.read_bytes()) == before, RECOVERY_REQUIRED)
        return state, before
    except (OSError, sqlite3.Error) as error:
        raise VerificationError(UNAVAILABLE) from error


def restoration_claim(ceremony, candidate, policy, expected, incident):
    identity = {name: value for name, value in candidate.anchor.items() if name != "head"}
    authorized = {name: value for name, value in ceremony.archive.anchor.items() if name != "head"}
    require(str(UUID(incident)) == incident and identity == authorized, RECOVERY_REQUIRED)
    state, file_digest = candidate_state(candidate, expected)
    if state.epochs:
        original = ceremony.observer
        observer = Observer(None, candidate.anchor, original.continuity, None, original.clock)
        candidate_ceremony = RootCeremony(candidate, observer)
        registry = observer.reader(original.continuity.registry.path, state)
        observer.emergency = EpochEmergency(registry, original.continuity, original.clock,
                                           candidate_ceremony, expected)
        candidate_ceremony._matches(policy, state)
    else:
        ceremony._matches(policy, state)
    require(digest(Path(candidate.path).read_bytes()) == file_digest, RECOVERY_REQUIRED)
    return {
        "version": 1, "incident": incident, "domain": candidate.anchor["domain"],
        "archive": digest(public_key(candidate.anchor["archive"])), "sources": candidate.anchor["sources"],
        "trusted": expected, "candidate": state.head, "backup": file_digest,
        "epoch": len(state.epochs), "registry": state.vector["registry"], "witness": state.vector["witness"],
        "custody": state.vector["custody"], "audit": state.vector["audit"], "result": "VERIFIED",
    }


def prepare_restoration(ceremony, candidate, policy, expected, incident):
    claim = restoration_claim(ceremony, candidate, policy, expected, incident)
    return wire(ceremony.observer.private, RESTORE, claim)


class RestorationAudit:
    """Separate retained audit. Applying a backup is an explicit administrative action."""

    def __init__(self, path, anchor, private, clock):
        self.path, self.anchor, self.private, self.clock = path, parse(canonical(anchor)), private, clock
        self.keys = validated_anchor(self.anchor)

    def initialize(self):
        initialize(self.path, """CREATE TABLE restorations(sequence INTEGER PRIMARY KEY, incident TEXT UNIQUE NOT NULL,
            event BLOB NOT NULL) STRICT""", "restorations", "sequence=NEW.sequence OR incident=NEW.incident")

    def _verify_approval(self, approval):
        claim = checked_wire(approval, self.keys[2], RESTORE)
        require(set(claim) == {"version", "incident", "domain", "archive", "sources", "trusted", "candidate", "backup",
                               "epoch", "registry", "witness", "custody", "audit", "result"}
                and claim["version"] == 1 and type(claim["epoch"]) is int and claim["epoch"] >= 0
                and str(UUID(claim["incident"])) == claim["incident"]
                and claim["domain"] == self.anchor["domain"] and claim["sources"] == self.anchor["sources"]
                and claim["archive"] == digest(self.keys[3]) and claim["candidate"] == claim["trusted"]
                and claim["trusted"] not in {None, ZERO} and claim["result"] == "VERIFIED", RECOVERY_REQUIRED)
        for item in ("backup", "trusted", "registry", "witness", "custody", "audit"):
            raw_hex(claim[item], 32, RECOVERY_REQUIRED)
        return claim

    def _history(self, db):
        previous, records = ZERO, []
        for row in db.execute("SELECT * FROM restorations ORDER BY sequence"):
            event = parse(row["event"])
            body = checked_wire(event, self.keys[3], AUDITED)
            claim = self._verify_approval(body["approval"])
            require(body == {"version": 1, "sequence": len(records) + 1, "previous": previous,
                             "incident": row["incident"], "approval": body["approval"], "outcome": "VALIDATED",
                             "timestamp": body["timestamp"]}
                    and row["sequence"] == body["sequence"] and row["incident"] == claim["incident"], AUDIT)
            utc(body["timestamp"])
            previous = sha(event)
            records.append(event)
        return previous, records

    def append(self, approval, expected):
        claim = self._verify_approval(approval)
        with database(self.path, read=False) as db:
            head, records = self._history(db)
            for event in records:
                if event["body"]["incident"] == claim["incident"]:
                    require(event["body"]["approval"] == approval, AUDIT)
                    return event
            require(head == expected, AUDIT)
            event = wire(self.private, AUDITED, {"version": 1, "sequence": len(records) + 1, "previous": head,
                                                "incident": claim["incident"], "approval": approval,
                                                "outcome": "VALIDATED", "timestamp": self.clock().isoformat()})
            checked_wire(event, self.keys[3], AUDITED)
            self._insert(db, event)
        return event

    @staticmethod
    def _insert(db, event):
        body = event["body"]
        db.execute("INSERT INTO restorations VALUES (?,?,?)", (body["sequence"], body["incident"], canonical(event)))

    def admit(self, ceremony, candidate, policy, expected, incident, expected_audit):
        with database(self.path) as db:
            head, records = self._history(db)
            require(head == expected_audit and expected_audit not in {None, ZERO}, AUDIT)
            claim = restoration_claim(ceremony, candidate, policy, expected, incident)
            require(any(event["body"]["approval"]["body"] == claim for event in records), RECOVERY_REQUIRED)
            return candidate.current(expected)
