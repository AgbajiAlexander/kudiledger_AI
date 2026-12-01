"""Disposable external archive, continuity observer and active-root registry ceremony."""

import sqlite3
from uuid import uuid4

from tests.admission_crypto import canonical, sha
from tests.conversation_custody import database, initialize
from tests.conversation_cross_host_trust import (
    AUDIT, OBSERVATION, RECOVERY_REQUIRED, RETAINED, STALE, TRANSITION, UNAVAILABLE,
    advance, archive_states, validated_anchor,
)
from tests.conversation_identity import ZERO, IdentityRegistry, VerificationError, parse, public_key, require, wire
from tests.conversation_sandbox_recovery import Continuity
from tests.conversation_trust_envelope import digest


class ExternalArchive:
    SCHEMA = """CREATE TABLE retained(sequence INTEGER PRIMARY KEY, request TEXT UNIQUE NOT NULL,
            record BLOB NOT NULL) STRICT"""
    GUARD = "sequence=NEW.sequence OR request=NEW.request"

    def __init__(self, path, anchor, private, clock):
        self.path, self.private, self.clock = path, private, clock
        self.anchor = parse(canonical(anchor))

    def initialize(self):
        initialize(self.path, self.SCHEMA, "retained", self.GUARD)

    def _load(self, db):
        records = []
        for row in db.execute("SELECT * FROM retained ORDER BY sequence"):
            record = parse(row["record"])
            require(row["sequence"] == len(records) + 1 and
                    row["request"] == record["observation"]["body"]["id"], RECOVERY_REQUIRED)
            records.append(record)
        return records

    def records(self):
        try:
            with database(self.path) as db:
                return self._load(db)
        except (OSError, sqlite3.Error) as error:
            raise VerificationError(UNAVAILABLE) from error

    def current(self, expected, db=None):
        records = self._load(db) if db is not None else self.records()
        return archive_states(records, {**self.anchor, "head": expected})[-1]

    def append(self, observation, expected):
        observation = parse(canonical(observation))
        try:
            with database(self.path, read=False) as db:
                records = self._load(db)
                states = archive_states(records, self.anchor, pinned=False)
                event = observation["body"]
                for record in records:
                    if record["observation"]["body"]["id"] == event["id"]:
                        require(record["observation"] == observation, STALE)
                        return record
                previous = states[-1].head if states else ZERO
                require(previous == expected, STALE)
                acceptance = wire(self.private, RETAINED, {
                    "version": 1, "domain": self.anchor["domain"], "observation": sha(observation),
                    "sequence": len(records) + 1, "previous": previous,
                    "archive": digest(public_key(self.anchor["archive"])), "created": self.clock().isoformat(),
                })
                record = {"observation": observation, "acceptance": acceptance}
                archive_states([*records, record], self.anchor, pinned=False)
                self._insert(db, record)
            return record
        except (OSError, sqlite3.Error) as error:
            raise VerificationError(UNAVAILABLE) from error

    @staticmethod
    def _insert(db, record):
        item = record["observation"]["body"]
        db.execute("INSERT INTO retained VALUES (?,?,?)", (item["sequence"], item["id"], canonical(record)))


