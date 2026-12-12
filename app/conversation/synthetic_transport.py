"""Local synthetic text transport. No provider client, route, or ledger dependency."""

import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol


MAX_BODY_BYTES = 8192
MAX_TEXT = 500
MAX_AGE_SECONDS = 86400
MAX_FUTURE_SECONDS = 60
LEASE_SECONDS = 30
MAX_ATTEMPTS = 3
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_INBOX_ID = 0x4B4C4454
log = logging.getLogger(__name__)


class Status(StrEnum):
    ACCEPTED = "transport_received"
    INVALID = "invalid_message"
    UNAUTHENTICATED = "invalid_authenticity"
    UNSUPPORTED = "unsupported_event"
    UNAUTHORIZED = "unauthorized_actor"
    RATE_LIMITED = "rate_limited"
    FAILED = "processing_failed"
    CONFLICT = "delivery_quarantined"


class ReviewState(StrEnum):
    READY = "ready"
    CLAIMED = "claimed"
    RETRYABLE = "retryable"
    ACKNOWLEDGED = "acknowledged"
    QUARANTINED = "quarantined"
    UNRESOLVED = "unresolved"
    REVOKED = "revoked"
    EXPIRED = "expired"


class InvalidEnvelope(ValueError):
    def __init__(self, status=Status.INVALID):
        self.status = status
        super().__init__(status.value)


@dataclass(frozen=True)
class Channel:
    provider: str
    account_id: str
    receiver_id: str
    organization_id: str
    branch_id: str


@dataclass(frozen=True)
class LinkedActor:
    actor_id: str
    organization_id: str
    branch_id: str
    linked_at: int
    expires_at: int
    active: bool
    business_active: bool
    consented: bool


class ActorLookup(Protocol):
    def __call__(self, channel: Channel, sender_id: str) -> tuple[LinkedActor, ...]:
        """Read current candidates, including ambiguous bindings, without writing."""


class AdmissionCheck(Protocol):
    def __call__(self, channel: Channel, actor: LinkedActor, now: int) -> bool:
        """Decide synthetic rate admission. Must be local and free of side effects."""


@dataclass(frozen=True)
class IncomingText:
    message_id: str
    sender_id: str
    timestamp: int
    text: str


class TextDecoder(Protocol):
    def __call__(self, channel: Channel, raw: bytes) -> IncomingText:
        """Decode an already authenticated event or raise InvalidEnvelope."""


class AuthenticityCheck(Protocol):
    def __call__(self, raw: bytes, signature: str | None) -> bool:
        """Verify the exact bytes with the verifier configured for this channel."""


@dataclass(frozen=True)
class ReviewEnvelope:
    channel: Channel
    actor_id: str
    delivery_id: str
    message_id: str
    timestamp: int
    text: str
    correlation_id: str
    linked_at: int


@dataclass(frozen=True)
class TransportResult:
    status: Status
    review_id: str | None = None


@dataclass(frozen=True)
class Claim:
    review_id: str
    token: str = field(repr=False)
    expires_at: int


def hmac_authenticity(secret: bytes) -> AuthenticityCheck:
    """Verifier for the synthetic sha256=<hex> signature fixture."""
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Synthetic key must contain at least 32 bytes")

    def verify(raw, signature):
        if not isinstance(signature, str) or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
            return False
        expected = hmac.digest(secret, raw, "sha256")
        return hmac.compare_digest(expected, bytes.fromhex(signature[7:]))

    return verify


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidEnvelope()
    return result


def _reject_constant(_value):
    raise InvalidEnvelope()


def _fields(value, *keys):
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise InvalidEnvelope()
    return value


