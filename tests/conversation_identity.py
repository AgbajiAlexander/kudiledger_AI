"""Synthetic root-managed identities. The verification path needs only public keys."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

from tests.admission_crypto import SPKI_ED25519, canonical, sha, sign, verify_signature


ZERO = "0" * 64
MAX_DOCUMENT = 1_048_576
ROOT = b"KLD conversation identity registry v1\0"
RECOVERY = b"KLD conversation independent recovery v1\0"
ARTIFACT = b"KLD conversation managed operation v1\0"
PERMISSIONS = {
    "producer": frozenset({"propose"}),
    "custodian": frozenset({"accept"}),
    "witness": frozenset({"witness"}),
    "case": frozenset({"grant", "export"}),
    "reviewer": frozenset({"acknowledge"}),
}


class VerificationError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise VerificationError(code)


def parse(raw):
    def unique(items):
        result = dict(items)
        require(len(result) == len(items), "EVIDENCE_TAMPERED")
        return result

    require(type(raw) is bytes and len(raw) <= MAX_DOCUMENT, "EVIDENCE_TAMPERED")
    try:
        value = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
        require(type(value) is dict and canonical(value) == raw, "EVIDENCE_TAMPERED")
        return value
    except (ValueError, TypeError, RecursionError, UnicodeError) as error:
        raise VerificationError("EVIDENCE_TAMPERED") from error


def raw_hex(value, size, code="EVIDENCE_TAMPERED"):
    require(type(value) is str and len(value) == size * 2, code)
    try:
        result = bytes.fromhex(value)
    except ValueError as error:
        raise VerificationError(code) from error
    require(len(result) == size and result.hex() == value, code)
    return result


def public_key(value):
    key = raw_hex(value, len(SPKI_ED25519) + 32, "UNTRUSTED_SIGNER")
    require(key.startswith(SPKI_ED25519), "UNTRUSTED_SIGNER")
    return key


def key_id(role, public):
    return role + ":" + hashlib.sha256(public).hexdigest()


def wire(private, domain, body):
    return {"body": body, "signature": sign(private, domain + canonical(body)).hex()}


@lru_cache(maxsize=1024)
def valid_signature(key, message, signature):
    return verify_signature(key, message, signature)


def checked_wire(item, key, domain):
    require(type(item) is dict and set(item) == {"body", "signature"} and type(item["body"]) is dict,
            "EVIDENCE_TAMPERED")
    require(valid_signature(key, domain + canonical(item["body"]),
                             raw_hex(item["signature"], 64, "SIGNATURE_INVALID")), "SIGNATURE_INVALID")
    return item["body"]


class RegistryView:
    def __init__(self, records, root, recovery, expected, *, epochs=()):
        require(type(records) is list and len(records) <= 128, "TRUST_CHAIN_INCOMPLETE")
        self.keys, self.active, self.roles, self.fingerprints = {}, {}, {}, {root, recovery}
        self.epochs = tuple(epochs)
        self.fingerprints.update(replacement for _, replacement in self.epochs)
        self.root = root
        self.heads = [ZERO]
        self.sequence = 0
        for item in records:
            event = checked_wire(item, self.root_at(self.sequence + 1), ROOT)
            require(set(event) == {"version", "sequence", "previous", "change"} and event["version"] == 1
                    and event["sequence"] == self.sequence + 1 and event["previous"] == self.heads[-1],
                    "TRUST_CHAIN_INCOMPLETE")
            self.sequence += 1
            self._apply(event["change"], event["previous"], recovery)
            self.heads.append(sha(item))
        require(self.heads[-1] == expected, "TRUST_CHAIN_INCOMPLETE")

    def root_at(self, sequence):
        root = self.root
        for boundary, replacement in self.epochs:
            if boundary > sequence:
                break
            root = replacement
        return root

    @property
    def head(self):
        return self.heads[-1]

    def _apply(self, change, previous, recovery):
        action = change["action"]
        require(action in {"enroll", "rotate", "revoke", "recover", "tick"}, "TRUST_CHAIN_INCOMPLETE")
        if action == "tick":
            require(set(change) == {"action"}, "TRUST_CHAIN_INCOMPLETE")
            return
        identity = change["identity"]
        require(type(identity) is str and 0 < len(identity) <= 100, "TRUST_CHAIN_INCOMPLETE")
        required = {"action", "identity"} | ({"old"} if action != "enroll" else set())
        if action == "revoke":
            required |= {"reason"}
        else:
            required |= {"role", "expires", "key", "public"}
        if action == "recover":
            required |= {"approval"}
        require(set(change) == required, "TRUST_CHAIN_INCOMPLETE")
        old = self.active.get(identity)
        if action == "enroll":
            require(identity not in self.roles, "TRUST_CHAIN_INCOMPLETE")
        else:
            require(old is not None and old == change["old"], "TRUST_CHAIN_INCOMPLETE")
            if action == "rotate":
                self.key_at(old, self.sequence - 1, next(iter(PERMISSIONS[self.roles[identity]])))
            if action == "revoke":
                require(change["reason"] in {"compromise", "authorization_removed"}, "TRUST_CHAIN_INCOMPLETE")
            if action == "recover":
                expected = {k: v for k, v in change.items() if k != "approval"}
                approval = {"previous": previous, "sequence": self.sequence, "change": expected}
                require(checked_wire(change["approval"], recovery, RECOVERY) == approval, "TRUST_RECOVERY_REQUIRED")
                require(self.keys[old]["reason"] != "authorization_removed", "TRUST_RECOVERY_REQUIRED")
            if "end" not in self.keys[old] or action == "revoke":
                self.keys[old]["reason"] = change.get("reason", action)
            self.keys[old]["end"] = min(self.sequence, self.keys[old].get("end", self.sequence))
            if action == "revoke":
                if change["reason"] == "authorization_removed":
                    self.active.pop(identity)
                return
        role, expires = change["role"], change["expires"]
        public = public_key(change["public"])
        kid = key_id(role, public)
        require(role in PERMISSIONS and (identity not in self.roles or self.roles[identity] == role)
                and public not in self.fingerprints and kid == change["key"] and kid not in self.keys
                and (expires is None or type(expires) is int and expires > self.sequence),
                "TRUST_CHAIN_INCOMPLETE")
        self.fingerprints.add(public)
        self.keys[kid] = dict(identity=identity, role=role, public=public, start=self.sequence,
                              expires=expires, reason=None, previous=old)
        self.roles[identity] = role
        self.active[identity] = kid

    def key_at(self, kid, boundary, operation, identity=None):
        record = self.keys.get(kid)
        require(record is not None and operation in PERMISSIONS[record["role"]]
                and (identity is None or record["identity"] == identity), "UNTRUSTED_SIGNER")
        require(record["start"] <= boundary <= self.sequence, "UNTRUSTED_SIGNER")
        require(boundary < record.get("end", self.sequence + 1),
                "KEY_RETIRED" if record["reason"] == "rotate" else "KEY_REVOKED")
        require(record["expires"] is None or boundary < record["expires"], "KEY_EXPIRED")
        return record

    def verify(self, artifact, operation, *, boundary, identity=None):
        require(type(artifact) is dict and type(artifact.get("body")) is dict, "EVIDENCE_TAMPERED")
        body = artifact["body"]
        require(set(body) == {"version", "operation", "key", "sequence", "registry", "payload"}
                and type(body["sequence"]) is int and body["sequence"] == boundary
                and body["registry"] == self.heads[boundary] and body["version"] == 1
                and body["operation"] == operation, "TRUST_CHAIN_INCOMPLETE")
        key = self.key_at(body["key"], boundary, operation, identity)
        return checked_wire(artifact, key["public"], ARTIFACT)["payload"]


def service_sign(private, kid, view, operation, payload, expected):
    require(view.head == expected, "TRUST_CHAIN_INCOMPLETE")
    record = view.key_at(kid, view.sequence, operation)
    result = wire(private, ARTIFACT, {"version": 1, "key": kid, "sequence": view.sequence,
                                    "registry": view.head, "operation": operation, "payload": payload})
    checked_wire(result, record["public"], ARTIFACT)
    return result


class RegistryReader:
    """Public registry handle for independently provisioned service processes."""

    def __init__(self, path, root, recovery, *, epochs=()):
        require(root != recovery, "TRUST_RECOVERY_REQUIRED")
        self.path, self.root, self.recovery = Path(path), root, recovery
        self.epochs = tuple(epochs)

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self.path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"),
                                    uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _records(db):
        records = []
        for sequence, event in db.execute("SELECT sequence,event FROM registry ORDER BY sequence"):
            require(sequence == len(records) + 1, "TRUST_CHAIN_INCOMPLETE")
            records.append(parse(event))
        return records

    @contextmanager
    def snapshot(self, expected):
        with self._db() as db:
            records = self._records(db)
            yield records, RegistryView(records, self.root, self.recovery, expected, epochs=self.epochs)

    def read(self, expected):
        try:
            with self.snapshot(expected) as result:
                return result
        except (OSError, sqlite3.Error) as error:
            raise VerificationError("TRUST_RECOVERY_REQUIRED") from error

class IdentityRegistry(RegistryReader):
    """Root-side append-only registry. The independently pinned head is supplied out of band."""

    def __init__(self, path, root, recovery, private, *, epochs=()):
        super().__init__(path, root, recovery, epochs=epochs)
        self.private = private

    def reader(self):
        return RegistryReader(self.path, self.root, self.recovery, epochs=self.epochs)

    def initialize(self):
        with self.path.open("xb"):
            pass
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE registry(sequence INTEGER PRIMARY KEY, event BLOB NOT NULL) STRICT;
                CREATE TRIGGER registry_no_update BEFORE UPDATE ON registry
                    BEGIN SELECT RAISE(ABORT,'Retained registry'); END;
                CREATE TRIGGER registry_no_delete BEFORE DELETE ON registry
                    BEGIN SELECT RAISE(ABORT,'Retained registry'); END;
                CREATE TRIGGER registry_no_replace BEFORE INSERT ON registry
                    WHEN EXISTS (SELECT 1 FROM registry WHERE sequence=NEW.sequence)
                    BEGIN SELECT RAISE(ABORT,'Retained registry'); END;
            """)

    def change(self, change, expected):
        with self._db(write=True) as db:
            return self._change(db, change, expected)

    def _change(self, db, change, expected):
        records = self._records(db)
        RegistryView(records, self.root, self.recovery, expected, epochs=self.epochs)
        event = wire(self.private, ROOT, {"version": 1, "sequence": len(records) + 1,
                                        "previous": expected, "change": change})
        head = sha(event)
        RegistryView(records + [event], self.root, self.recovery, head, epochs=self.epochs)
        self._insert(db, len(records) + 1, event)
        return head

    @staticmethod
    def _insert(db, sequence, event):
        db.execute("INSERT INTO registry VALUES (?,?)", (sequence, canonical(event)))

    def recover(self, change, expected, approval):
        require(approval is not None, "TRUST_RECOVERY_REQUIRED")
        try:
            return self.change({**change, "action": "recover", "approval": approval}, expected)
        except (KeyError, VerificationError, OSError, sqlite3.Error) as error:
            raise VerificationError("TRUST_RECOVERY_REQUIRED") from error