class Observer:
    """The off-host observer verifies retained prefixes and signs no registry events."""

    def __init__(self, private, anchor, continuity, emergency, clock):
        self.private, self.anchor = private, parse(canonical(anchor))
        self.continuity, self.emergency, self.clock = continuity, emergency, clock
        self.keys = validated_anchor(self.anchor)

    def sign(self, state, kind, payload, *, request=None):
        message = {
            "version": 1, "id": request or str(uuid4()), "domain": self.anchor["domain"],
            "sources": self.anchor["sources"], "authority": digest(self.keys[2]),
            "sequence": 1 if state is None else state.sequence + 1,
            "previous": ZERO if state is None else state.head,
            "kind": kind, "payload": payload, "created": self.clock().isoformat(),
        }
        observation = wire(self.private, OBSERVATION, message)
        if state is not None:
            advance(state, observation, self.anchor, self.keys)
        return observation

    def reader(self, path, state):
        from tests.conversation_identity import RegistryReader

        epochs = state.epochs if state else ()
        return RegistryReader(path, self.keys[0], self.keys[1], epochs=epochs)

    def capture(self, policy, state=None, *, registry_path=None):
        """Inspect real fixture evidence before attesting a checkpoint vector."""
        prior = state.vector if state else None
        require(policy["sources"] == self.anchor["sources"] and policy["root"] == self.anchor["root"]
                and policy["recovery"] == self.anchor["recovery"], RECOVERY_REQUIRED)
        registry = self.reader(registry_path or self.continuity.registry.path, state)
        continuity = Continuity(registry, self.continuity.witness, self.continuity.custody,
                                self.continuity.producer_store)
        with continuity.snapshot(policy) as (_, view, chain), registry._db() as db:
            audits, audit_head = self.emergency._read(db)
            audit_events = db.execute("SELECT audit FROM incidents ORDER BY sequence").fetchall()
            witness = chain[-1]["witness"]["body"]["payload"]
            if prior:
                require(prior["registry_seq"] < len(view.heads)
                        and view.heads[prior["registry_seq"]] == prior["registry"], STALE)
                require(prior["witness_seq"] <= len(chain)
                        and sha(chain[prior["witness_seq"] - 1]["witness"]) == prior["witness"]
                        and chain[prior["witness_seq"] - 1]["witness"]["body"]["payload"]["checkpoint"] ==
                        prior["custody"], STALE)
                if prior["audit_seq"]:
                    require(prior["audit_seq"] <= len(audit_events)
                            and sha(parse(audit_events[prior["audit_seq"] - 1][0])) == prior["audit"], AUDIT)
            return {"registry": view.head, "registry_seq": view.sequence, "witness": policy["witness"],
                    "witness_seq": len(chain), "custody": witness["checkpoint"], "audit": audit_head,
                    "audit_seq": len(audits), "policy": sha(policy)}

    def checkpoint(self, policy, state=None):
        policy = parse(canonical(policy))
        vector = self.capture(policy, state)
        return self.sign(state, "checkpoint", {"root": digest(state.root if state else self.keys[0]),
                                               "vector": vector})


class RootCeremony:
    def __init__(self, archive, observer):
        self.archive, self.observer = archive, observer

    def current(self, policy, expected):
        state = self.archive.current(expected)
        require(state.phase == "active", TRANSITION)
        self._matches(policy, state)
        return state

    def _matches(self, policy, state):
        vector = self.observer.capture(policy, state)
        require(vector["audit"] == state.vector["audit"], AUDIT)
        require(vector == state.vector, STALE)

    def declaration(self, policy, expected, incident, reason):
        state = self.current(policy, expected)
        with self.observer.emergency._unfrozen():
            return self.observer.sign(state, "declare", {"incident": incident, "affected": digest(state.root),
                                                     "reason": reason, "vector": state.vector})

    def approve(self, policy, expected, claim, approvals):
        state = self.archive.current(expected)
        require(state.phase == "declared", TRANSITION)
        self._matches(policy, state)
        _, view = self.observer.reader(self.observer.continuity.registry.path, state).read(state.vector["registry"])
        require(public_key(claim["replacement"]) not in view.fingerprints, TRANSITION)
        return self.observer.sign(state, "approve", {"claim": claim, "approvals": approvals})

    def activate(self, policy, expected, proof):
        state = self.archive.current(expected)
        require(state.phase == "approved", TRANSITION)
        self._matches(policy, state)
        return self.observer.sign(state, "activate", {"claim": state.transition, "proof": proof})

    def validate_restore(self, policy, expected, staged_registry):
        state = self.archive.current(expected)
        restored = self.observer.capture(policy, state, registry_path=staged_registry)
        require(restored["audit"] == state.vector["audit"], AUDIT)
        require(restored == state.vector, STALE)
        return self.observer.reader(staged_registry, state)

    def change(self, policy, expected, private, change):
        # The archive read snapshot cannot advance to a competing epoch during this writer operation.
        with database(self.archive.path) as db:
            state = self.archive.current(expected, db)
            require(state.phase in {"active", "activated"}, TRANSITION)
            self._matches(policy, state)
            reader = self.observer.reader(self.observer.continuity.registry.path, state)
            writer = IdentityRegistry(reader.path, reader.root, reader.recovery, private, epochs=state.epochs)
            return writer.change(change, state.vector["registry"])
