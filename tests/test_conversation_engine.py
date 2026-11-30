import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from app.conversation.engine import (
    ConversationEngine, DispatchOutcome, Envelope, MessageConflict, Route, State,
)


class TestConversationEngine(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        self.route = Route("account", "sender", "actor", "org", "branch", "conversation")
        self.other = Route("other-account", "other-sender", "other-actor", "other-org", "other-branch", "other-chat")
        self.dispatch = Mock(return_value=DispatchOutcome.ACKNOWLEDGED)
        self.engine = ConversationEngine(
            {"trusted": self.route, "other": self.other},
            {self.route: [("a1", "Amina"), ("b1", "Bisi"), ("b2", "Bisi")],
             self.other: [("foreign", "Amina")]},
            dispatch=self.dispatch, clock=lambda: self.now,
        )
        self.number = 0

    def send(self, text, *, message_id=None, route=None, credential="trusted", received=None):
        self.number += 1
        return self.engine.receive(credential, Envelope(route or self.route, message_id or str(self.number),
                                                        text, received or self.now))

    def test_customer_requires_confirmation_and_ack_is_synthetic(self):
        draft = self.send("Add customer Amina Yusuf.")
        self.assertEqual(draft.state, State.CONFIRMATION)
        self.assertIn("I wan add customer Amina Yusuf", draft.text)
        self.dispatch.assert_not_called()
        confirmed = self.send("yes")
        self.assertEqual(confirmed.state, State.CONFIRMED)
        self.assertEqual(confirmed.draft.commitment, draft.draft.commitment)
        self.assertIn("synthetic", confirmed.text)
        self.dispatch.assert_called_once_with(confirmed.draft)

    def test_english_and_pidgin_sale_exact_kobo(self):
        for verb, paid in (("bought", "paid"), ("buy", "pay")):
            with self.subTest(verb=verb):
                reply = self.send(f"Amina {verb} goods for ₦5,000.01. She {paid} ₦2,000.")
                self.assertEqual(reply.state, State.DETAILS)
                self.assertEqual(reply.draft.missing, ("reference",))
                final = self.send("reference SALE-1")
                self.assertEqual(final.state, State.CONFIRMATION)
                self.assertEqual(dict(final.draft.fields)["balance_kobo"], 300001)
                self.assertEqual(dict(final.draft.fields)["customer_id"], "a1")
                self.assertIn("₦3,000.01", final.text)
        self.dispatch.assert_not_called()

    def test_repayment_and_expense_language_patterns(self):
        for command, intent, amount in (
            ("Amina paid me ₦1,000 for her debt", "repayment", 100000),
            ("Amina don pay me ₦1,000 for her debt", "repayment", 100000),
            ("I spent ₦3,500 on fuel", "expense", 350000),
            ("I buy fuel ₦3,500 today", "expense", 350000),
            ("I pay for transport ₦12.30", "expense", 1230),
        ):
            with self.subTest(command=command):
                reply = self.send(command + ". Reference REF-2.")
                if intent == "expense":
                    self.assertEqual(reply.draft.missing, ("description",))
                    reply = self.send("description Synthetic expense")
                self.assertEqual(reply.state, State.CONFIRMATION)
                self.assertEqual(reply.draft.intent, intent)
                self.assertEqual(dict(reply.draft.fields)["amount_kobo"], amount)
                self.assertNotIn("date", dict(reply.draft.fields))

    def test_clarification_ambiguity_and_scoped_selection(self):
        self.assertEqual(self.send("Create customer").state, State.DETAILS)
        self.assertEqual(self.send("I pay for transport").draft.missing, ("amount",))
        pending = self.send("Bisi paid ₦1,000 for her debt")
        self.assertEqual(pending.state, State.CUSTOMER)
        self.assertEqual(pending.choices, ("b1", "b2"))
        self.assertEqual(self.send("reference REP-8").draft.missing, ("customer_id",))
        self.assertEqual(self.send("choose foreign").state, State.CUSTOMER)
        self.assertEqual(self.send("yes").state, State.REJECTED)
        ready = self.send("choose b2")
        self.assertEqual(ready.state, State.CONFIRMATION)
        self.assertEqual(dict(ready.draft.fields)["customer_id"], "b2")
        self.assertEqual(self.send("yes").state, State.CONFIRMED)
        self.assertEqual(self.send("Unknown paid ₦1,000 for their debt reference REP-9").state, State.CUSTOMER)
        self.assertEqual(self.send("choose a1").state, State.CUSTOMER)

    def test_amounts_ambiguity_and_compound_commands_never_dispatch(self):
        for command in (
            "I buy fuel ₦-3,500", "I buy fuel $3,500", "I buy fuel ₦35,00",
            "I buy fuel ₦3.123", "I buy fuel ₦0", "Amina buy goods for ₦5. She pay ₦5.01",
            "Amina buy 3 goods for ₦5 each. She pay ₦2", "I buy fuel ₦3,500 and transport ₦12",
            "Amina and Bisi paid ₦5 for their debt", "Add customer Amina and record expense",
        ):
            self.assertIn(self.send(command).state, {State.DETAILS, State.REJECTED})
            self.assertEqual(self.send("yes").state, State.REJECTED)
        self.dispatch.assert_not_called()

    def test_edit_invalidates_old_confirmation_and_cancel_is_final(self):
        old = self.send("Add customer Amina")
        revised = self.send("edit Create customer Bisi")
        self.assertNotEqual(old.draft.commitment, revised.draft.commitment)
        self.assertEqual(self.send("yes").state, State.CONFIRMATION)
        self.assertEqual(self.send("confirm " + old.draft.commitment).state, State.CONFIRMATION)
        self.assertEqual(self.send("cancel").state, State.CANCELLED)
        self.assertEqual(self.send("confirm " + revised.draft.commitment).state, State.REJECTED)
        fresh = self.send("Add customer Bisi")
        self.assertEqual(self.send("confirm " + fresh.draft.commitment).state, State.CONFIRMED)
        self.assertEqual(self.dispatch.call_count, 1)

    def test_malformed_edit_and_stale_or_delayed_confirmation(self):
        draft = self.send("Add customer Amina")
        self.send("edit I buy fuel ₦0")
        self.assertEqual(self.send("confirm " + draft.draft.commitment).state, State.REJECTED)
        self.now += timedelta(seconds=1)
        next_draft = self.send("Add customer Bisi")
        self.assertEqual(self.send("confirm " + next_draft.draft.commitment,
                                   received=self.now - timedelta(seconds=1)).state, State.REJECTED)
        self.now += timedelta(minutes=10)
        self.assertEqual(self.send("confirm " + next_draft.draft.commitment).state, State.EXPIRED)
        self.dispatch.assert_not_called()

    def test_delivery_identity_conflicts_and_authentication(self):
        first = self.send("Add customer Amina", message_id="native-id")
        self.assertEqual(self.send("Add customer Amina", message_id="native-id"), first)
        with self.assertRaises(MessageConflict):
            self.send("Add customer Bisi", message_id="native-id")
        for route in (replace(self.route, organization_id="foreign"), replace(self.route, branch_id="foreign"),
                      replace(self.route, conversation_id="foreign")):
            with self.assertRaises(PermissionError):
                self.send("yes", route=route)
        with self.assertRaises(MessageConflict):
            self.send("Add customer Amina", message_id="native-id", route=self.other, credential="other")
        self.assertEqual(self.send("yes", route=self.other, credential="other").state, State.REJECTED)
        self.assertNotEqual(self.send("Add customer Amina").draft.id, first.draft.id)
        self.dispatch.assert_not_called()

    def test_duplicate_confirmation_and_distinct_confirmation_do_not_dispatch_again(self):
        self.send("Add customer Amina")
        envelope = Envelope(self.route, "confirm-event", "yes", self.now)
        with ThreadPoolExecutor(2) as workers:
            replies = list(workers.map(lambda _: self.engine.receive("trusted", envelope), range(2)))
        self.assertEqual(replies[0], replies[1])
        self.assertEqual(replies[0].state, State.CONFIRMED)
        self.assertEqual(self.send("yes").state, State.REJECTED)
        self.dispatch.assert_called_once()

    def test_lost_acknowledgement_stays_unknown_and_is_not_retried(self):
        self.dispatch.side_effect = TimeoutError()
        self.send("I buy fuel ₦3,500 today reference EXP-2")
        expense = self.send("description Fuel for generator")
        confirmation = "confirm " + expense.draft.commitment
        first = self.send(confirmation, message_id="lost")
        self.assertEqual(first.state, State.UNKNOWN)
        self.assertEqual(self.send(confirmation, message_id="lost"), first)
        self.assertEqual(self.send("I buy fuel ₦3,500 today reference EXP-2").state, State.UNKNOWN)
        self.dispatch.assert_called_once()