def _single(value):
    if not isinstance(value, list) or len(value) != 1:
        raise InvalidEnvelope(Status.UNSUPPORTED)
    return value[0]


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def decode_whatsapp_fixture(channel: Channel, raw: bytes) -> IncomingText:
    """Read the single-message WhatsApp-shaped synthetic subset."""
    try:
        event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise InvalidEnvelope() from None
    event = _fields(event, "object", "entry")
    if event["object"] != "whatsapp_business_account":
        raise InvalidEnvelope(Status.UNSUPPORTED)
    entry = _fields(_single(event["entry"]), "id", "changes")
    change = _fields(_single(entry["changes"]), "field", "value")
    if change["field"] != "messages":
        raise InvalidEnvelope(Status.UNSUPPORTED)
    value = change["value"]
    if isinstance(value, dict) and "statuses" in value:
        raise InvalidEnvelope(Status.UNSUPPORTED)
    value = _fields(value, "messaging_product", "metadata", "messages")
    metadata = _fields(value["metadata"], "phone_number_id")
    if value["messaging_product"] != "whatsapp":
        raise InvalidEnvelope(Status.UNSUPPORTED)
    if entry["id"] != channel.account_id or metadata["phone_number_id"] != channel.receiver_id:
        raise InvalidEnvelope(Status.UNAUTHORIZED)
    message = _single(value["messages"])
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise InvalidEnvelope()
    if message["type"] != "text":
        raise InvalidEnvelope(Status.UNSUPPORTED)
    message = _fields(message, "id", "from", "timestamp", "type", "text")
    timestamp = message["timestamp"]
    text = _fields(message["text"], "body")["body"]
    if (not _identifier(message["id"]) or not _identifier(message["from"])
            or not isinstance(timestamp, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", timestamp)
            or not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text)):
        raise InvalidEnvelope()
    text = unicodedata.normalize("NFC", text.strip())
    if not 1 <= len(text) <= MAX_TEXT:
        raise InvalidEnvelope()
    return IncomingText(message["id"], message["from"], int(timestamp), text)


