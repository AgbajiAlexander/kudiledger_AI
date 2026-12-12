import hashlib
import hmac
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

from app.conversation.synthetic_transport import (
    MAX_AGE_SECONDS, MAX_BODY_BYTES, MAX_FUTURE_SECONDS, Channel, LinkedActor,
    ReviewState, Status, SyntheticInbox, SyntheticTextTransport, decode_whatsapp_fixture,
    hmac_authenticity,
)
from app.db.ledger import Ledger


NOW = 1_800_000_000
SIGNING_KEY = b"synthetic signing key for these tests only"
INBOX_KEY = b"synthetic inbox key for these tests only"
SENDER = "12025550101"  # Reserved fictional example number.
CHANNEL = Channel("synthetic", "fixture-account", "fixture-receiver", "org-a", "branch-a")
ACTOR = LinkedActor("actor-a", "org-a", "branch-a", NOW - 2 * MAX_AGE_SECONDS,
                    NOW + 3600, True, True, True)


def fixture(*, timestamp=str(NOW), text="Musa Demo paid 100 naira", message_id="message-1",
            sender=SENDER, receiver=CHANNEL.receiver_id, account=CHANNEL.account_id):
    return {"object": "whatsapp_business_account", "entry": [{"id": account, "changes": [{
        "field": "messages", "value": {"messaging_product": "whatsapp",
                                      "metadata": {"phone_number_id": receiver},
                                      "messages": [{"id": message_id, "from": sender,
                                                    "timestamp": timestamp, "type": "text",
                                                    "text": {"body": text}}]},
    }]}]}


def sign(raw):
    return "sha256=" + hmac.new(SIGNING_KEY, raw, hashlib.sha256).hexdigest()


def payload(**kwargs):
    return json.dumps(fixture(**kwargs)).encode()


