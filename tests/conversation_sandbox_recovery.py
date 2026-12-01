"""Test-only trust publication and supervised recovery using the existing registry."""

import sqlite3
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from uuid import UUID

from tests.admission_crypto import canonical, sha
from tests.conversation_custody import CustodyError, append_only, database, initialize
from tests.conversation_evidence_export import legacy_records
from tests.conversation_identity import (
    RECOVERY, ZERO, RegistryView, VerificationError, checked_wire, parse, public_key, require, wire,
)
from tests.conversation_offline_evidence import verify_chain
from tests.conversation_trust_envelope import digest, history, issue


INCIDENT = b"KLD sandbox incident audit v1\0"
CEREMONY = b"KLD sandbox independent recovery authorization v1\0"


class Continuity:
    def __init__(self, registry, witness, custody, producer_store):
        self.registry, self.witness = registry, witness
        self.custody, self.producer_store = custody, producer_store

    @contextmanager
    def snapshot(self, policy):
        require(policy["witness"] not in {None, ZERO}, "FRESHNESS_UNVERIFIABLE")
        require(public_key(policy["root"]) == self.registry.root
                and public_key(policy["recovery"]) == self.registry.recovery, "TRUST_RECOVERY_REQUIRED")
        with ExitStack() as stack:
            try:
                roster, view = stack.enter_context(self.registry.snapshot(policy["registry"]))
                current = stack.enter_context(self.custody.current())
                witness_db = stack.enter_context(database(self.witness.path))
                producer = stack.enter_context(database(self.producer_store))
                chain = self.witness._history(witness_db, view, policy, policy["witness"])[0]
                accepted, head = legacy_records(self.custody)
                require(current[0] == head and bool(chain) and len(accepted) == len(chain), "TRUST_RECOVERY_REQUIRED")
                require(verify_chain(chain, view, policy) == (head, policy["witness"]), "TRUST_RECOVERY_REQUIRED")
                for observed, witnessed in zip(accepted, chain, strict=True):
                    require(observed == {field: witnessed[field] for field in ("proposal", "receipt")},
                            "TRUST_RECOVERY_REQUIRED")
                    proposal = observed["proposal"]
                    row = producer.execute("SELECT content,signature FROM proposals WHERE id=?",
                                           (proposal["body"]["id"],)).fetchone()
                    require(row is not None and tuple(row) == (canonical(proposal["body"]),
                                                              bytes.fromhex(proposal["signature"])),
                            "TRUST_RECOVERY_REQUIRED")
            except (OSError, sqlite3.Error, CustodyError) as error:
                raise VerificationError("TRUST_RECOVERY_REQUIRED") from error
            yield roster, view, chain

    def verify(self, policy):
        with self.snapshot(policy) as observed:
            return observed


class TrustPublisher:
    def __init__(self, path, private, anchor, gate, clock):
        self.path, self.private, self.gate, self.clock = path, private, gate, clock
        self.anchor = parse(canonical(anchor))

    def initialize(self):
        initialize(self.path, "CREATE TABLE envelopes(sequence INTEGER PRIMARY KEY, envelope BLOB NOT NULL) STRICT",
                   "envelopes", "sequence=NEW.sequence")

    def publish(self, policy, previous):
        policy = parse(canonical(policy))
        with self.gate(policy) as (_, view, chain), database(self.path, read=False) as db:
            records = [parse(row["envelope"]) for row in db.execute("SELECT envelope FROM envelopes ORDER BY sequence")]
            head, prior = history(records, self.anchor) if records else (ZERO, None)
            if prior and prior["previous"] == previous and prior["policy"] == sha(policy):
                return records[-1]
            require(head == previous, "CHECKPOINT_STALE")
            if prior:
                require(prior["registry"] in view.heads and
                        prior["witness"] in {sha(entry["witness"]) for entry in chain}, "TRUST_RECOVERY_REQUIRED")
            now = self.clock()
            signed = issue(self.private, self.anchor, policy, len(records) + 1, head, now, now + timedelta(hours=1))
            history([*records, signed], self.anchor)
            self._insert(db, len(records) + 1, signed)
        return signed

    @staticmethod
    def _insert(db, number, signed):
        db.execute("INSERT INTO envelopes VALUES (?,?)", (number, canonical(signed)))

    def records(self):
        with database(self.path) as db:
            return [parse(row["envelope"]) for row in db.execute("SELECT envelope FROM envelopes ORDER BY sequence")]


def recovery_claim(incident, policy, replacement):
    return {"version": 1, "incident": incident, "registry": policy["registry"], "witness": policy["witness"],
            "replacement": replacement}


