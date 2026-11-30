import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from app.conversation.durable import DurableConversation
from app.conversation.engine import DispatchOutcome, Envelope, MessageConflict, Route, State, _hash


NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
ROUTE = Route("account", "sender", "actor", "organization", "branch", "conversation")
OTHER = replace(ROUTE, conversation_id="other")


CHILD = """
import json, os, sys
from datetime import datetime
from app.conversation.durable import DurableConversation
from app.conversation.engine import DispatchOutcome, Envelope, Route, MessageConflict
data = json.load(sys.stdin)
now = datetime.fromisoformat(data["now"])
def dispatch(request):
    if data["stop"] == "dispatch":
        os._exit(35)
    return DispatchOutcome.ACKNOWLEDGED
store = DurableConversation(data["path"], data["source"], clock=lambda: now, dispatch=dispatch)
def interrupt(name, code, after=False):
    original = getattr(store, name)
    def call(*args):
        if after:
            original(*args)
        os._exit(code)
    setattr(store, name, call)
faults = {"before_draft": ("_store_draft", 31, False), "after_draft": ("_store_draft", 32, True),
          "receipt": ("_save_receipt", 33, True), "reservation": ("_dispatch_reserved", 34, False),
          "before_outcome": ("_record_outcome", 36, False), "after_outcome": ("_record_outcome", 37, True)}
if data["stop"] in faults:
    interrupt(*faults[data["stop"]])
try:
    reply = store.receive("synthetic-credential", Envelope(Route(**data["route"]), data["id"], data["text"], now))
    if data["stop"] == "after_receipt":
        os._exit(38)
    print(reply.state.value)
except MessageConflict:
    print("conflict")
"""


