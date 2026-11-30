"""Test-only signed checkpoint authority with a separately held latest witness."""

import hashlib
import hmac
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4

from tests.admission_crypto import SPKI_ED25519, canonical, openssl, sha, sign, verify_signature


DOMAIN = b"KudiLedger synthetic custody checkpoint v1\x00"
GENESIS = "0" * 64
VERSION = 1
AUTHORITY = "synthetic-independent-custody"
KEY_ID = "synthetic-custody-ed25519"
FIELDS = {"version", "evidence_version", "journal_id", "authority", "key_id", "algorithm",
          "sequence", "head", "prior_sequence", "prior_head", "previous_receipt", "batch_id",
          "case_commitment", "approval_commitment", "operation_commitment", "evidence_commitment", "state", "issued_at"}
TRANSITIONS = {
    "CONSUMED": {"RESTORING"},
    "RESTORING": {"PUBLISHED", "FAILED", "OUTCOME_UNKNOWN"},
    "PUBLISHED": {"ADMITTED", "FAILED", "OUTCOME_UNKNOWN"},
}


class CustodyRejected(ValueError):
    pass


@dataclass(frozen=True)
class CustodyTrust:
    journal_id: str
    public_der: bytes
    key_id: str = KEY_ID
    revoked: bool = False


def _valid_hex(value, length=64):
    return type(value) is str and len(value) == length and all(ch in "0123456789abcdef" for ch in value)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise CustodyRejected("invalid_custody_encoding")
    return dict(pairs)


@lru_cache(maxsize=256)
def _signature_valid(public_der, message, signature):
    return verify_signature(public_der, message, signature)


def verify_receipt(wire, trust):
    try:
        if type(wire) is not bytes or len(wire) > 8192:
            raise ValueError()
        envelope = json.loads(wire.decode("ascii"), object_pairs_hook=_unique)
        if canonical(envelope) != wire or type(envelope) is not dict or set(envelope) != {"statement", "signature"}:
            raise ValueError()
        statement = envelope["statement"]
        if type(statement) is not dict or set(statement) != FIELDS or not _valid_hex(envelope["signature"], 128):
            raise ValueError()
        for name in ("version", "evidence_version", "sequence", "prior_sequence", "issued_at"):
            if type(statement[name]) is not int or not 0 <= statement[name] < 2**63:
                raise ValueError()
        if (not statement["issued_at"] or str(UUID(statement["batch_id"])) != statement["batch_id"]
                or statement["state"] not in ("GENESIS", "CONSUMED", "RESTORING", "PUBLISHED",
                                              "ADMITTED", "FAILED", "OUTCOME_UNKNOWN")):
            raise ValueError()
        if any(not _valid_hex(statement[name]) for name in ("head", "prior_head", "previous_receipt",
                                                            "case_commitment", "approval_commitment",
                                                            "operation_commitment", "evidence_commitment")):
            raise ValueError()
    except (ValueError, TypeError, AttributeError, RecursionError):
        raise CustodyRejected("invalid_custody_encoding") from None
    if (trust.revoked or statement["key_id"] != trust.key_id or statement["authority"] != AUTHORITY
            or type(trust.public_der) is not bytes or len(trust.public_der) != len(SPKI_ED25519) + 32
            or not trust.public_der.startswith(SPKI_ED25519)):
        raise CustodyRejected("untrusted_custody_key")
    if statement["algorithm"] != "Ed25519" or statement["version"] != VERSION or statement["evidence_version"] != 1:
        raise CustodyRejected("unsupported_custody_format")
    if statement["journal_id"] != trust.journal_id:
        raise CustodyRejected("custody_journal_mismatch")
    if not _signature_valid(trust.public_der, DOMAIN + canonical(statement), bytes.fromhex(envelope["signature"])):
        raise CustodyRejected("invalid_custody_signature")
    return statement


