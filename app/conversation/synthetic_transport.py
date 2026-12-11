"""Local synthetic text transport. No provider client, route, or ledger dependency."""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol


MAX_BODY_BYTES = 8192
MAX_TEXT = 500
MAX_AGE_SECONDS = 86400
MAX_FUTURE_SECONDS = 60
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


@dataclass(frozen=True)
class TransportResult:
    status: Status
    review: ReviewEnvelope | None = None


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

    def _opaque(self, purpose, *parts):
        data = json.dumps([purpose, *parts], separators=(",", ":")).encode()
        return hmac.digest(self._key, data, "sha256").hex()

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
                    return self._conflict()
                return TransportResult(Status(delivery[2]))
            message = db.execute(
                "SELECT fingerprint, outcome FROM deliveries WHERE message_key = ? LIMIT 1",
                (message_key,),
            ).fetchone()
            if message and message[0] != fingerprint:
                return self._conflict()
            if message:
                outcome = Status(message[1])
            elif not now - MAX_AGE_SECONDS <= event.timestamp <= now + MAX_FUTURE_SECONDS:
                return TransportResult(Status.INVALID)
            else:
                outcome = Status.ACCEPTED if admit(channel, actor, now) else Status.RATE_LIMITED
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?)",
                       (delivery_key, message_key, fingerprint, outcome.value))
        if message or outcome != Status.ACCEPTED:
            return TransportResult(outcome)
        # This review object has no draft, posting, or provider-send capability.
        review = ReviewEnvelope(channel, actor.actor_id, delivery_id, event.message_id,
                                event.timestamp, event.text, message_key)
        return TransportResult(outcome, review)

    @staticmethod
    def _conflict():
        log.warning("synthetic_transport_delivery_conflict")
        return TransportResult(Status.CONFLICT)


class SyntheticTextTransport:
    def __init__(self, *, channel: Channel, authenticate: AuthenticityCheck, decode: TextDecoder,
                 lookup: ActorLookup, admit: AdmissionCheck, inbox: SyntheticInbox):
        self._channel = channel
        self._authenticate = authenticate
        self._decode = decode
        self._lookup = lookup
        self._admit = admit
        self._inbox = inbox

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
            candidates = self._lookup(self._channel, event.sender_id)
            if len(candidates) != 1:
                return TransportResult(Status.UNAUTHORIZED)
            actor = candidates[0]
            if (not _identifier(actor.actor_id) or not actor.active or not actor.business_active
                    or not actor.consented or not actor.linked_at <= now < actor.expires_at
                    or event.timestamp <= actor.linked_at
                    or (actor.organization_id, actor.branch_id) !=
                    (self._channel.organization_id, self._channel.branch_id)):
                return TransportResult(Status.UNAUTHORIZED)
            return self._inbox.record(self._channel, delivery_id, event, actor, raw, now, self._admit)
        except (OSError, sqlite3.Error):
            log.warning("synthetic_transport_processing_failure")
            return TransportResult(Status.FAILED)
