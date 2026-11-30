"""Synthetic conversation state. Its default confirmation sink performs no writes."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

from app.conversation.parser import expense_description, parse


class State(str, Enum):
    DETAILS = "awaiting_details"
    CUSTOMER = "awaiting_customer_selection"
    CONFIRMATION = "awaiting_confirmation"
    RESERVED = "confirmation_reserved"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    UNKNOWN = "outcome_unknown"
    EXPIRED = "expired"


class DispatchOutcome(Enum):
    ACKNOWLEDGED = "synthetic_acknowledged"
    UNKNOWN = "unknown"
    REJECTED = "rejected_before_dispatch"


class MessageConflict(ValueError):
    pass


@dataclass(frozen=True)
class Route:
    account_id: str
    sender_id: str
    actor_id: str
    organization_id: str
    branch_id: str
    conversation_id: str


@dataclass(frozen=True)
class Envelope:
    route: Route
    message_id: str
    text: str
    received_at: datetime


@dataclass(frozen=True)
class Draft:
    version: int
    id: str
    route: Route
    message_id: str
    intent: str
    fields: tuple
    missing: tuple
    state: State
    commitment: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Reply:
    state: State
    text: str
    draft: Draft | None = None
    choices: tuple = ()


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _validate_envelope(envelope):
    limit = 512 if envelope.text.casefold().startswith("description ") else 500
    if (not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", envelope.message_id)
            or len(envelope.text) > limit or envelope.received_at.utcoffset() is None):
        raise ValueError("Invalid synthetic envelope")


def _money(kobo):
    whole, cents = divmod(kobo, 100)
    return f"₦{whole:,}" + (f".{cents:02d}" if cents else "")


def _acknowledge(_draft):
    return DispatchOutcome.ACKNOWLEDGED


class ConversationEngine:
    """Routes and directory are trusted synthetic adapter inputs. No application wiring."""

    def __init__(self, routes, directory=None, *, dispatch=_acknowledge,
                 clock=lambda: datetime.now(timezone.utc), draft_ttl=timedelta(minutes=10)):
        self._routes = dict(routes)
        self._directory = {route: tuple(entries) for route, entries in (directory or {}).items()}
        self._dispatch = dispatch
        self._clock = clock
        self._ttl = draft_ttl
        self._lock = Lock()
        self._messages = {}
        self._drafts = {}
        self._requires_token = set()

    def receive(self, credential, envelope):
        if self._routes.get(credential) != envelope.route or type(envelope.route) is not Route:
            raise PermissionError("Conversation access denied")
        _validate_envelope(envelope)
        digest = _hash([asdict(envelope.route), envelope.text])
        with self._lock:
            previous = self._messages.get(envelope.message_id)
            if previous:
                if previous[0] != digest:
                    raise MessageConflict("Message identity conflicts")
                return previous[1]
            reply = self._handle(envelope, self._clock())
            self._messages[envelope.message_id] = (digest, reply)
            return reply

    def _handle(self, envelope, now):
        route, text = envelope.route, envelope.text.strip()
        current = self._drafts.get(route)
        pending = current and current.state in {State.DETAILS, State.CUSTOMER, State.CONFIRMATION}
        command = text.casefold()
        if current and current.state is State.UNKNOWN:
            return Reply(State.UNKNOWN, "The outcome is uncertain. Check it before starting another request.", current)
        if pending and now >= current.updated_at + self._ttl:
            current = replace(current, state=State.EXPIRED, updated_at=now)
            self._drafts[route] = current
            pending = False
        if command in {"cancel", "no"}:
            if not pending:
                return Reply(State.REJECTED, "There is no active draft to cancel.")
            cancelled = replace(current, state=State.CANCELLED, updated_at=now)
            self._drafts[route] = cancelled
            return Reply(State.CANCELLED, "Draft cancelled.", cancelled)
        if command in {"yes", "confirm"} or command.startswith("confirm "):
            if not pending or current.state is not State.CONFIRMATION:
                state = State.EXPIRED if current and current.state is State.EXPIRED else State.REJECTED
                return Reply(state, "There is no ready draft to confirm.")
            if current.intent == "expense" and not dict(current.fields).get("description"):
                return Reply(State.DETAILS, "Add a description before confirming.", current)
            if envelope.received_at < current.updated_at:
                return Reply(State.REJECTED, "That confirmation predates this draft.")
            revision_required = current.intent == "expense" or route in self._requires_token
            if command != "confirm " + current.commitment and (command != "yes" or revision_required):
                return Reply(State.CONFIRMATION, "Use confirm " + current.commitment + " for this draft.", current)
            return self._confirm(current, now)
        if command == "description" or command.startswith("description "):
            if not pending or current.intent != "expense" or "amount" in current.missing:
                return Reply(State.REJECTED, "Start an expense draft with an amount first.")
            try:
                description = expense_description(envelope.text.lstrip()[len("description"):].removeprefix(" "))
            except ValueError as error:
                if current.state is State.CONFIRMATION:
                    self._requires_token.add(route)
                    self._drafts[route] = replace(current, state=State.REJECTED, updated_at=now)
                return Reply(State.REJECTED, str(error))
            fields = {**dict(current.fields), "description": description}
            missing = () if fields.get("reference") else ("reference",)
            return self._prepare(envelope, now, current.intent, fields, missing, current)
        reference = re.fullmatch(r"reference ([A-Za-z0-9_-]{1,60})", text, re.I)
        selection = re.fullmatch(r"choose ([A-Za-z0-9_-]{1,100})", text, re.I)
        if reference or selection:
            if not pending:
                return Reply(State.REJECTED, "Start a bookkeeping draft first.")
            fields = dict(current.fields)
            missing = current.missing
            if selection:
                if current.state is not State.CUSTOMER or selection[1] not in self._matches(route, fields.get("name")):
                    return Reply(State.CUSTOMER, "Choose a customer from the scoped matches.", current)
                fields["customer_id"] = selection[1]
            elif "reference" not in missing:
                return Reply(State.REJECTED, "Use edit with the complete request to change this draft.")
            else:
                fields["reference"] = reference[1]
                missing = tuple(field for field in missing if field != "reference")
            return self._prepare(envelope, now, current.intent, fields, missing, current)
        editing = command.startswith("edit ")
        if editing and not pending:
            return Reply(State.REJECTED, "There is no active draft to edit.")
        try:
            parsed = parse(text[5:] if editing else text)
        except ValueError:
            if pending:
                self._requires_token.add(route)
                self._drafts[route] = replace(current, state=State.REJECTED, updated_at=now)
            return Reply(State.REJECTED, "Check the naira amounts and make sure paid does not exceed total.")
        if not parsed:
            # An unrecognized correction must not leave an earlier confirmation usable.
            if pending:
                self._requires_token.add(route)
                self._drafts[route] = replace(current, state=State.REJECTED, updated_at=now)
            return Reply(State.DETAILS, "I couldn't understand that request. Rephrase one request with clear naira amounts.")
        return self._prepare(envelope, now, parsed.intent, dict(parsed.fields), parsed.missing, current)

    def _confirm(self, draft, now):
        # Reserve the outcome before calling the no-write synthetic sink.
        confirmed = replace(draft, state=State.CONFIRMED, updated_at=now)
        self._drafts[draft.route] = replace(confirmed, state=State.UNKNOWN)
        try:
            acknowledged = self._dispatch(confirmed) is DispatchOutcome.ACKNOWLEDGED
        except Exception:
            acknowledged = False
        if acknowledged:
            self._drafts[draft.route] = confirmed
            return Reply(State.CONFIRMED, "Draft confirmed for the synthetic rehearsal.", confirmed)
        return Reply(State.UNKNOWN, "The outcome is uncertain. Check it before trying again.", self._drafts[draft.route])

    def _matches(self, route, name):
        if not name:
            return ()
        return tuple(sorted({customer_id for customer_id, display_name in self._directory.get(route, ())
                             if display_name.casefold() == name.casefold()}))

    def _prepare(self, envelope, now, intent, fields, missing, previous):
        route = envelope.route
        state, choices = State.DETAILS, ()
        if intent in {"sale", "repayment"} and "name" in fields and "customer_id" not in fields:
            choices = self._matches(route, fields["name"])
            if len(choices) == 1:
                fields["customer_id"] = choices[0]
            else:
                state = State.CUSTOMER
        missing = tuple(field for field in missing if field != "customer_id")
        if state is State.CUSTOMER:
            missing = (*missing, "customer_id")
            prompt = ("I found more than one matching customer. Please choose the correct one."
                      if choices else "Which customer should I use? Rephrase with a verified customer name.")
        elif intent == "expense" and "description" in missing:
            prompt = self._preview(intent, fields) + " Reply description followed by a short description."
        elif missing:
            prompt = (self._preview(intent, fields) + " What transaction reference should I use? Reply reference YOUR-REF."
                      if missing == ("reference",) else
                      "Which customer and naira amounts should I use? Send the complete request."
                      if "customer_and_amount" in missing else "How much was the expense? Send the complete request."
                      if missing == ("amount",) else "What is the customer name? Send add customer followed by the name.")
        else:
            state = State.CONFIRMATION
            prompt = self._preview(intent, fields) + " Should I continue?"
        draft_id = str(uuid5(NAMESPACE_URL, "kudiledger:conversation:v1:" + _hash([asdict(route), envelope.message_id])))
        commitment = _hash([1, draft_id, asdict(route), intent, fields, missing])
        if previous and (previous.state in {State.CONFIRMATION, State.CONFIRMED, State.CANCELLED, State.EXPIRED}
                         or route in self._requires_token):
            self._requires_token.add(route)
        if state is State.CONFIRMATION:
            revision_required = intent == "expense" or route in self._requires_token
            prompt += (" Reply confirm " + commitment + "." if revision_required else " Reply yes to confirm.")
        draft = Draft(1, draft_id, route, envelope.message_id, intent, tuple(sorted(fields.items())),
                      missing, state, commitment, now, now)
        self._drafts[route] = draft
        return Reply(state, prompt, draft, choices)

    @staticmethod
    def _preview(intent, fields):
        if intent == "customer":
            return f"I wan add customer {fields['name']}."
        if intent == "sale":
            total, paid, balance = (_money(fields[key + "_kobo"]) for key in ("total", "paid", "balance"))
            return f"Sale for {fields['name']}. Total {total}, paid {paid}, balance {balance}."
        amount = _money(fields["amount_kobo"])
        if intent == "repayment":
            return f"Repayment of {amount} from {fields['name']}."
        prompt = f"Expense for {fields['category']}, {amount}."
        if "description" in fields:
            prompt += f" Description: {fields['description']}."
        if "reference" in fields:
            prompt += f" Reference: {fields['reference']}."
        return prompt