class TestDurableConversation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = NOW
        self.sink = Mock(return_value=DispatchOutcome.ACKNOWLEDGED)
        self.store = DurableConversation.initialize_fixture(self.root / "source.sqlite",
                                                            clock=lambda: self.now, dispatch=self.sink)
        for route, credential in ((ROUTE, "synthetic-credential"), (OTHER, "other-credential")):
            self.store.enroll_fixture(credential, route, {"customer", "sale", "repayment", "expense"})
        self.sql("INSERT INTO directory VALUES ('organization','branch','verified','Amina')")

    def sql(self, statement, args=()):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            return db.execute(statement, args).fetchall()

    def send(self, message, text, *, store=None, route=ROUTE, credential="synthetic-credential"):
        return (store or self.store).receive(credential, Envelope(route, message, text, self.now))

    def recover(self, message, store=None):
        return (store or self.store).recover("synthetic-credential", ROUTE, message)

    def reopen(self):
        return DurableConversation(self.store.path, self.store.source, clock=lambda: self.now, dispatch=self.sink)

    def child(self, message, text, stop=None):
        payload = {"path": str(self.store.path), "source": self.store.source, "now": self.now.isoformat(),
                   "route": asdict(ROUTE), "id": message, "text": text, "stop": stop}
        return subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(payload), capture_output=True,
                              text=True, timeout=20, check=False)

    def count(self, table):
        return self.sql(f"SELECT count(*) FROM {table}")[0][0]

    def test_scoped_messages_and_independent_provider_ids(self):
        first = self.send("same", "Add customer Amina")
        self.assertEqual(self.send("same", "Add customer Amina", store=self.reopen()), first)
        self.assertEqual(self.send("same", "Create customer Bisi", route=OTHER, credential="other-credential").state,
                         State.CONFIRMATION)
        with self.assertRaises(MessageConflict):
            self.send("same", "Create customer Bisi")
        for route in (replace(ROUTE, organization_id="foreign"), replace(ROUTE, branch_id="foreign"),
                      replace(ROUTE, sender_id="foreign"), OTHER):
            with self.assertRaises(PermissionError):
                self.send("same", "Add customer Amina", route=route)
        self.assertEqual(self.count("revisions"), 2)
        self.sink.assert_not_called()

    def test_immutable_revisions_edited_confirmation_and_no_ledger(self):
        first = self.send("draft", "Add customer Amina")
        second = self.send("edit", "edit Add customer Bisi")
        self.assertNotEqual(first.draft.commitment, second.draft.commitment)
        self.assertEqual(self.sql("SELECT revision FROM revisions ORDER BY revision"), [(1,), (2,)])
        self.assertEqual(self.send("old", "confirm " + first.draft.commitment).state, State.CONFIRMATION)
        self.assertFalse(self.recover("draft").confirmation_pending)
        result = self.send("yes", "confirm " + second.draft.commitment)
        self.assertEqual(result.state, State.CONFIRMED)
        self.assertIn("Synthetic dispatch acknowledged", result.text)
        self.assertEqual(self.send("yes", "confirm " + second.draft.commitment, store=self.reopen()), result)
        self.assertTrue(self.recover("yes").acknowledged)
        self.assertEqual(self.count("reservations"), 1)
        self.sink.assert_called_once()
        self.assertEqual(self.sink.call_args.args[0].draft.commitment, second.draft.commitment)
        self.assertEqual(self.sql("SELECT name FROM sqlite_schema WHERE name IN ('customers','sales','expenses')"), [])
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE revisions SET draft='{}'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE current SET state='awaiting_confirmation'")

    def test_live_permissions_and_customer_selection(self):
        draft = self.send("sale", "Amina buy goods for \u20a65,000.01. She pay \u20a62,000. Reference SALE.")
        self.assertEqual(dict(draft.draft.fields)["balance_kobo"], 300001)
        self.sql("DELETE FROM directory")
        with self.assertRaises(PermissionError):
            self.send("confirm", "yes")
        self.sql("INSERT INTO directory VALUES ('organization','branch','verified','Amina')")
        self.sql("UPDATE enrollment SET intents='[]' WHERE credential_digest=?", (
            _hash("synthetic-credential"),
        ))
        with self.assertRaises(PermissionError):
            self.send("confirm2", "yes")
        with self.assertRaises(PermissionError):
            self.recover("sale")
        self.assertEqual(self.count("reservations"), 0)
        self.sink.assert_not_called()

    def test_actual_process_crash_draft_and_receipt_are_atomic(self):
        for index, (phase, code) in enumerate((("before_draft", 31), ("after_draft", 32),
                                                ("receipt", 33), ("after_receipt", 38))):
            message = f"draft-{index}"
            process = self.child(message, "Add customer Amina", phase)
            self.assertEqual(process.returncode, code, process.stderr[-500:])
            status = self.recover(message, self.reopen())
            self.assertEqual(status is not None, code == 38)
            self.assertEqual(self.count("revisions"), index + int(code == 38))
            self.assertEqual(self.send(message, "Add customer Amina", store=self.reopen()).state, State.CONFIRMATION)
        self.sink.assert_not_called()

    def test_actual_process_crash_never_redispatches_a_reservation(self):
        for index, (phase, code) in enumerate((("reservation", 34), ("dispatch", 35),
                                                ("before_outcome", 36), ("after_outcome", 37))):
            with self.subTest(phase=phase):
                if index:
                    self.setUp()
                self.send("draft", "Add customer Amina")
                child = self.child("confirm", "yes", phase)
                self.assertEqual(child.returncode, code, child.stderr[-500:])
                reloaded = self.reopen()
                status = self.recover("confirm", reloaded)
                self.assertTrue(status.reserved)
                self.assertEqual(status.attempt_started, code != 34)
                self.assertEqual(status.acknowledged, code == 37)
                self.assertEqual(status.outcome_unknown, code != 37)
                expected = State.CONFIRMED if code == 37 else State.UNKNOWN
                self.assertEqual(self.send("confirm", "yes", store=reloaded).state, expected)
                self.assertEqual(self.count("reservations"), 1)
                self.sink.assert_not_called()

    def test_two_processes_same_message_conflict_and_confirmation(self):
        with ThreadPoolExecutor(2) as pool:
            for pairs, expected in (
                ([("draft", "Add customer Amina")] * 2, ["awaiting_confirmation"] * 2),
                ([("draft", "Add customer Bisi"), ("draft", "Add customer Amina")],
                 ["conflict", "awaiting_confirmation"]),
            ):
                results = list(pool.map(lambda args: self.child(*args), pairs))
                self.assertTrue(all(result.returncode == 0 for result in results))
                self.assertCountEqual([result.stdout.strip() for result in results], expected)
            confirmations = list(pool.map(lambda message: self.child(message, "yes"), ("yes1", "yes2")))
        self.assertTrue(all(item.returncode == 0 for item in confirmations))
        self.assertIn("confirmed", [item.stdout.strip() for item in confirmations])
        self.assertEqual(self.count("revisions"), 1)
        self.assertEqual(self.count("reservations"), 1)
        self.assertEqual(self.count("attempts"), 1)

    def test_queued_confirmation_rechecks_revocation_scope_and_expiry(self):
        for index, change in enumerate(("revocation", "scope", "expiry")):
            with self.subTest(change=change):
                if index:
                    self.setUp()
                self.send("draft", "Add customer Amina")
                entered = Event()
                transaction = self.store._transaction

                @contextmanager
                def observed(**kwargs):
                    entered.set()
                    with transaction(**kwargs) as db:
                        yield db

                with closing(sqlite3.connect(self.store.path)) as db, ThreadPoolExecutor(1) as pool:
                    db.execute("BEGIN IMMEDIATE")
                    with patch.object(self.store, "_transaction", observed):
                        pending = pool.submit(self.send, "confirm", "yes")
                        self.assertTrue(entered.wait(5))
                        try:
                            if change == "revocation":
                                db.execute("UPDATE enrollment SET enabled=0")
                            elif change == "scope":
                                db.execute("UPDATE enrollment SET route=? WHERE stream IN (SELECT stream FROM current)",
                                           (json.dumps(asdict(replace(ROUTE, branch_id="moved"))),))
                            else:
                                self.now += timedelta(minutes=11)
                        finally:
                            db.commit()
                        if change == "expiry":
                            self.assertEqual(pending.result(10).state, State.EXPIRED)
                        else:
                            with self.assertRaises(PermissionError):
                                pending.result(10)
                self.assertEqual(self.count("reservations"), 0)
                self.sink.assert_not_called()

    def test_concurrent_confirmation_cancellation_and_edit(self):
        for index, competing in enumerate(("cancel", "edit Add customer Bisi")):
            if index:
                self.setUp()
            original = self.send("draft", "Add customer Amina")
            with ThreadPoolExecutor(2) as pool:
                work = pool.submit(self.send, "change", competing, store=self.reopen())
                confirmation = pool.submit(self.send, "yes", "confirm " + original.draft.commitment)
                changed, confirmed = work.result(8), confirmation.result(8)
            self.assertLessEqual(self.count("reservations"), 1)
            if changed.state in {State.CANCELLED, State.CONFIRMATION}:
                self.assertNotEqual(confirmed.state, State.CONFIRMED)
            self.assertEqual(self.sink.call_count, self.count("reservations"))

    def test_synthetic_timeout_rejection_and_outcome_storage_failure(self):
        for index, outcome in enumerate((TimeoutError(), DispatchOutcome.REJECTED, DispatchOutcome.ACKNOWLEDGED)):
            if index:
                self.setUp()
            self.send("draft", "Add customer Amina")
            if isinstance(outcome, Exception):
                self.sink.side_effect = outcome
            else:
                self.sink.return_value = outcome
            if index == 2:
                with patch.object(self.store, "_record_outcome", side_effect=sqlite3.OperationalError("fixture")):
                    with self.assertRaises(sqlite3.OperationalError):
                        self.send("yes", "yes")
            else:
                expected = State.UNKNOWN if index == 0 else State.REJECTED
                self.assertEqual(self.send("yes", "yes").state, expected)
            status = self.recover("yes", self.reopen())
            self.assertTrue(status.attempt_started)
            self.assertFalse(status.acknowledged)
            self.assertEqual(status.outcome_unknown, index != 1)
            self.send("yes", "yes", store=self.reopen())
            self.sink.assert_called_once()

    def test_backup_requires_latest_witness_and_current_authority(self):
        self.send("draft", "Add customer Amina")
        self.send("yes", "yes")
        child = self.child("pending-draft", "Add customer Bisi")
        self.assertEqual(child.returncode, 0, child.stderr[-500:])
        revision = self.send("pending-draft", "Add customer Bisi")
        child = self.child("pending-confirm", "confirm " + revision.draft.commitment, "reservation")
        self.assertEqual(child.returncode, 34, child.stderr[-500:])
        backup = self.root / "backup.sqlite"
        prior = self.store.backup_fixture(backup)
        restored = DurableConversation(backup, prior.source, restored=prior, live_authority=self.store,
                                       dispatch=self.sink, clock=lambda: self.now)
        self.assertEqual(self.send("draft", "Add customer Amina", store=restored).state, State.CONFIRMATION)
        self.assertTrue(self.recover("yes", restored).acknowledged)
        self.assertTrue(self.recover("pending-confirm", restored).outcome_unknown)
        self.send("later", "Add customer Chidi", route=OTHER, credential="other-credential")
        latest = self.store.backup_fixture(self.root / "latest.sqlite")
        stale = DurableConversation(backup, prior.source, restored=latest, live_authority=self.store)
        with self.assertRaises(PermissionError):
            self.send("later", "Add customer Chidi", store=stale, route=OTHER, credential="other-credential")
        self.assertEqual(self.send("absent", "Add customer Chidi", store=restored).state, State.UNKNOWN)
        self.assertIsNone(self.recover("absent", restored))
        self.sql("UPDATE enrollment SET enabled=0")
        with self.assertRaises(PermissionError):
            self.recover("yes", restored)
        self.sink.assert_called_once()