class SyntheticInbox:
    """Separate SQLite fixture storing only keyed replay metadata and safe outcomes."""

    def __init__(self, path: Path, key: bytes):
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("Inbox key must contain at least 32 bytes")
        self._path = path
        self._key = key
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            application_id = db.execute("PRAGMA application_id").fetchone()[0]
            if application_id != _INBOX_ID:
                if application_id or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise ValueError("Inbox requires a dedicated synthetic database")
                db.execute(f"PRAGMA application_id = {_INBOX_ID}")
                db.execute("""CREATE TABLE deliveries (
                    delivery_key TEXT PRIMARY KEY,
                    message_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    outcome TEXT NOT NULL
                )""")
                db.execute("CREATE INDEX messages ON deliveries(message_key)")
                db.execute("CREATE TABLE inbox_identity (key_pin TEXT NOT NULL)")
                db.execute("INSERT INTO inbox_identity VALUES (?)", (self._opaque("inbox-key"),))
            pin = db.execute("SELECT key_pin FROM inbox_identity").fetchone()
            if pin is None or not hmac.compare_digest(pin[0], self._opaque("inbox-key")):
                raise ValueError("Synthetic inbox key does not match")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._migrate(db)
            elif version != 1:
                raise ValueError("Unsupported synthetic inbox version")

    @staticmethod
    def _migrate(db):
        db.execute("""CREATE TABLE reviews (
            review_id TEXT PRIMARY KEY,
            scope_key TEXT,
            state TEXT NOT NULL,
            payload TEXT,
            payload_tag TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            lease_until INTEGER,
            token_hash TEXT,
            delivered INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("CREATE INDEX review_queue ON reviews(scope_key, state)")
        db.execute("""INSERT INTO reviews(review_id, state)
                      SELECT DISTINCT message_key, ? FROM deliveries WHERE outcome = ?""",
                   (ReviewState.UNRESOLVED, Status.ACCEPTED))
        db.execute("PRAGMA user_version = 1")

    def _opaque(self, purpose, *parts):
        data = json.dumps([purpose, *parts], separators=(",", ":")).encode()
        return hmac.digest(self._key, data, "sha256").hex()

    def _scope(self, channel):
        return self._opaque("review-scope", channel.provider, channel.account_id, channel.receiver_id,
                            channel.organization_id, channel.branch_id)

    def _receipt(self, db, channel, message_key, outcome):
        if outcome == Status.ACCEPTED:
            # An authenticated exact replay can scope a legacy marker, without restoring its text.
            db.execute("UPDATE reviews SET scope_key = ? WHERE review_id = ? AND scope_key IS NULL",
                       (self._scope(channel), message_key))
            return TransportResult(outcome, message_key)
        return TransportResult(outcome)

    def record(self, channel, delivery_id, event, actor, raw, now, admit):
        scope = (channel.provider, channel.account_id, channel.receiver_id)
        delivery_key = self._opaque("delivery", *scope, delivery_id)
        message_key = self._opaque("message", *scope, event.message_id)
        fingerprint = self._opaque("payload", hashlib.sha256(raw).hexdigest(),
                                   actor.actor_id, actor.organization_id, actor.branch_id)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            delivery = db.execute(
                "SELECT message_key, fingerprint, outcome FROM deliveries WHERE delivery_key = ?",
                (delivery_key,),
            ).fetchone()
            if delivery:
                if delivery[:2] != (message_key, fingerprint):
                    return self._conflict(db, channel, delivery[0], message_key)
                return self._receipt(db, channel, message_key, Status(delivery[2]))
            message = db.execute(
                "SELECT fingerprint, outcome FROM deliveries WHERE message_key = ? LIMIT 1",
                (message_key,),
            ).fetchone()
            if message and message[0] != fingerprint:
                return self._conflict(db, channel, message_key)
            if message:
                outcome = Status(message[1])
            elif not now - MAX_AGE_SECONDS <= event.timestamp <= now + MAX_FUTURE_SECONDS:
                return TransportResult(Status.INVALID)
            else:
                outcome = Status.ACCEPTED if admit(channel, actor, now) else Status.RATE_LIMITED
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?)",
                       (delivery_key, message_key, fingerprint, outcome.value))
            if not message and outcome == Status.ACCEPTED:
                data = dict(sender_id=event.sender_id, actor_id=actor.actor_id, linked_at=actor.linked_at,
                            delivery_id=delivery_id, message_id=event.message_id, timestamp=event.timestamp,
                            text=event.text)
                scope = self._scope(channel)
                payload = json.dumps(data)
                tag = self._opaque("review-payload", scope, message_key, payload)
                db.execute("""INSERT INTO reviews(review_id, scope_key, state, payload, payload_tag)
                              VALUES (?, ?, ?, ?, ?)""",
                           (message_key, scope, ReviewState.READY, payload, tag))
            return self._receipt(db, channel, message_key, outcome)

    @staticmethod
    def _terminal(db, review_id, state):
        db.execute("""UPDATE reviews SET state = ?, payload = NULL, payload_tag = NULL, token_hash = NULL,
                      lease_until = NULL, delivered = 0 WHERE review_id = ?""", (state, review_id))

    def _conflict(self, db, channel, *review_ids):
        scope = self._scope(channel)
        for review_id in set(review_ids):
            row = db.execute("SELECT state FROM reviews WHERE review_id = ? AND scope_key = ?",
                             (review_id, scope)).fetchone()
            if row and row[0] in (ReviewState.READY, ReviewState.CLAIMED, ReviewState.RETRYABLE):
                self._terminal(db, review_id, ReviewState.QUARANTINED)
        log.warning("synthetic_transport_delivery_conflict")
        return TransportResult(Status.CONFLICT)

    def _check_review(self, db, scope, review_id, payload, tag, now, authorize):
        if (not isinstance(payload, str) or not isinstance(tag, str)
                or not hmac.compare_digest(tag, self._opaque("review-payload", scope, review_id, payload))):
            self._terminal(db, review_id, ReviewState.UNRESOLVED)
            return None
        data = json.loads(payload)
        if now > data["timestamp"] + MAX_AGE_SECONDS:
            self._terminal(db, review_id, ReviewState.EXPIRED)
            return None
        actor = authorize(data["sender_id"], data["timestamp"])
        if actor is None or (actor.actor_id, actor.linked_at) != (data["actor_id"], data["linked_at"]):
            self._terminal(db, review_id, ReviewState.REVOKED)
            return None
        return data

    def _recover_leases(self, db, scope, now):
        db.execute("""UPDATE reviews SET state = ?, token_hash = NULL, lease_until = NULL, delivered = 0
                      WHERE scope_key = ? AND state = ? AND lease_until <= ? AND attempts < ?""",
                   (ReviewState.RETRYABLE, scope, ReviewState.CLAIMED, now, MAX_ATTEMPTS))
        db.execute("""UPDATE reviews SET state = ?, payload = NULL, payload_tag = NULL, token_hash = NULL,
                      lease_until = NULL, delivered = 0
                      WHERE scope_key = ? AND state = ? AND lease_until <= ? AND attempts >= ?""",
                   (ReviewState.UNRESOLVED, scope, ReviewState.CLAIMED, now, MAX_ATTEMPTS))

    def claim(self, channel, now, authorize):
        scope = self._scope(channel)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._recover_leases(db, scope, now)
            while row := db.execute("""SELECT review_id, payload, payload_tag FROM reviews
                                      WHERE scope_key = ? AND state IN (?, ?) ORDER BY rowid LIMIT 1""",
                                   (scope, ReviewState.READY, ReviewState.RETRYABLE)).fetchone():
                review_id, payload, tag = row
                if self._check_review(db, scope, review_id, payload, tag, now, authorize) is None:
                    continue
                token = secrets.token_hex(32)
                expires = now + LEASE_SECONDS
                db.execute("""UPDATE reviews SET state = ?, token_hash = ?, lease_until = ?,
                              attempts = attempts + 1 WHERE review_id = ?""",
                           (ReviewState.CLAIMED, self._opaque("lease", review_id, token), expires, review_id))
                return Claim(review_id, token, expires)
        return None

    def use_claim(self, channel, claim, now, authorize, *, acknowledge):
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            scope = self._scope(channel)
            row = db.execute("""SELECT payload, token_hash, lease_until, delivered, payload_tag FROM reviews
                                WHERE review_id = ? AND scope_key = ? AND state = ?""",
                             (claim.review_id, scope, ReviewState.CLAIMED)).fetchone()
            if not row or now >= row[2] or not hmac.compare_digest(
                row[1], self._opaque("lease", claim.review_id, claim.token)
            ):
                return None
            data = self._check_review(db, scope, claim.review_id, row[0], row[4], now, authorize)
            if data is None:
                return None
            if acknowledge:
                if not row[3]:
                    return None
                self._terminal(db, claim.review_id, ReviewState.ACKNOWLEDGED)
                return True
            db.execute("UPDATE reviews SET delivered = 1 WHERE review_id = ?", (claim.review_id,))
            return ReviewEnvelope(channel, data["actor_id"], data["delivery_id"], data["message_id"],
                                  data["timestamp"], data["text"], claim.review_id, data["linked_at"])

    def state(self, channel, review_id, now):
        scope = self._scope(channel)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._recover_leases(db, scope, now)
            row = db.execute("SELECT state FROM reviews WHERE review_id = ? AND scope_key = ?",
                             (review_id, scope)).fetchone()
            return ReviewState(row[0]) if row else None


class SyntheticTextTransport:
    def __init__(self, *, channel: Channel, authenticate: AuthenticityCheck, decode: TextDecoder,
                 lookup: ActorLookup, admit: AdmissionCheck, inbox: SyntheticInbox):
        self._channel = channel
        self._authenticate = authenticate
        self._decode = decode
        self._lookup = lookup
        self._admit = admit
        self._inbox = inbox

    def _authorized_actor(self, sender_id, timestamp, now):
        candidates = self._lookup(self._channel, sender_id)
        if len(candidates) != 1:
            return None
        actor = candidates[0]
        if (not _identifier(actor.actor_id) or not actor.active or not actor.business_active
                or not actor.consented or not actor.linked_at <= now < actor.expires_at
                or timestamp <= actor.linked_at
                or (actor.organization_id, actor.branch_id) !=
                (self._channel.organization_id, self._channel.branch_id)):
            return None
        return actor

    def claim(self, *, now: int) -> Claim | None:
        return self._inbox.claim(self._channel, now,
                                 lambda sender, timestamp: self._authorized_actor(sender, timestamp, now))

    def deliver(self, claim: Claim, *, now: int) -> ReviewEnvelope | None:
        return self._inbox.use_claim(self._channel, claim, now,
                                     lambda sender, timestamp: self._authorized_actor(sender, timestamp, now),
                                     acknowledge=False)

    def acknowledge(self, claim: Claim, *, now: int) -> bool:
        return self._inbox.use_claim(
            self._channel, claim, now,
            lambda sender, timestamp: self._authorized_actor(sender, timestamp, now),
            acknowledge=True,
        ) is True

    def review_state(self, review_id: str, *, now: int) -> ReviewState | None:
        return self._inbox.state(self._channel, review_id, now)

    def receive(self, raw: bytes, signature: str | None, delivery_id: str, *, now: int) -> TransportResult:
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_BODY_BYTES or not _identifier(delivery_id):
            return TransportResult(Status.INVALID)
        if not self._authenticate(raw, signature):
            return TransportResult(Status.UNAUTHENTICATED)
        try:
            event = self._decode(self._channel, raw)
        except InvalidEnvelope as error:
            return TransportResult(error.status)
        try:
            actor = self._authorized_actor(event.sender_id, event.timestamp, now)
            if actor is None:
                return TransportResult(Status.UNAUTHORIZED)
            return self._inbox.record(self._channel, delivery_id, event, actor, raw, now, self._admit)
        except (OSError, sqlite3.Error):
            log.warning("synthetic_transport_processing_failure")
            return TransportResult(Status.FAILED)