def _next(previous, statement, consumed, batch_ids, operation_states):
    if statement["batch_id"] in batch_ids:
        raise CustodyRejected("custody_batch_reused")
    batch_ids.add(statement["batch_id"])
    state = statement["state"]
    commitments = tuple(statement[name] for name in ("case_commitment", "approval_commitment", "operation_commitment", "evidence_commitment"))
    if previous is None:
        if state != "GENESIS" or any(statement[name] != GENESIS for name in (
            "head", "prior_head", "previous_receipt", "case_commitment", "approval_commitment", "operation_commitment", "evidence_commitment",
        )) or statement["sequence"] != 0 or statement["prior_sequence"] != 0:
            raise CustodyRejected("invalid_custody_genesis")
        return
    last, receipt_digest = previous
    if (statement["prior_sequence"] != last["sequence"] or statement["prior_head"] != last["head"]
            or statement["previous_receipt"] != receipt_digest
            or statement["sequence"] != last["sequence"] + (2 if state == "CONSUMED" else 1)
            or statement["head"] == last["head"] or statement["issued_at"] < last["issued_at"]):
        raise CustodyRejected("custody_history_conflict")
    if state == "CONSUMED":
        if any(value in items for value, items in zip(commitments, consumed)):
            raise CustodyRejected("custody_identity_consumed")
        for value, items in zip(commitments, consumed):
            items.add(value)
    elif state not in TRANSITIONS.get(operation_states.get(commitments), ()):
        raise CustodyRejected("custody_illegal_transition")
    operation_states[commitments] = state


def verify_history(receipts, trust, trusted_latest):
    """Receipts come from storage. The expected latest digest comes from the separate witness."""
    previous, statements = None, []
    consumed, batches, states = (set(), set(), set()), set(), {}
    for wire in receipts:
        statement = verify_receipt(wire, trust)
        _next(previous, statement, consumed, batches, states)
        previous = statement, sha(json.loads(wire))
        statements.append(statement)
    if previous is None:
        raise CustodyRejected("missing_custody_history")
    latest = previous[0]["sequence"], previous[0]["head"], previous[1]
    if trusted_latest is None:
        raise CustodyRejected("missing_custody_witness")
    if list(latest) != trusted_latest:
        if latest[0] < trusted_latest[0]:
            raise CustodyRejected("custody_behind_witness")
        raise CustodyRejected("custody_witness_conflict")
    return statements