class Emergency:
    """Root-side audit in the same SQLite transaction as revocation and recovery."""

    def __init__(self, registry, continuity, clock):
        self.registry, self.continuity, self.clock = registry, continuity, clock

    def initialize(self):
        with self.registry._db(write=True) as db:
            db.execute("""CREATE TABLE incidents (
                sequence INTEGER PRIMARY KEY, incident TEXT NOT NULL, step TEXT NOT NULL,
                audit BLOB NOT NULL, UNIQUE(incident,step)
            ) STRICT""")
            append_only(db, "incidents", "sequence=NEW.sequence OR (incident=NEW.incident AND step=NEW.step)")

    def _read(self, db):
        records, previous = [], ZERO
        for row in db.execute("SELECT sequence,incident,step,audit FROM incidents ORDER BY sequence"):
            event = parse(row[3])
            body = self._verify_incident(event)
            require((body["sequence"], body["incident"], body["step"], body["previous"]) ==
                    (*tuple(row)[:3], previous) and body["sequence"] == len(records) + 1,
                    "TRUST_RECOVERY_REQUIRED")
            records.append(body)
            previous = sha(event)
        return records, previous

    def _verify_incident(self, event):
        require(event["body"]["version"] == 1, "TRUST_RECOVERY_REQUIRED")
        return checked_wire(event, self.registry.root, INCIDENT)

    def _seal_incident(self, record):
        event = wire(self.registry.private, INCIDENT, record)
        self._verify_incident(event)
        return event

    def _check_epoch(self, events):
        pass

    @contextmanager
    def _unfrozen(self):
        with self.registry._db() as db:
            records, _ = self._read(db)
            states = {row["incident"]: row["step"] for row in records}
            require(all(step == "RECOVERED" for step in states.values()), "EMERGENCY_FROZEN")
            yield

    @contextmanager
    def gate(self, policy):
        with self._unfrozen(), self.continuity.snapshot(policy) as observed:
            yield observed

    def service_policy(self, pinned):
        with self._unfrozen():
            return pinned()

    def declare(self, incident, policy, identity, old):
        return self._advance(incident, policy, "DECLARED", {"identity": identity, "old": old, "reason": "compromise"})

    def revoke(self, incident, policy):
        return self._advance(incident, policy, "REVOKED", {})

    def approve(self, incident, policy, replacement, approval, registry_approval):
        return self._advance(incident, policy, "APPROVED", {
            "replacement": replacement, "approval": approval, "registry_approval": registry_approval,
        })

    def recover(self, incident, policy):
        return self._advance(incident, policy, "RECOVERED", {})

    def _approve(self, incident, policy, request, declaration, view):
        try:
            replacement = request["replacement"]
            require(replacement["identity"] == declaration["identity"]
                    and replacement["old"] == declaration["old"] and replacement["action"] == "recover",
                    "TRUST_RECOVERY_REQUIRED")
            require(checked_wire(request["approval"], self.registry.recovery, CEREMONY) ==
                    recovery_claim(incident, policy, replacement), "TRUST_RECOVERY_REQUIRED")
            require(checked_wire(request["registry_approval"], self.registry.recovery, RECOVERY) == {
                "previous": view.head, "sequence": view.sequence + 1, "change": replacement,
            }, "TRUST_RECOVERY_REQUIRED")
        except (TypeError, KeyError, VerificationError) as error:
            raise VerificationError("TRUST_RECOVERY_REQUIRED") from error

    def _advance(self, incident, policy, step, request):
        require(str(UUID(incident)) == incident, "TRUST_RECOVERY_REQUIRED")
        policy, request = parse(canonical(policy)), parse(canonical(request))
        commitment = sha([policy["registry"], policy["witness"], request])
        with self.registry._db(write=True) as db:
            records, previous = self._read(db)
            events = {row["step"]: row for row in records if row["incident"] == incident}
            self._check_epoch(events)
            if step in events:
                prior = events[step]
                require(prior["request"] == commitment, "TRUST_RECOVERY_REQUIRED")
                return prior
            expected = {"DECLARED": (), "REVOKED": ("DECLARED",), "APPROVED": ("DECLARED", "REVOKED"),
                        "RECOVERED": ("DECLARED", "REVOKED", "APPROVED")}
            require(tuple(events) == expected[step], "TRUST_RECOVERY_REQUIRED")
            _, view, _ = self.continuity.verify(policy)
            head = view.head
            declaration = request if step == "DECLARED" else events["DECLARED"]["evidence"]
            details = request
            if step == "DECLARED":
                require(view.active.get(request["identity"]) == request["old"]
                        and view.roles.get(request["identity"]) in {"producer", "custodian", "witness"}
                        and not any(row["step"] == "DECLARED" and row["identity"] == request["identity"]
                                    and row["old"] == request["old"] for row in records), "TRUST_RECOVERY_REQUIRED")
            elif step == "REVOKED":
                head = self.registry._change(db, {"action": "revoke", **declaration}, head)
            elif step == "APPROVED":
                self._approve(incident, policy, request, declaration, view)
            else:
                details = events["APPROVED"]["evidence"]
                self._approve(incident, policy, details, declaration, view)
                require(events["APPROVED"]["registry_after"] == head
                        and events["APPROVED"]["witness"] == policy["witness"], "TRUST_RECOVERY_REQUIRED")
                head = self.registry._change(db, {**details["replacement"], "approval": details["registry_approval"]},
                                             head)
            record = {
                "version": 1, "sequence": len(records) + 1, "previous": previous, "incident": incident, "step": step,
                "identity": declaration["identity"], "old": declaration["old"], "reason": declaration["reason"],
                "new": details.get("replacement", {}).get("key"), "request": commitment, "evidence": details,
                "approver": digest(self.registry.recovery) if step in {"APPROVED", "RECOVERED"} else None,
                "registry_before": view.head, "registry_after": head, "witness": policy["witness"],
                "timestamp": self.clock().isoformat(), "continuity": "VERIFIED",
            }
            event = self._seal_incident(record)
            self._insert(db, record, event)
        return record

    @staticmethod
    def _insert(db, record, event):
        db.execute("INSERT INTO incidents VALUES (?,?,?,?)",
                   (record["sequence"], record["incident"], record["step"], canonical(event)))
