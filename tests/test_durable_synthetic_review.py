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

from app.conversation.synthetic_transport import (
    LEASE_SECONDS, MAX_AGE_SECONDS, MAX_ATTEMPTS, Claim, ReviewState, Status, SyntheticInbox,
    SyntheticTextTransport, decode_whatsapp_fixture, hmac_authenticity,
)
from app.db.ledger import Ledger
from tests.test_synthetic_transport import ACTOR, CHANNEL, INBOX_KEY, NOW, SIGNING_KEY, payload, sign


CRASH = """
import os
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from app.conversation.synthetic_transport import Claim, SyntheticInbox, SyntheticTextTransport, decode_whatsapp_fixture, hmac_authenticity
from tests.test_synthetic_transport import ACTOR, CHANNEL, INBOX_KEY, NOW, SIGNING_KEY, payload, sign

mode, name, *args = sys.argv[1:]
path = Path(name)
original = sqlite3.connect
needle = {"migrate": "INSERT INTO reviews(review_id, state)",
          "admission": "INSERT INTO reviews(review_id, scope_key",
          "claim": "attempts = attempts + 1",
          "ack": "lease_until = NULL, delivered = 0 WHERE review_id"}.get(mode)
class CrashConnection(sqlite3.Connection):
    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if needle and needle in sql:
            os._exit(79)
        return result

if needle:
    sqlite3.connect = lambda *a, **kw: original(*a, **kw, factory=CrashConnection)
inbox = SyntheticInbox(path, INBOX_KEY)
transport = SyntheticTextTransport(channel=CHANNEL, authenticate=hmac_authenticity(SIGNING_KEY),
    decode=decode_whatsapp_fixture, lookup=lambda *_: (replace(ACTOR, active=False) if mode == "revoked" else ACTOR,),
    admit=lambda *_: True, inbox=inbox)
if mode in ("admission", "committed"):
    raw = payload()
    transport.receive(raw, sign(raw), "delivery-1", now=NOW)
    if mode == "committed":
        os._exit(79)
elif mode in ("claim", "delivered"):
    claim = transport.claim(now=NOW)
    if mode == "delivered" and transport.deliver(claim, now=NOW):
        os._exit(79)
elif mode == "ack":
    # Claim in this process. Tokens never pass through arguments or logs.
    claim = transport.claim(now=NOW)
    assert transport.deliver(claim, now=NOW)
    transport.acknowledge(claim, now=NOW)
elif mode == "revoked":
    raw = payload()
    assert transport.receive(raw, sign(raw), "delivery-1", now=NOW).status.value == "unauthorized_actor"
    assert transport.claim(now=NOW) is None
    os._exit(79)
raise AssertionError("Crash boundary not reached")
"""


class TestDurableSyntheticReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "inbox.sqlite"
        self.actors = (ACTOR,)

    def transport(self, channel=CHANNEL):
        return SyntheticTextTransport(channel=channel, authenticate=hmac_authenticity(SIGNING_KEY),
                                      decode=decode_whatsapp_fixture, lookup=lambda *_: self.actors,
                                      admit=lambda *_: True, inbox=SyntheticInbox(self.path, INBOX_KEY))

    def admit(self, transport, delivery="delivery-1", **kwargs):
        raw = payload(**kwargs)
        return transport.receive(raw, sign(raw), delivery, now=NOW)

    def crash(self, mode):
        result = subprocess.run([sys.executable, "-B", "-c", CRASH, mode, str(self.path)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 79, result.stderr)

    def count(self, table):
        self.assertIn(table, ("reviews", "deliveries"))
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]

    def test_admission_commit_boundaries_and_restart(self):
        self.crash("admission")
        self.assertEqual(self.count("deliveries"), 0)
        self.assertEqual(self.count("reviews"), 0)
        self.crash("committed")
        restarted = self.transport()
        first = self.admit(restarted)
        self.assertEqual(first.status, Status.ACCEPTED)
        self.assertEqual(self.admit(restarted, delivery="second-delivery"), first)
        self.assertEqual(self.count("reviews"), 1)
        claim = restarted.claim(now=NOW)
        self.assertEqual(claim.review_id, first.review_id)
        self.assertEqual(restarted.deliver(claim, now=NOW).text, "Musa Demo paid 100 naira")
        self.assertTrue(restarted.acknowledge(claim, now=NOW))
        self.assertIsNone(self.transport().claim(now=NOW))

    def test_claim_crash_rolls_back_before_worker_can_release_text(self):
        result = self.admit(self.transport())
        self.crash("claim")
        restarted = self.transport()
        self.assertEqual(restarted.review_state(result.review_id, now=NOW), ReviewState.READY)
        self.assertEqual(restarted.claim(now=NOW).review_id, result.review_id)

    def test_revoked_actor_cannot_replay_or_claim_in_fresh_process(self):
        admitted = self.admit(self.transport())
        self.crash("revoked")
        self.assertEqual(self.transport().review_state(admitted.review_id, now=NOW), ReviewState.REVOKED)

    def test_crash_after_delivery_and_during_ack_reclaims_same_review(self):
        for mode in ("delivered", "ack"):
            with self.subTest(mode=mode):
                self.path = self.path.with_name(mode + ".sqlite")
                result = self.admit(self.transport())
                self.crash(mode)
                restarted = self.transport()
                self.assertIsNone(restarted.claim(now=NOW + LEASE_SECONDS - 1))
                self.assertEqual(restarted.review_state(result.review_id, now=NOW + LEASE_SECONDS),
                                 ReviewState.RETRYABLE)
                claim = restarted.claim(now=NOW + LEASE_SECONDS)
                self.assertEqual(claim.review_id, result.review_id)
                self.assertFalse(restarted.acknowledge(claim, now=NOW + LEASE_SECONDS))
                review = restarted.deliver(claim, now=NOW + LEASE_SECONDS)
                self.assertEqual(review.correlation_id, result.review_id)
                self.assertTrue(restarted.acknowledge(claim, now=NOW + LEASE_SECONDS))
                self.assertEqual(self.transport().review_state(result.review_id, now=NOW + LEASE_SECONDS),
                                 ReviewState.ACKNOWLEDGED)

    def test_concurrent_workers_stale_tokens_and_retry_exhaustion(self):
        transport = self.transport()
        result = self.admit(transport)
        workers = Barrier(6)

        def claim():
            workers.wait(timeout=10)
            return transport.claim(now=NOW)

        with ThreadPoolExecutor(max_workers=6) as pool:
            submissions = [pool.submit(claim) for _ in range(6)]
            claims = [result.result() for result in submissions]
        first, = [claim for claim in claims if claim]
        self.assertFalse(transport.acknowledge(first, now=NOW))
        forged = Claim(first.review_id, "incorrect", first.expires_at)
        self.assertIsNone(transport.deliver(forged, now=NOW))
        for attempt in range(1, MAX_ATTEMPTS):
            now = NOW + attempt * LEASE_SECONDS
            later = transport.claim(now=now)
            self.assertEqual(later.review_id, first.review_id)
            self.assertNotEqual(later.token, first.token)
            self.assertIsNone(transport.deliver(first, now=now))
            self.assertFalse(transport.acknowledge(first, now=now))
            self.assertEqual(transport.deliver(later, now=now).correlation_id, result.review_id)
        end = NOW + MAX_ATTEMPTS * LEASE_SECONDS
        self.assertIsNone(transport.claim(now=end))
        self.assertEqual(transport.review_state(result.review_id, now=end), ReviewState.UNRESOLVED)

    def test_authority_rechecked_at_claim_delivery_and_acknowledgement(self):
        for stage, actor in (("claim", replace(ACTOR, active=False)),
                             ("deliver", replace(ACTOR, branch_id="foreign")),
                             ("ack", replace(ACTOR, actor_id="replacement")),
                             ("ambiguous", ACTOR), ("expired", replace(ACTOR, expires_at=NOW))):
            with self.subTest(stage=stage):
                self.path = self.path.with_name(stage + ".sqlite")
                self.actors = (ACTOR,)
                transport = self.transport()
                result = self.admit(transport)
                if stage in ("deliver", "ack"):
                    claim = transport.claim(now=NOW)
                    if stage == "ack":
                        self.assertIsNotNone(transport.deliver(claim, now=NOW))
                self.actors = (actor, actor) if stage == "ambiguous" else (actor,)
                resumed = self.transport()
                if stage == "deliver":
                    self.assertIsNone(resumed.deliver(claim, now=NOW))
                elif stage == "ack":
                    self.assertFalse(resumed.acknowledge(claim, now=NOW))
                else:
                    self.assertIsNone(resumed.claim(now=NOW))
                self.assertEqual(resumed.review_state(result.review_id, now=NOW), ReviewState.REVOKED)

    def test_cross_scope_claim_and_replay_do_not_quarantine_foreign_review(self):
        a = self.transport()
        admitted = self.admit(a)
        next_channel = replace(CHANNEL, branch_id="branch-b")
        self.actors = (replace(ACTOR, branch_id="branch-b"),)
        b = self.transport(next_channel)
        self.assertIsNone(b.claim(now=NOW))
        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING"):
            self.assertEqual(self.admit(b).status, Status.CONFLICT)
        self.actors = (ACTOR,)
        self.assertEqual(a.review_state(admitted.review_id, now=NOW), ReviewState.READY)
        claim = a.claim(now=NOW)
        self.assertIsNone(b.deliver(claim, now=NOW))
        self.assertFalse(b.acknowledge(claim, now=NOW))
        self.assertIsNotNone(a.deliver(claim, now=NOW))

    def test_expiry_and_conflict_invalidate_pending_claims(self):
        transport = self.transport()
        old = self.admit(transport, timestamp=str(NOW - MAX_AGE_SECONDS))
        self.assertIsNone(transport.claim(now=NOW + 1))
        self.assertEqual(transport.review_state(old.review_id, now=NOW + 1), ReviewState.EXPIRED)
        item = self.admit(transport, delivery="other", message_id="message-2")
        claim = transport.claim(now=NOW)
        with self.assertLogs("app.conversation.synthetic_transport", level="WARNING"):
            conflict = self.admit(transport, delivery="other", message_id="message-2", text="changed")
        self.assertEqual(conflict.status, Status.CONFLICT)
        self.assertIsNone(transport.deliver(claim, now=NOW))
        self.assertFalse(transport.acknowledge(claim, now=NOW))
        self.assertEqual(transport.review_state(item.review_id, now=NOW), ReviewState.QUARANTINED)

    def test_modified_stored_payload_becomes_unresolved(self):
        transport = self.transport()
        result = self.admit(transport)
        claim = transport.claim(now=NOW)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE reviews SET payload = 'tampered' WHERE review_id = ?", (result.review_id,))
        self.assertIsNone(transport.deliver(claim, now=NOW))
        self.assertEqual(transport.review_state(result.review_id, now=NOW), ReviewState.UNRESOLVED)

    def test_exact_legacy_schema_migration_and_interruption(self):
        def keyed(purpose, *parts):
            data = json.dumps([purpose, *parts], separators=(",", ":")).encode()
            return hmac.digest(INBOX_KEY, data, "sha256").hex()

        scope = (CHANNEL.provider, CHANNEL.account_id, CHANNEL.receiver_id)
        raw = payload()
        review_id = keyed("message", *scope, "message-1")
        fp = keyed("payload", hashlib.sha256(raw).hexdigest(), ACTOR.actor_id, ACTOR.organization_id, ACTOR.branch_id)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA application_id = 1263289428")
            db.execute("""CREATE TABLE deliveries (
                    delivery_key TEXT PRIMARY KEY,
                    message_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    outcome TEXT NOT NULL
                )""")
            db.execute("CREATE INDEX messages ON deliveries(message_key)")
            db.execute("CREATE TABLE inbox_identity (key_pin TEXT NOT NULL)")
            db.execute("INSERT INTO inbox_identity VALUES (?)", (keyed("inbox-key"),))
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?)",
                       (keyed("delivery", *scope, "delivery-1"), review_id, fp, Status.ACCEPTED))
        self.crash("migrate")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='reviews'").fetchone())
        migrated = self.transport()
        result = self.admit(migrated)
        self.assertEqual((result.status, result.review_id), (Status.ACCEPTED, review_id))
        self.assertEqual(migrated.review_state(review_id, now=NOW), ReviewState.UNRESOLVED)
        self.assertIsNone(migrated.claim(now=NOW))
        self.assertEqual(self.transport().review_state(review_id, now=NOW), ReviewState.UNRESOLVED)
        self.assertEqual(self.count("deliveries"), 1)
        self.assertEqual(self.count("reviews"), 1)

    def test_crash_and_replay_leave_authoritative_ledger_byte_identical(self):
        ledger_path = self.path.with_name("ledger.sqlite")
        ledger = Ledger(ledger_path)
        business = ledger.create_business("Synthetic Shop")
        customer = ledger.create_customer(business, "Musa Demo")
        ledger.record_sale(business, customer, "SYNTHETIC-REFERENCE", "1.02", "0.01", confirmed=True)
        before = ledger_path.read_bytes()
        self.crash("committed")
        self.crash("delivered")
        recovered = self.transport()
        now = NOW + LEASE_SECONDS
        claim = recovered.claim(now=now)
        self.assertIsNotNone(recovered.deliver(claim, now=now))
        self.assertTrue(recovered.acknowledge(claim, now=now))
        self.assertEqual(ledger_path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "dedicated synthetic database"):
            SyntheticInbox(ledger_path, INBOX_KEY)
        self.assertEqual(ledger_path.read_bytes(), before)