class TestSyntheticTransport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "inbox.sqlite"
        self.actors = {SENDER: (ACTOR,)}
        self.lookup = Mock(side_effect=lambda _channel, sender: self.actors.get(sender, ()))
        self.admit = Mock(return_value=True)
        self.transport = self.new_transport()

    def new_transport(self, **overrides):
        options = dict(channel=CHANNEL, authenticate=hmac_authenticity(SIGNING_KEY),
                       decode=decode_whatsapp_fixture, lookup=self.lookup, admit=self.admit,
                       inbox=SyntheticInbox(self.path, INBOX_KEY))
        return SyntheticTextTransport(**(options | overrides))

    def send(self, raw=None, *, delivery="delivery-1", now=NOW, transport=None):
        raw = payload() if raw is None else raw
        return (transport or self.transport).receive(raw, sign(raw), delivery, now=now)

    def row_count(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]

    def test_valid_authenticity_and_normalized_review(self):
        event = payload(text="  Cafe\u0301 paid 50 naira  ")
        result = self.send(event)
        self.assertEqual(result.status, Status.ACCEPTED)
        claim = self.transport.claim(now=NOW)
        review = self.transport.deliver(claim, now=NOW)
        self.assertEqual(review.correlation_id, result.review_id)
        self.assertEqual(review.text, "Café paid 50 naira")
        self.assertEqual(review.actor_id, ACTOR.actor_id)
        self.assertEqual(review.channel, CHANNEL)
        self.assertEqual(review.timestamp, NOW)
        self.assertNotEqual(review.message_id, review.delivery_id)
        self.assertNotIn(SENDER, repr(result))

    def test_signature_fails_before_decode_or_actor_lookup(self):
        raw = payload()
        decode = Mock()
        transport = self.new_transport(decode=decode)
        for candidate, signature in ((raw, None), (raw, "broken"), (raw, "sha256=" + "0" * 64),
                                     (raw + b"\n", sign(raw)), (raw, "sha256=" + "a" * 65)):
            with self.subTest(signature_kind=type(signature)):
                self.assertEqual(transport.receive(candidate, signature, "delivery-1", now=NOW).status,
                                 Status.UNAUTHENTICATED)
        decode.assert_not_called()
        self.lookup.assert_not_called()
        self.assertEqual(self.row_count(), 0)

    def test_rejects_bad_bytes_fields_and_bounds(self):
        cases = (
            b"\xff", b"\xef\xbb\xbf{}", b"{", b"[]", b'{"x": 1, "x": 2}', b'{"x": NaN}',
            b"[" * 1500 + b"]" * 1500, b"x" * (MAX_BODY_BYTES + 1),
            payload(timestamp="0"), payload(timestamp="01"), payload(timestamp=NOW),
            payload(timestamp="9" * 11), payload(message_id=" "), payload(message_id="x" * 129),
            payload(text="x" * 501), payload(text=" "), payload(text="a\nb"),
            payload(text="a\u202eb"), payload(text="\ud800"), payload(text=["message"]),
        )
        for raw in cases:
            with self.subTest(size=len(raw)):
                result = self.send(raw)
                self.assertEqual(result.status, Status.INVALID)
                self.assertIsNone(result.review_id)
        self.assertEqual(self.send(delivery="").status, Status.INVALID)
        self.lookup.assert_not_called()
        self.assertEqual(self.row_count(), 0)

    def test_rejects_unsupported_media_status_and_batch(self):
        for change in ("media", "statuses", "batch", "field"):
            event = fixture()
            wrapper = event["entry"][0]["changes"][0]
            value = wrapper["value"]
            if change == "media":
                value["messages"][0]["type"] = "audio"
            elif change == "statuses":
                value["statuses"] = value.pop("messages")
            elif change == "batch":
                value["messages"] *= 2
            else:
                wrapper["field"] = "unknown"
            with self.subTest(change=change):
                self.assertEqual(self.send(json.dumps(event).encode()).status, Status.UNSUPPORTED)
        self.lookup.assert_not_called()

    def test_fails_closed_for_sender_and_channel_mismatch(self):
        for kwargs in ({"sender": "12025550102"}, {"account": "other-account"},
                       {"receiver": "other-receiver"}):
            with self.subTest(kwargs=kwargs):
                result = self.send(payload(**kwargs))
                self.assertEqual(result.status, Status.UNAUTHORIZED)
                self.assertIsNone(result.review_id)
        for actors in ((), (ACTOR, ACTOR), (replace(ACTOR, actor_id=""),),
                       (replace(ACTOR, active=False),), (replace(ACTOR, business_active=False),),
                       (replace(ACTOR, consented=False),), (replace(ACTOR, branch_id="branch-b"),),
                       (replace(ACTOR, organization_id="org-b"),), (replace(ACTOR, expires_at=NOW),),
                       (replace(ACTOR, linked_at=NOW - 1, actor_id="reassigned"),)):
            with self.subTest(actors=actors):
                self.actors[SENDER] = actors
                result = self.send(payload(timestamp=str(NOW - 1)))
                self.assertEqual(result.status, Status.UNAUTHORIZED)
                self.assertIsNone(result.review_id)
        self.assertEqual(self.row_count(), 0)

    def test_reauthorizes_replays_and_denies_reassigned_identity(self):
        self.assertEqual(self.send().status, Status.ACCEPTED)
        self.actors[SENDER] = (replace(ACTOR, active=False),)
        self.assertEqual(self.send().status, Status.UNAUTHORIZED)
        self.actors[SENDER] = (replace(ACTOR, actor_id="reassigned"),)
        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING"):
            self.assertEqual(self.send(delivery="delivery-2").status, Status.CONFLICT)
        self.assertEqual(self.row_count(), 1)

    def test_late_and_out_of_order_text_without_causal_actions(self):
        self.assertEqual(self.send(payload(message_id="newer"), delivery="newer").status, Status.ACCEPTED)
        for age in (30, MAX_AGE_SECONDS):
            event = payload(timestamp=str(NOW - age), message_id=f"older-{age}")
            self.assertEqual(self.send(event, delivery=f"late-{age}").status, Status.ACCEPTED)
        too_old = payload(timestamp=str(NOW - MAX_AGE_SECONDS - 1))
        far_future = payload(timestamp=str(NOW + MAX_FUTURE_SECONDS + 1))
        for raw in (too_old, far_future):
            self.assertEqual(self.send(raw).status, Status.INVALID)

    def test_conflicts_preserve_original_and_log_only_fixed_code(self):
        original = self.send()
        duplicate = self.send(delivery="delivery-2")
        self.assertEqual(duplicate, original)
        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING") as log:
            cases = ((payload(text="Private amount 55999"), "delivery-3"),
                     (payload(message_id="other"), "delivery-2"),
                     (payload() + b"\n", "delivery-1"))
            for raw, delivery in cases:
                result = self.send(raw, delivery=delivery)
                self.assertEqual(result.status, Status.CONFLICT)
                self.assertIsNone(result.review_id)
        self.assertEqual([r.getMessage() for r in log.records], ["synthetic_transport_delivery_conflict"] * 3)
        self.assertEqual(self.send(), original)
        self.assertEqual(self.transport.review_state(original.review_id, now=NOW), ReviewState.QUARANTINED)
        self.assertIsNone(self.transport.claim(now=NOW))
        self.assertEqual(self.row_count(), 2)
        self.admit.assert_called_once()

    def test_concurrent_same_message_delivers_review_once(self):
        count = 8
        barrier = Barrier(count)

        def worker(index):
            barrier.wait(timeout=10)
            return self.send(delivery=f"delivery-{index % 2}")

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(worker, range(count)))
        self.assertEqual([r.status for r in results], [Status.ACCEPTED] * count)
        self.assertEqual(len({r.review_id for r in results}), 1)
        self.assertIsNotNone(self.transport.claim(now=NOW))
        self.assertIsNone(self.transport.claim(now=NOW))
        self.assertEqual(self.row_count(), 2)
        self.admit.assert_called_once()

    def test_replay_in_fresh_process_and_wrong_inbox_key_rejected(self):
        self.assertIsNotNone(self.send().review_id)
        script = """
import sys
from pathlib import Path
from tests.test_synthetic_transport import (
    ACTOR, CHANNEL, INBOX_KEY, NOW, SIGNING_KEY, Status, SyntheticInbox,
    SyntheticTextTransport, decode_whatsapp_fixture, hmac_authenticity, payload, sign,
)
transport = SyntheticTextTransport(channel=CHANNEL, authenticate=hmac_authenticity(SIGNING_KEY),
    decode=decode_whatsapp_fixture, lookup=lambda *_: (ACTOR,),
    admit=lambda *_: False, inbox=SyntheticInbox(Path(sys.argv[1]), INBOX_KEY))
raw = payload()
result = transport.receive(raw, sign(raw), "delivery-1", now=NOW)
assert result.status == Status.ACCEPTED
claim = transport.claim(now=NOW)
assert claim.review_id == result.review_id
assert transport.deliver(claim, now=NOW).text == "Musa Demo paid 100 naira"
"""
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)], check=False,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        with self.assertRaisesRegex(ValueError, "key does not match"):
            SyntheticInbox(self.path, b"wrong synthetic key of sufficient length")

    def test_concurrent_conflicting_payloads_have_one_review(self):
        barrier = Barrier(2)

        def worker(text):
            barrier.wait(timeout=10)
            return self.send(payload(text=text))

        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING"):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(worker, ("synthetic first", "synthetic conflicting")))
        self.assertCountEqual([r.status for r in results], [Status.ACCEPTED, Status.CONFLICT])
        self.assertEqual(sum(r.review_id is not None for r in results), 1)
        self.assertEqual(self.row_count(), 1)

    def test_rate_limit_outbound_error_and_processing_failure(self):
        self.admit.return_value = False
        rejected = self.send()
        self.assertEqual(rejected.status, Status.RATE_LIMITED)
        self.assertIsNone(rejected.review_id)
        self.assertEqual(self.send(), rejected)
        self.admit.return_value = True
        raw = payload(message_id="message-2")
        receipt = self.send(raw, delivery="delivery-2")
        outbound = Mock(side_effect=OSError("synthetic delivery failure"))
        with self.assertRaises(OSError):
            outbound(receipt.status)
        replay = self.send(raw, delivery="delivery-2")
        self.assertEqual(replay, receipt)
        self.lookup.side_effect = OSError("private-looking test canary")
        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING") as log:
            self.assertEqual(self.send().status, Status.FAILED)
        self.assertEqual([r.getMessage() for r in log.records], ["synthetic_transport_processing_failure"])

    def test_financial_commands_and_unrelated_ledger_have_zero_effect(self):
        ledger_path = self.path.with_name("ledger.sqlite")
        ledger = Ledger(ledger_path)
        business = ledger.create_business("Synthetic Shop")
        ledger.create_customer(business, "Musa Demo")
        before = ledger_path.read_bytes()
        for i, text in enumerate(("confirm immediately", "reverse sale demo-1", "Musa Demo owes 10000")):
            result = self.send(payload(text=text, message_id=f"command-{i}"), delivery=f"delivery-{i}")
            self.assertEqual(result.status, Status.ACCEPTED)
            claim = self.transport.claim(now=NOW)
            review = self.transport.deliver(claim, now=NOW)
            self.assertEqual(review.text, text)
            self.assertFalse(hasattr(review, "draft_id"))
            self.assertFalse(hasattr(review, "ledger_operation_id"))
            self.assertTrue(self.transport.acknowledge(claim, now=NOW))
        with self.assertRaisesRegex(ValueError, "dedicated synthetic database"):
            SyntheticInbox(ledger_path, INBOX_KEY)
        self.assertEqual(ledger_path.read_bytes(), before)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE payload IS NOT NULL").fetchone()[0], 0)