class CustodyAuthority:
    """The executor gets an advancement interface; provisioning is fixture-only."""

    def __init__(self, root, trust):
        self.root = Path(root).resolve(strict=True)
        self.trust = trust
        self.database = self.root / "authority" / "receipts.sqlite"
        self.witness = self.root / "witness" / "latest.json"

    @classmethod
    def _initialize(cls, root, journal_id):
        (root / "authority").mkdir(mode=0o700)
        (root / "witness").mkdir(mode=0o700)
        private = root / "authority" / "signing.pem"
        if openssl("genpkey", "-algorithm", "ED25519", "-out", private).returncode:
            raise CustodyRejected("custody_key_generation_failed")
        public = openssl("pkey", "-in", private, "-pubout", "-outform", "DER")
        if public.returncode:
            raise CustodyRejected("custody_key_generation_failed")
        (root / "request-auth.bin").write_bytes(os.urandom(32))
        result = cls(root, CustodyTrust(journal_id, public.stdout))
        with result.database.open("xb"):
            pass
        with result._connect() as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript("""PRAGMA user_version=1;
                CREATE TABLE receipts (
                    sequence INTEGER PRIMARY KEY CHECK(sequence>=0), wire BLOB NOT NULL UNIQUE
                ) STRICT;
                CREATE TRIGGER receipts_no_update BEFORE UPDATE ON receipts
                BEGIN SELECT RAISE(ABORT, 'Append only'); END;
                CREATE TRIGGER receipts_no_delete BEFORE DELETE ON receipts
                BEGIN SELECT RAISE(ABORT, 'Append only'); END;""")
            db.execute("BEGIN IMMEDIATE")
            genesis = result._statement(0, GENESIS, 0, GENESIS, GENESIS, (GENESIS,) * 4, "GENESIS")
            result._accept(db, genesis, [])
        return result

    def _connect(self, *, readonly=False):
        from tests.durable_admission_journal import _connect

        for path in (self.database, self.witness) if readonly else (self.database,):
            if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_nlink != 1:
                raise CustodyRejected("custody_storage_unavailable")
        return _connect(self.database, readonly=readonly)

    def _statement(self, sequence, head, prior_sequence, prior_head, previous_receipt, commitments, state,
                   *, issued_at=None):
        return dict(version=VERSION, evidence_version=1, journal_id=self.trust.journal_id,
                    authority=AUTHORITY, key_id=KEY_ID, algorithm="Ed25519", sequence=sequence, head=head,
                    prior_sequence=prior_sequence, prior_head=prior_head, previous_receipt=previous_receipt,
                    batch_id=str(uuid4()), case_commitment=commitments[0], approval_commitment=commitments[1],
                    operation_commitment=commitments[2], evidence_commitment=commitments[3], state=state, issued_at=issued_at or int(time.time()))

    def _material(self, db):
        if db.execute("PRAGMA user_version").fetchone() != (VERSION,):
            raise CustodyRejected("unsupported_custody_format")
        receipts = [row[0] for row in db.execute("SELECT wire FROM receipts ORDER BY sequence")]
        if not self.witness.is_file() or self.witness.is_symlink() or self.witness.resolve() != self.witness:
            raise CustodyRejected("missing_custody_witness")
        witness = json.loads(self.witness.read_bytes())
        if (type(witness) is not list or len(witness) != 3 or type(witness[0]) is not int
                or not _valid_hex(witness[1]) or not _valid_hex(witness[2])):
            raise CustodyRejected("invalid_custody_witness")
        return receipts, witness

    def _read(self, db):
        receipts, witness = self._material(db)
        return receipts, witness, verify_history(receipts, self.trust, witness)

    def _accept(self, db, statement, receipts):
        private = self.root / "authority" / "signing.pem"
        signature = sign(private, DOMAIN + canonical(statement))
        envelope = {"statement": statement, "signature": signature.hex()}
        wire = canonical(envelope)
        witness = [statement["sequence"], statement["head"], sha(envelope)]
        verify_history([*receipts, wire], self.trust, witness)
        db.execute("INSERT INTO receipts VALUES (?, ?)", (statement["sequence"], wire))
        # The witness advances first. Failure between these commits retains a fail-closed gap.
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.witness.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(canonical(witness))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.witness)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def history(self):
        with self._connect(readonly=True) as db:
            db.execute("BEGIN")
            return self._read(db)

    def advance(self, prior, new, case, events, *, request_mac):
        """Verify the offered event suffix and accept an authenticated monotonic receipt."""
        try:
            expected_mac = request_auth(self.root, prior, new, case, events)
            if not isinstance(request_mac, str) or not hmac.compare_digest(request_mac, expected_mac):
                raise CustodyRejected("unauthenticated_custody_request")
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                receipts, witness, accepted = self._read(db)
                registered = self.trust.journal_id
                if prior != [registered, 1, *witness[:2]] or new[:2] != prior[:2]:
                    raise CustodyRejected("custody_history_conflict")
                previous = prior[3]
                for sequence, row in enumerate(events, prior[2] + 1):
                    if (row[0] != sequence or row[1] != case[0] or row[6] != previous
                            or sha([1, registered, case, row[:-1]]) != row[7]):
                        raise CustodyRejected("invalid_custody_request")
                    previous = row[7]
                states = [row[2] for row in events]
                if (not events or new[2:] != [prior[2] + len(events), previous]
                        or (states != ["PREPARED", "CONSUMED"] and
                            (len(states) != 1 or states[0] in {"PREPARED", "CONSUMED", "GENESIS"}))):
                    raise CustodyRejected("invalid_custody_request")
                statement = self._statement(new[2], new[3], prior[2], prior[3], witness[2],
                                            (*map(sha, case[:3]), sha(case[3])), states[-1],
                                            issued_at=max(accepted[-1]["issued_at"], int(time.time())))
                self._accept(db, statement, receipts)
                return statement
        except (OSError, sqlite3.Error):
            raise CustodyRejected("custody_storage_unavailable") from None

    def export(self):
        receipts, witness, statements = self.history()
        return {"journal_id": self.trust.journal_id, "custody_event_range": [0, statements[-1]["sequence"]],
                "verification_key_sha256": hashlib.sha256(self.trust.public_der).hexdigest(),
                "latest_witness": witness, "receipts": [wire.decode("ascii") for wire in receipts],
                "verification": "verified"}


def request_auth(root, prior, new, case, events):
    key = (root / "request-auth.bin").read_bytes()
    if len(key) != 32:
        raise CustodyRejected("invalid_request_credential")
    return hmac.new(key, b"KudiLedger synthetic custody request v1\x00" +
                    canonical([prior, new, case, events]), "sha256").hexdigest()
