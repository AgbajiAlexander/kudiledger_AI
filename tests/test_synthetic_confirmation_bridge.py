import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from app.conversation.synthetic_transport import (
    Status, SyntheticInbox, SyntheticTextTransport, decode_whatsapp_fixture, hmac_authenticity,
)
from tests.replay_retention_harness import ReplayRetention
from tests.synthetic_confirmation_bridge import SyntheticConfirmation
from tests import test_financial_authorization as fixtures
from tests.test_synthetic_transport import ACTOR, CHANNEL, INBOX_KEY, NOW, SIGNING_KEY, payload, sign


CHILD = """
import json, os, sys
from app.services.telemetry import StagingLedger
from tests.replay_retention_harness import ReplayRetention
from tests.synthetic_confirmation_bridge import SyntheticConfirmation
from tests.test_synthetic_confirmation_bridge import epoch
d = json.load(sys.stdin)
ledger = StagingLedger(d["db"])
replay = ReplayRetention(d["db"], d["source"], d["archives"])
bridge = SyntheticConfirmation(ledger, replay, None, epoch, lambda: d["now"], enabled=True)
phase = d["phase"]
if phase in ("before-approval", "after-approval", "before-write", "after-write", "after-state"):
    name = {"before-approval": "_approve", "after-approval": "_approve",
            "before-write": "_save", "after-write": "_save", "after-state": "_persist"}[phase]
    original = getattr(bridge, name)
    def fail(*a):
        if phase not in ("before-approval", "before-write"):
            original(*a)
        os._exit(41)
    setattr(bridge, name, fail)
result = bridge.confirm(*d["args"], recover_only=phase == "recover")
if phase == "lost-response":
    os._exit(41)
print(json.dumps([result.state, result.transaction_id]))
"""


def epoch(db, source, scope, now):
    row = db.execute("SELECT epoch FROM fixture_link WHERE actor=? AND organization=? AND branch=? AND expires>?",
                     (scope.user_id, scope.organization_id, scope.branch_id, now)).fetchone()
    return row[0] if row else None


class TestSyntheticConfirmation(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestFinancialAuthorization()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.customer = self.ledger.create_customer(self.fx.branch, "Musa")
        self.actor = self.fx.owner[0]["user_id"]
        self.token = self.fx.owner[1]
        self.now = NOW
        self.root = self.fx.path.parent
        self.archives = self.root / "archives"
        self.archives.mkdir()
        self.replay = ReplayRetention._initialize(self.ledger, self.archives)
        channel = replace(CHANNEL, organization_id=self.fx.org, branch_id=self.fx.branch)
        linked = replace(ACTOR, actor_id=self.actor, organization_id=self.fx.org, branch_id=self.fx.branch)
        self.actors = (linked,)
        self.transport = SyntheticTextTransport(
            channel=channel, authenticate=hmac_authenticity(SIGNING_KEY), decode=decode_whatsapp_fixture,
            lookup=lambda *_: self.actors, admit=lambda *_: True, inbox=SyntheticInbox(self.root / "inbox.sqlite", INBOX_KEY),
        )
        self.bridge = SyntheticConfirmation(self.ledger, self.replay, self.transport, epoch,
                                            lambda: self.now, enabled=True)
        with self.ledger.connect() as db:
            db.execute("CREATE TABLE fixture_link(actor,organization,branch,epoch,expires)")
            db.execute("INSERT INTO fixture_link VALUES (?,?,?,?,?)",
                       (self.actor, self.fx.org, self.fx.branch, ACTOR.linked_at, NOW + 3600))
        self.bridge.initialize()
        self.bridge.initialize()

    def admit(self, identifier, text):
        raw = payload(message_id=identifier, text=text)
        admission = self.transport.receive(raw, sign(raw), identifier, now=self.now)
        self.assertEqual(admission.status, Status.ACCEPTED)
        self.assertEqual(self.transport.receive(raw, sign(raw), identifier + "-copy", now=self.now), admission)
        return self.transport.claim(now=self.now)

    def prepare(self, identifier="sale", text="Musa bought goods for 12.31 naira and paid 2.02", **kwargs):
        claim = self.admit(identifier, text)
        preview = self.bridge.prepare(claim, self.token, **kwargs)
        self.assertEqual(self.bridge.prepare(claim, self.token, **kwargs), preview)
        self.assertTrue(self.transport.acknowledge(claim, now=self.now))
        return preview

    def confirm(self, preview, token=None, *, bridge=None, recover_only=False):
        return (bridge or self.bridge).confirm(preview.draft_id, preview.revision, preview.digest,
                                               token or self.token, recover_only=recover_only)

    def effects(self):
        with self.ledger.connect() as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE business_id=?",
                                    (self.fx.branch,)).fetchone()[0]
                         for table in ("sales", "repayments", "expenses", "recovery_attempts"))

    def child(self, preview, phase):
        data = dict(db=str(self.fx.path), source=self.replay.source_id, archives=str(self.archives),
                    now=self.now, phase=phase, args=[preview.draft_id, preview.revision, preview.digest, self.token])
        result = subprocess.run([sys.executable, "-B", "-c", CHILD], input=json.dumps(data),
                                capture_output=True, text=True, timeout=20)
        if phase in {"before-approval", "after-approval", "before-write", "after-write", "after-state", "lost-response"}:
            self.assertEqual(result.returncode, 41, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_sale_repayment_expense_exact_effect_and_duplicate(self):
        sale = self.prepare()
        self.assertEqual(sale.fields, {"customer_id": self.customer, "total_kobo": 1231, "paid_kobo": 202})
        self.assertEqual(self.effects(), (0, 0, 0, 0))
        for preview in (sale, self.prepare("repay", "Musa paid back 1.03 naira"),
                        self.prepare("expense", "I spent 2.01 naira on fuel", description="Generator fuel")):
            result = self.confirm(preview)
            self.assertEqual(result.state, "committed")
            self.assertEqual(self.confirm(preview), result)
            self.assertEqual(self.confirm(preview, recover_only=True), result)
        self.assertEqual(self.effects(), (1, 1, 1, 3))
        with self.ledger.connect() as db:
            self.assertEqual(self.ledger._balance_kobo(db, self.fx.branch, self.customer), 926)

    def test_off_and_generic_approval(self):
        disabled = SyntheticConfirmation(self.ledger, self.replay, self.transport, epoch, lambda: self.now)
        preview = self.prepare()
        self.assertEqual(self.confirm(preview, bridge=disabled).state, "disabled")
        claim = self.admit("yes", "confirm")
        with self.assertRaises(ValueError):
            self.bridge.prepare(claim, self.token)
        self.assertEqual(self.effects(), (0, 0, 0, 0))

    def test_amendments_expiration_cancellation_and_forgery(self):
        first = self.prepare()
        second_customer = self.ledger.create_customer(self.fx.branch, "Ada")
        revised = self.bridge.amend(first, self.token, first.fields | {"total_kobo": 1301,
                                                                       "customer_id": second_customer})
        self.assertEqual((revised.revision, revised.draft_id), (2, first.draft_id))
        for preview in (first, replace(revised, digest="0" * 64), replace(revised, draft_id="forged")):
            self.assertIn(self.confirm(preview).state, {"denied", "rejected"})
        self.bridge.amend(revised, self.token)
        self.assertEqual(self.confirm(revised).state, "rejected")
        expired = self.prepare("expired")
        self.now = expired.expires
        self.assertEqual(self.confirm(expired).state, "rejected")
        self.assertEqual(self.effects(), (0, 0, 0, 0))

    def test_owner_staff_scope_and_link_changes(self):
        preview = self.prepare()
        for account in (self.fx.other, self.fx.staff["CASHIER"]):
            self.assertEqual(self.confirm(preview, account[1]).state, "denied")
        with self.assertRaises(PermissionError):
            self.bridge.amend(preview, self.token, preview.fields | {"customer_id": self.fx.foreign_customer})
        with self.ledger.connect() as db:
            db.execute("UPDATE fixture_link SET epoch=epoch+1")
        self.assertEqual(self.confirm(preview).state, "denied")
        with self.ledger.connect() as db:
            db.execute("UPDATE fixture_link SET epoch=epoch-1")
            db.execute("DELETE FROM organization_memberships WHERE user_id=?", (self.actor,))
        self.assertEqual(self.confirm(preview).state, "denied")
        self.assertEqual(self.effects(), (0, 0, 0, 0))

    def test_stale_lease_expired_link_and_conflicting_concurrent_confirmation(self):
        old = self.admit("old", "Musa bought goods for 12.31 naira and paid 2.02")
        self.now += 30
        with self.assertRaises(PermissionError):
            self.bridge.prepare(old, self.token)
        fresh = self.transport.claim(now=self.now)
        preview = self.bridge.prepare(fresh, self.token)
        with ThreadPoolExecutor(max_workers=3) as pool:
            actual = list(pool.map(self.confirm, [preview, preview, replace(preview, digest="1" * 64)]))
        self.assertEqual(actual[0], actual[1])
        self.assertEqual((actual[0].state, actual[2].state), ("committed", "rejected"))
        later = self.prepare("later")
        with self.ledger.connect() as db:
            db.execute("UPDATE fixture_link SET expires=?", (self.now,))
        self.assertEqual(self.confirm(later).state, "denied")
        self.assertEqual(self.effects(), (1, 0, 0, 1))

    def test_process_crashes_and_read_only_reconciliation(self):
        preview = self.prepare()
        for phase in ("before-approval", "after-approval", "before-write", "after-write", "after-state"):
            with self.subTest(phase=phase):
                self.child(preview, phase)
                self.assertEqual(self.child(preview, "recover"), ["reconciliation_required", None])
                self.assertEqual(self.effects(), (0, 0, 0, 0))
        self.child(preview, "lost-response")
        recovered = self.child(preview, "recover")
        self.assertEqual(recovered[0], "committed")
        self.assertEqual(self.child(preview, "retry"), recovered)
        self.assertEqual(self.effects(), (1, 0, 0, 1))

    def test_unknown_ambiguous_inactive_and_changed_link_at_intake(self):
        linked = self.actors[0]
        for actors in ((), (linked, linked), (replace(linked, business_active=False),)):
            self.actors = actors
            raw = payload()
            outcome = self.transport.receive(raw, sign(raw), "denied", now=self.now)
            self.assertEqual(outcome.status, Status.UNAUTHORIZED)
        self.actors = (linked,)
        claim = self.admit("relink", "Musa bought goods for 12.31 naira and paid 2.02")
        with self.ledger.connect() as db:
            db.execute("UPDATE fixture_link SET epoch=epoch+1")
        with self.assertRaises(PermissionError):
            self.bridge.prepare(claim, self.token)
        self.assertEqual(self.effects(), (0, 0, 0, 0))
