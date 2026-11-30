import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import contextmanager
import sqlite3
from threading import Event
from unittest.mock import patch
from uuid import UUID

from app.conversation.durable import DurableConversation
from app.conversation.engine import Envelope, MessageConflict, Route, State
from app.operations.pilot import backup_database
from tests.conversation_ledger_harness import (
    COMMITTED, REJECTED, UNKNOWN, ConversationLedgerFixture, PairedCheckpoint,
)
from tests.conversation_investigation_harness import (
    CONFLICT, CONTINUITY_UNKNOWN, UNRESOLVED, VERIFIED_COMMITTED, VERIFIED_REJECTED, InvestigationFixture,
)
from tests.customer_idempotency_harness import CustomerRequests
from tests.replay_retention_harness import ReplayRetention
from tests import test_financial_authorization as fixtures


CHILD = """
import json, os, sys
from datetime import datetime
from pathlib import Path
from app.conversation.durable import DurableConversation
from app.conversation.engine import Envelope, Route
from app.services.telemetry import StagingLedger
from tests.conversation_ledger_harness import ConversationLedgerFixture
from tests.customer_idempotency_harness import CustomerRequests
from tests.replay_retention_harness import ReplayRetention

data = json.load(sys.stdin)
now = datetime.fromisoformat(data["at"])
store = DurableConversation(data["store"], data["conversation_source"], clock=lambda: now)
ledger = StagingLedger(data["ledger"])
replay = ReplayRetention(data["ledger"], data["replay_source"], data["archives"])
customers = CustomerRequests(data["ledger"], data["customer_source"], data["schema"], data["identity"])
adapter = ConversationLedgerFixture(store, ledger, replay, customers)
from tests.conversation_investigation_harness import InvestigationFixture
investigation = InvestigationFixture(adapter)
def interrupt(obj, name, after):
    original = getattr(obj, name)
    def run(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        os._exit(43)
    setattr(obj, name, run)
faults = {
    "before-reserve": (store, "_save_receipt", True),
    "reserved": (store, "_dispatch_reserved", False),
    "before-issue": (customers, "issue", False),
    "issued": (customers, "issue", True),
    "before-commit": (customers, "create", True),
    "financial-precommit": (replay, "record", True),
    "financial-committed": (adapter, "_verify", False),
    "after-commit": (adapter, "_verify", False),
    "before-result": (adapter, "_persist", False),
    "after-result": (adapter, "_persist", True),
    "review-before": (investigation, "_insert", True),
    "review-after": (investigation, "decide", True),
}
if data["phase"] in faults:
    interrupt(*faults[data["phase"]])
if data.get("case"):
    result = investigation.decide(data["case"], data["token"], data["classification"], data["text"])
    print(result.classification)
else:
    result = adapter.receive(data["credential"], Envelope(Route(**data["route"]), data["message"], data["text"], now),
                             data["token"])
    print(result.state)
"""


class TestConversationLedger(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestFinancialAuthorization()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.root = Path(self.fx.path).parent
        self.now = datetime.now(timezone.utc)
        self.store = DurableConversation.initialize_fixture(self.root / "conversation.sqlite", clock=lambda: self.now)
        self.archives = self.root / "archives"
        self.archives.mkdir()
        self.replay = ReplayRetention._initialize(self.ledger, self.archives)
        self.customers = CustomerRequests._initialize(self.ledger)
        self.adapter = self.reopen()
        self.adapter.initialize()
        self.route, self.token = self.enroll("owner", self.fx.owner)
        self.customer = self.ledger.create_customer(self.fx.branch, "Amina")
        self.conversation_sql("INSERT INTO directory VALUES (?,?,?,?)",
                              (self.fx.org, self.fx.branch, self.customer, "Amina"))

    def reopen(self):
        return ConversationLedgerFixture(self.store, self.ledger, self.replay, self.customers)

    def enroll(self, label, account, *, org=None, branch=None):
        route = Route("synthetic", label, account[0]["user_id"], org or self.fx.org,
                      branch or self.fx.branch, label)
        self.store.enroll_fixture(label, route, {"customer", "sale", "repayment", "expense"})
        return route, account[1]

    def conversation_sql(self, statement, args=()):
        with self.store._transaction() as db:
            return db.execute(statement, args).fetchall()

    def send(self, message, text, *, adapter=None, route=None, token=None):
        route = route or self.route
        return (adapter or self.adapter).receive(route.sender_id, Envelope(route, message, text.replace("{N}", "\u20a6"), self.now),
                                                 self.token if token is None else token)

    def recover(self, message, *, adapter=None, route=None, token=None):
        route = route or self.route
        return (adapter or self.adapter).recover(route.sender_id, route, message, self.token if token is None else token)

    def counts(self):
        with self.ledger.connect() as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE business_id=?",
                                    (self.fx.branch,)).fetchone()[0]
                         for table in ("customers", "sales", "repayments", "expenses", "recovery_attempts"))

    def confirm(self, label, text, **options):
        draft = self.send(label, text, **options)
        self.assertEqual(draft.state, State.CONFIRMATION)
        return self.send(label + "-yes", "confirm " + draft.draft.commitment, **options)

    def child(self, route, token, message, phase=None, text="yes", **details):
        data = dict(store=str(self.store.path), ledger=str(self.fx.path), archives=str(self.archives),
                    conversation_source=self.store.source, replay_source=self.replay.source_id,
                    customer_source=self.customers.source_id, schema=self.customers.schema_digest,
                    identity=self.customers.file_identity, route=asdict(route), token=token,
                    credential=route.sender_id, message=message, phase=phase, at=self.now.isoformat(), text=text, **details)
        return subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(data), text=True, capture_output=True,
                              check=False, timeout=45)

    def test_customer_creation_exact_retry_and_distinct_namesakes(self):
        draft = self.send("first", "Add customer Amina")
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))
        text = "confirm " + draft.draft.commitment
        first = self.send("yes", text)
        self.assertEqual(first.state, COMMITTED)
        self.assertEqual(self.send("yes", text, adapter=self.reopen()), first)
        self.assertEqual(self.recover("yes"), first)
        with self.assertRaises(MessageConflict):
            self.send("yes", "no")
        with self.assertRaises(PermissionError):
            self.recover("yes", token=self.fx.other[1])
        second = self.confirm("second", "Add customer Amina")
        self.assertEqual(second.state, COMMITTED)
        self.assertNotEqual(first.original_id, second.original_id)
        self.assertEqual(self.counts(), (3, 0, 0, 0, 0))
        binding = self.conversation_sql("SELECT key FROM ledger_bindings")[0][0]
        self.assertEqual(UUID(binding).version, 4)

    def test_sale_repayment_exact_kobo_expense_and_ledger_rejection(self):
        sale = self.confirm("sale", "Amina bought goods for {N}100.01. She paid {N}20.02 reference S-1")
        self.assertEqual(sale.state, COMMITTED)
        repayment = self.confirm("pay", "Amina paid me {N}5.01 for her debt reference R-1")
        self.assertEqual(repayment.state, COMMITTED)
        rejected = self.confirm("extra", "Amina paid me {N}100 for her debt reference R-2")
        self.assertEqual(rejected.state, REJECTED)
        self.assertEqual(self.recover("extra-yes"), rejected)
        expense = self.send("expense", "I spent {N}10 on fuel reference E-1")
        self.assertEqual(expense.state, State.DETAILS)
        self.assertEqual(expense.draft.missing, ("description",))
        self.assertEqual(self.send("expense-yes", "yes").state, State.REJECTED)
        self.send("expense-cancel", "cancel")
        self.assertEqual(self.counts(), (1, 1, 1, 0, 2))
        with self.ledger.connect() as db:
            self.assertEqual(self.ledger._balance_kobo(db, self.fx.branch, self.customer), 7498)
            for table, column, result, reference in (
                ("sales", "sale_reference", sale, "S-1"), ("repayments", "repayment_reference", repayment, "R-1"),
            ):
                row = db.execute(f"SELECT {column},customer_id FROM {table} WHERE id=?",
                                 (result.original_id,)).fetchone()
                self.assertEqual(tuple(row), (reference, self.customer))
        self.assertEqual(self.recover("sale-yes"), sale)
        self.assertEqual(self.recover("pay-yes"), repayment)
        duplicate = self.confirm("sale-two", "Amina bought goods for {N}100.01. She paid {N}20.02 reference S-2")
        self.assertEqual(duplicate.state, COMMITTED)
        self.assertNotEqual(duplicate.original_id, sale.original_id)
        self.assertEqual(self.counts(), (1, 2, 1, 0, 3))

    def test_current_actor_scope_revocation_and_stale_directory(self):
        cashier, token = self.enroll("cashier", self.fx.staff["CASHIER"])
        draft = self.send("sale", "Amina bought goods for {N}10.01. She paid {N}0 reference CS",
                          route=cashier, token=token)
        self.assertEqual(draft.state, State.CONFIRMATION)
        original = self.adapter._post

        def revoke(*args):
            with self.ledger.connect() as db:
                db.execute("DELETE FROM branch_assignments WHERE user_id=? AND branch_id=?",
                           (cashier.actor_id, cashier.branch_id))
            return original(*args)

        with patch.object(self.adapter, "_post", side_effect=revoke), self.assertRaises(PermissionError):
            self.send("yes", "yes", route=cashier, token=token)
        with self.assertRaises(PermissionError):
            self.recover("yes", route=cashier, token=token)
        for label, org, branch, account in (
            ("wrong-org", self.fx.other_org, self.fx.branch, self.fx.owner),
            ("wrong-branch", self.fx.org, self.fx.other_branch, self.fx.owner),
            ("accountant", self.fx.org, self.fx.branch, self.fx.staff["ACCOUNTANT"]),
        ):
            route, session = self.enroll(label, account, org=org, branch=branch)
            with self.assertRaises(PermissionError):
                self.send("new", "Add customer Denied", route=route, token=session)
        manager, manager_token = self.enroll("expiry", self.fx.staff["MANAGER"])
        self.send("draft", "Add customer Expired", route=manager, token=manager_token)
        with self.ledger.connect() as db:
            db.execute("UPDATE sessions SET expires_at=1 WHERE user_id=?", (manager.actor_id,))
        with self.assertRaises(PermissionError):
            self.send("expired", "yes", route=manager, token=manager_token)
        self.send("before-removal", "Amina paid me {N}1 for her debt reference STALE")
        with self.ledger.connect() as db:
            db.execute("UPDATE customers SET name='Renamed' WHERE id=?", (self.customer,))
        with self.assertRaises(PermissionError):
            self.send("before-removal", "Amina paid me {N}1 for her debt reference STALE")
        with self.assertRaises(PermissionError):
            self.send("after-removal", "yes")
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_old_reply_denies_when_conversation_directory_access_is_withdrawn(self):
        phrase = "Amina bought goods for {N}10.01. She paid {N}0 reference S-P"
        self.send("draft", phrase)
        self.conversation_sql("DELETE FROM directory")
        with self.assertRaises(PermissionError):
            self.send("draft", phrase)
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_concurrent_process_confirmation_and_restart(self):
        self.send("draft", "Add customer Concurrent")
        with ThreadPoolExecutor(max_workers=2) as pool:
            work = [pool.submit(self.child, self.route, self.token, msg) for msg in ("one", "two")]
        outcomes = [item.result() for item in work]
        self.assertTrue(all(outcome.returncode == 0 for outcome in outcomes), [item.stderr for item in outcomes])
        self.assertEqual([item.stdout.strip() for item in outcomes].count(COMMITTED), 1)
        results = [self.recover(msg, adapter=self.reopen()) for msg in ("one", "two")]
        self.assertEqual(sum(result is not None and result.state == COMMITTED for result in results), 1)
        self.assertEqual(self.counts(), (2, 0, 0, 0, 0))

    def test_process_exit_boundaries_do_not_repeat_the_write(self):
        phases = ("before-reserve", "reserved", "before-issue", "issued", "before-commit",
                  "after-commit", "before-result", "after-result")
        committed = 0
        for phase in phases:
            with self.subTest(phase=phase):
                route, token = self.enroll(phase, self.fx.owner)
                self.send("draft", "Add customer Crash", route=route)
                run = self.child(route, token, "yes", phase)
                self.assertEqual(run.returncode, 43, run.stderr)
                if phase in phases[-3:]:
                    committed += 1
                observed = self.recover("yes", route=route, adapter=self.reopen())
                if phase == "before-reserve":
                    self.assertIsNone(observed)
                else:
                    expected = COMMITTED if phase in phases[-3:] else UNKNOWN
                    self.assertEqual(observed.state, expected)
                    self.assertEqual(self.send("yes", "yes", route=route, adapter=self.reopen()), observed)
                    self.assertEqual(self.recover("yes", route=route), observed)
                self.assertEqual(self.counts(), (1 + committed, 0, 0, 0, 0))

    def test_writer_and_branch_revocation_serialize(self):
        cashier, token = self.enroll("concurrent-cashier", self.fx.staff["CASHIER"])
        self.send("draft", "Amina bought goods for {N}1.01. She paid {N}0 reference RACE",
                  route=cashier, token=token)
        entered, release, revoking = Event(), Event(), Event()
        record = self.replay.record

        def pause(*args):
            record(*args)
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Revocation test did not release the writer")

        def revoke():
            with self.ledger.connect() as db:
                revoking.set()
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM branch_assignments WHERE user_id=? AND branch_id=?",
                           (cashier.actor_id, cashier.branch_id))

        with patch.object(self.replay, "record", side_effect=pause), ThreadPoolExecutor(max_workers=2) as pool:
            posting = pool.submit(self.send, "yes", "yes", route=cashier, token=token)
            try:
                self.assertTrue(entered.wait(8))
                changing = pool.submit(revoke)
                self.assertTrue(revoking.wait(8))
                self.assertFalse(changing.done())
            finally:
                release.set()
            changing.result(8)
            try:
                self.assertEqual(posting.result(8).state, COMMITTED)
            except PermissionError:
                # The write preceded revocation, while result disclosure observed the new policy.
                pass
        self.assertEqual(self.counts(), (1, 1, 0, 0, 1))
        with self.assertRaises(PermissionError):
            self.recover("yes", route=cashier, token=token)

    def test_customer_change_after_binding_blocks_queued_sale(self):
        self.send("draft", "Amina bought goods for {N}10.01. She paid {N}0 reference NEW-NAME")
        bound, resume = Event(), Event()
        bind = self.adapter._bind

        def pause(*args):
            key = bind(*args)
            bound.set()
            if not resume.wait(10):
                raise RuntimeError("Customer modification test did not release dispatch")
            return key

        with patch.object(self.adapter, "_bind", side_effect=pause), ThreadPoolExecutor() as pool:
            posting = pool.submit(self.send, "yes", "yes")
            try:
                self.assertTrue(bound.wait(8))
                with self.ledger.connect() as db:
                    db.execute("UPDATE customers SET name='Renamed' WHERE id=?", (self.customer,))
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                posting.result(8)
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))
        with self.assertRaises(PermissionError):
            self.recover("yes")

    def test_financial_process_exit_rolls_back_or_recovers_original_sale(self):
        for index, phase in enumerate(("financial-precommit", "financial-committed")):
            route, token = self.enroll(phase, self.fx.owner)
            self.send("draft", f"Amina bought goods for {{N}}10.01. She paid {{N}}0 reference CRASH-{index}", route=route)
            process = self.child(route, token, "yes", phase)
            self.assertEqual(process.returncode, 43, process.stderr)
            result = self.recover("yes", route=route, adapter=self.reopen())
            self.assertEqual(result.state, COMMITTED if index else UNKNOWN)
            self.assertEqual(self.send("yes", "yes", route=route, adapter=self.reopen()), result)
            self.assertEqual(self.counts(), (1, index, 0, 0, index))
            if index:
                with self.ledger.connect() as db:
                    self.assertEqual(db.execute("SELECT id FROM sales WHERE business_id=?",
                                                (route.branch_id,)).fetchone()[0], result.original_id)

    def test_bound_request_cannot_be_substituted_or_started_twice(self):
        self.send("draft", "Add customer Bound")
        dispatch = self.adapter._dispatch

        def inspect_binding(credential, route, message, token, request):
            fake = replace(request, draft=replace(request.draft, fields=(("name", "Substitute"),)))
            with self.assertRaises(PermissionError):
                self.adapter._bind(credential, route, message, token, fake)
            return dispatch(credential, route, message, token, request)

        with patch.object(self.adapter, "_dispatch", side_effect=inspect_binding):
            result = self.send("yes", "yes")
        self.assertEqual(result.state, COMMITTED)
        key = self.conversation_sql("SELECT key FROM ledger_bindings")[0][0]
        with self.assertRaises(PermissionError):
            self.adapter._post("owner", self.route, "yes", self.token, key)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT name FROM customers WHERE id=?", (result.original_id,)).fetchone()[0],
                             "Bound")
        self.assertEqual(self.counts(), (2, 0, 0, 0, 0))

    def test_reused_financial_key_cannot_claim_original_under_another_stream(self):
        sale_text = "Amina bought goods for {N}10.01. She paid {N}0 reference COLLISION"
        first = self.confirm("draft", sale_text)
        self.assertEqual(first.state, COMMITTED)
        occupied = self.conversation_sql("SELECT key FROM ledger_bindings")[0][0]
        other_store = DurableConversation.initialize_fixture(self.root / "other-conversation.sqlite",
                                                              clock=lambda: self.now)
        other = ConversationLedgerFixture(other_store, self.ledger, self.replay, self.customers)
        other.initialize()
        route = replace(self.route, conversation_id="other-source")
        other_store.enroll_fixture(route.sender_id, route, {"sale"})
        with other_store._transaction() as db:
            db.execute("INSERT INTO directory VALUES (?,?,?,?)",
                       (route.organization_id, route.branch_id, self.customer, "Amina"))
        with patch.object(self.replay, "mint", return_value=UUID(occupied)):
            result = self.confirm("draft", sale_text, adapter=other, route=route)
        self.assertEqual(result.state, UNKNOWN)
        self.assertIsNone(result.original_id)
        self.assertEqual(self.recover("draft-yes", adapter=other, route=route), result)
        self.assertEqual(self.recover("draft-yes"), first)
        self.assertEqual(self.counts(), (1, 1, 0, 0, 1))

    def expense_draft(self, label, phrase, reference, **options):
        pending = self.send(label, phrase, **options)
        self.assertEqual(pending.state, State.DETAILS)
        self.assertIn("description", pending.draft.missing)
        description = self.send(label + "-desc", "description Fuel for Amaka's generator", **options)
        if reference:
            self.assertEqual(description.draft.missing, ("reference",))
            return self.send(label + "-ref", "reference " + reference, **options)
        return description

    def test_expense_description_validation_and_revision_bound_confirmation(self):
        self.send("amount", "I spent {N}12.345 on fuel")
        invalid = self.send("zero", "I spent {N}0 on fuel")
        self.assertEqual(invalid.state, State.REJECTED)
        self.send("pending", "I spent {N}10.01 on fuel")
        for idx, value in enumerate(("", "  ", "ab", "hello\u2028world", "x" * 501)):
            with self.subTest(value=repr(value)[:35]):
                if len(value) > 500:
                    with self.assertRaises(ValueError):
                        self.send(f"bad-{idx}", "description " + value)
                else:
                    self.assertEqual(self.send(f"bad-{idx}", "description " + value).state, State.REJECTED)
        ready = self.expense_draft("pidgin", "I buy fuel {N}3,500.01 today", "FUEL-001")
        self.assertEqual(ready.state, State.CONFIRMATION)
        self.assertIn("FUEL-001", ready.text)
        revised = self.send("edit", "description Fuel for generator, Shop A")
        self.assertNotEqual(ready.draft.commitment, revised.draft.commitment)
        self.assertEqual(self.send("old", "confirm " + ready.draft.commitment).state, State.CONFIRMATION)
        self.assertEqual(self.send("bare", "yes").state, State.CONFIRMATION)
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))
        result = self.send("yes", "confirm " + revised.draft.commitment)
        self.assertEqual(result.state, COMMITTED)
        self.assertEqual(self.send("yes", "confirm " + revised.draft.commitment, adapter=self.reopen()), result)
        with self.ledger.connect() as db:
            row = db.execute("SELECT expense_reference,category,description,amount_kobo FROM expenses WHERE id=?",
                             (result.original_id,)).fetchone()
        self.assertEqual(tuple(row), ("FUEL-001", "fuel", "Fuel for generator, Shop A", 350001))
        duplicated = self.expense_draft("same", "I spent {N}1.02 on fuel reference FUEL-001", None)
        rejected = self.send("same-yes", "confirm " + duplicated.draft.commitment)
        self.assertEqual(rejected.state, REJECTED)
        self.assertEqual(self.counts(), (1, 0, 0, 1, 1))

    def test_expense_cancellation_expiry_revocation_and_scope(self):
        ready = self.expense_draft("cancel", "I spent {N}10.01 on rent reference RENT-A", None)
        self.send("no", "cancel")
        self.assertEqual(self.send("late", "confirm " + ready.draft.commitment).state, State.REJECTED)
        ready = self.expense_draft("expiry", "I spent {N}10.01 on rent reference RENT-B", None)
        self.now += timedelta(minutes=11)
        self.assertEqual(self.send("expired", "confirm " + ready.draft.commitment).state, State.EXPIRED)
        wrong, wrong_token = self.enroll("foreign", self.fx.staff["CASHIER"], branch=self.fx.default)
        with self.assertRaises(PermissionError):
            self.send("wrong", "I spent {N}10.01 on rent reference FOREIGN", route=wrong, token=wrong_token)
        cashier, token = self.enroll("expense-staff", self.fx.staff["CASHIER"])
        ready = self.expense_draft("revoked", "I spent {N}10.01 on rent reference RENT-C", None,
                                   route=cashier, token=token)
        with self.ledger.connect() as db:
            db.execute("UPDATE branch_assignments SET role='ACCOUNTANT' WHERE user_id=?", (cashier.actor_id,))
        with self.assertRaises(PermissionError):
            self.send("revoked-yes", "confirm " + ready.draft.commitment, route=cashier, token=token)
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_concurrent_confirmed_expense_and_commit_before_response_exit(self):
        draft = self.expense_draft("race", "I spent {N}1.02 on supplies reference RACE-E", None)
        command = "confirm " + draft.draft.commitment
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.child, self.route, self.token, msg, None, command) for msg in ("one", "two")]
        results = [job.result() for job in jobs]
        self.assertTrue(all(run.returncode == 0 for run in results), [run.stderr for run in results])
        self.assertEqual(sum(run.stdout.strip() == COMMITTED for run in results), 1)
        draft = self.expense_draft("commit", "I spent {N}10.01 on transport reference LOST-E", None)
        command = "confirm " + draft.draft.commitment
        run = self.child(self.route, self.token, "lost", "financial-committed", command)
        self.assertEqual(run.returncode, 43, run.stderr)
        result = self.recover("lost", adapter=self.reopen())
        self.assertEqual(result.state, COMMITTED)
        self.assertEqual(self.send("lost", command), result)
        with self.ledger.connect() as db:
            self.assertEqual(tuple(db.execute("SELECT expense_reference,amount_kobo FROM expenses WHERE id=?",
                                              (result.original_id,)).fetchone()), ("LOST-E", 1001))
        self.assertEqual(self.counts(), (1, 0, 0, 2, 2))

    def investigation(self):
        investigation = InvestigationFixture(self.adapter)
        investigation.initialize()
        return investigation

    def enroll_review(self, review, message, route=None, *, reveal=False, reviewer="ACCOUNTANT"):
        account, token = self.fx.staff[reviewer]
        case = review.enroll_case(route or self.route, message, account["user_id"],
                                  self.now + timedelta(minutes=5), reveal=reveal)
        return case, token

    def interrupted_customer(self, route, token, phase):
        self.send("new", "Add customer Example", route=route, token=token)
        run = self.child(route, token, "yes", phase)
        self.assertEqual(run.returncode, 43, run.stderr)

    def audit_count(self):
        return self.conversation_sql("SELECT COUNT(*) FROM investigation_audit")[0][0]

    def test_case_access_read_only_audit_and_fresh_contradictory_evidence(self):
        self.interrupted_customer(self.route, self.token, "after-commit")
        review = self.investigation()
        case, token = self.enroll_review(review, "yes")
        with self.assertRaises(PermissionError):
            review.inspect(case, self.token)
        with self.assertRaises(PermissionError):
            review.inspect(case, self.fx.other[1])
        with self.assertRaises(PermissionError):
            review.enroll_case(self.route, "yes", self.route.actor_id, self.now + timedelta(minutes=5))
        finding = review.inspect(case, token)
        self.assertEqual(finding.classification, VERIFIED_COMMITTED)
        self.assertIsNone(finding.original_id)
        self.assertEqual(self.audit_count(), 0)
        visible, visible_token = self.enroll_review(review, "yes", reveal=True, reviewer="MANAGER")
        original = self.recover("yes").original_id
        self.assertEqual(review.inspect(visible, visible_token).original_id, original)
        # A trusted corruption injection removes evidence immediately after a valid decision.
        confirmed = "confirm " + finding.evidence
        with self.assertRaises(ValueError):
            review.decide(case, token, UNRESOLVED, confirmed)
        self.assertEqual(review.decide(case, token, VERIFIED_COMMITTED, confirmed), finding)
        self.assertEqual(review.decide(case, token, VERIFIED_COMMITTED, confirmed), finding)
        self.assertEqual(self.audit_count(), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conversation_sql("DELETE FROM investigation_audit")
        with self.ledger.connect() as db:
            db.execute("DROP TRIGGER synthetic_conversation_links_no_delete")
            db.execute("DELETE FROM synthetic_conversation_links")
        restarted = InvestigationFixture(self.reopen())
        self.assertEqual(restarted.inspect(case, token).classification, CONFLICT)
        with self.assertRaises(ValueError):
            restarted.decide(case, token, VERIFIED_COMMITTED, confirmed)
        self.assertEqual(self.counts(), (2, 0, 0, 0, 0))

    def test_stored_outcome_cannot_override_missing_link_or_changed_customer_scope(self):
        result = self.confirm("sale", "Amina bought goods for {N}10.01. She paid {N}0 reference REVIEW-S")
        self.assertEqual(result.state, COMMITTED)
        review = self.investigation()
        case, token = self.enroll_review(review, "sale-yes")
        self.assertEqual(review.inspect(case, token).classification, VERIFIED_COMMITTED)
        with self.ledger.connect() as db:
            db.execute("UPDATE customers SET name='Changed' WHERE id=?", (self.customer,))
        self.assertEqual(review.inspect(case, token).classification, CONFLICT)
        with self.ledger.connect() as db:
            db.execute("UPDATE customers SET name='Amina' WHERE id=?", (self.customer,))
            db.execute("DROP TRIGGER synthetic_conversation_links_no_delete")
            db.execute("DELETE FROM synthetic_conversation_links")
        self.assertEqual(review.inspect(case, token).classification, CONFLICT)
        self.assertEqual(self.counts(), (1, 1, 0, 0, 1))

    def test_missing_evidence_unresolved_and_verified_rejection(self):
        review = self.investigation()
        for phase in ("reserved", "before-issue", "before-commit"):
            route, session = self.enroll(phase, self.fx.owner)
            self.interrupted_customer(route, session, phase)
            case, token = self.enroll_review(review, "yes", route)
            finding = review.inspect(case, token)
            self.assertEqual(finding.classification, UNRESOLVED)
            review.decide(case, token, UNRESOLVED, "confirm " + finding.evidence)
            self.assertEqual(self.send("other", "Add customer Disallowed", route=route).state, State.UNKNOWN)
        rejected = self.confirm("pay", "Amina paid me {N}1.02 for her debt reference NO-DEBT")
        self.assertEqual(rejected.state, REJECTED)
        case, token = self.enroll_review(review, "pay-yes")
        self.assertEqual(review.inspect(case, token).classification, VERIFIED_REJECTED)
        self.assertEqual(self.counts(), (1, 0, 0, 0, 0))

    def test_process_review_crash_replay_and_concurrent_conflicting_decision(self):
        self.interrupted_customer(self.route, self.token, "after-commit")
        review = self.investigation()
        case, token = self.enroll_review(review, "yes")
        finding = review.inspect(case, token)
        details = dict(case=case, classification=VERIFIED_COMMITTED, text="confirm " + finding.evidence)
        before = self.child(self.route, token, "yes", "review-before", **details)
        self.assertEqual(before.returncode, 43, before.stderr)
        self.assertEqual(self.audit_count(), 0)
        after = self.child(self.route, token, "yes", "review-after", **details)
        self.assertEqual(after.returncode, 43, after.stderr)
        self.assertEqual(self.audit_count(), 1)
        with ThreadPoolExecutor(2) as pool:
            valid = pool.submit(self.child, self.route, token, "yes", **details)
            invalid = pool.submit(self.child, self.route, token, "yes", **{**details, "classification": UNRESOLVED})
        self.assertEqual(valid.result().stdout.strip(), VERIFIED_COMMITTED)
        self.assertNotEqual(invalid.result().returncode, 0)
        self.assertEqual(self.audit_count(), 1)
        self.assertEqual(InvestigationFixture(self.reopen()).inspect(case, token), finding)
        self.assertEqual(self.counts(), (2, 0, 0, 0, 0))

    def test_queued_revoked_case_and_corrupted_audit(self):
        self.interrupted_customer(self.route, self.token, "reserved")
        review = self.investigation()
        case, token = self.enroll_review(review, "yes")
        finding = review.inspect(case, token)
        queued = Event()
        acquire = self.store._transaction

        @contextmanager
        def observe(**options):
            queued.set()
            with acquire(**options) as db:
                yield db

        with ThreadPoolExecutor() as pool:
            with acquire() as db, patch.object(self.store, "_transaction", side_effect=observe):
                work = pool.submit(review.decide, case, token, UNRESOLVED, "confirm " + finding.evidence)
                self.assertTrue(queued.wait(8))
                db.execute("UPDATE investigation_cases SET revoked=1 WHERE id=?", (case,))
            with self.assertRaises(PermissionError):
                work.result(8)
        self.assertEqual(self.audit_count(), 0)
        another, token = self.enroll_review(review, "yes")
        finding = review.inspect(another, token)
        review.decide(another, token, UNRESOLVED, "confirm " + finding.evidence)
        self.conversation_sql("DROP TRIGGER investigation_audit_no_update")
        self.conversation_sql("UPDATE investigation_audit SET digest='corrupted'")
        self.assertEqual(review.inspect(another, token).classification, CONFLICT)

    def test_restored_review_requires_latest_pair_and_current_grant(self):
        self.interrupted_customer(self.route, self.token, "after-commit")
        route, session = self.enroll("reserved", self.fx.owner)
        self.interrupted_customer(route, session, "reserved")
        review = self.investigation()
        committed, token = self.enroll_review(review, "yes", reveal=True)
        missing, _ = self.enroll_review(review, "yes", route)
        history, ledger, checkpoint = self.paired_copy("review-old")
        restored = self.restored(history, ledger, checkpoint)
        self.assertEqual(review.inspect(committed, token, history=restored).classification, CONTINUITY_UNKNOWN)
        finding = review.inspect(committed, token, history=restored, latest=checkpoint)
        self.assertEqual(finding.original_id, self.recover("yes").original_id)
        with self.ledger.connect() as db:
            db.execute("UPDATE customers SET name='Renamed' WHERE id=?", (finding.original_id,))
        self.assertEqual(review.inspect(committed, token, history=restored, latest=checkpoint).classification,
                         CONFLICT)
        with self.ledger.connect() as db:
            db.execute("UPDATE customers SET name='Example' WHERE id=?", (finding.original_id,))
        self.assertEqual(review.inspect(missing, token, history=restored, latest=checkpoint).classification, UNRESOLVED)
        change, _ = self.enroll("later", self.fx.owner)
        self.confirm("later", "Add customer Later", route=change)
        _, _, latest = self.paired_copy("review-latest")
        self.assertEqual(review.inspect(committed, token, history=restored, latest=latest).classification,
                         CONTINUITY_UNKNOWN)
        review.revoke_case(committed)
        with self.assertRaises(PermissionError):
            review.inspect(committed, token, history=restored, latest=checkpoint)

    def paired_copy(self, label):
        conversation = self.root / (label + "-conversation.sqlite")
        financial = self.root / (label + "-financial.sqlite")
        conversation_cp = self.store.backup_fixture(conversation)
        backup_database(self.fx.path, financial)
        return conversation, financial, PairedCheckpoint(conversation_cp, self.replay.checkpoint_for(financial),
                                                          self.customers.checkpoint_for(financial))

    def restored(self, conversation, financial, checkpoint):
        replica = financial
        store = DurableConversation(conversation, self.store.source, restored=checkpoint.conversation,
                                    live_authority=self.store, clock=lambda: self.now)
        replay = ReplayRetention(replica, self.replay.source_id, self.archives, archives=self.replay.archives,
                                 restored_from=checkpoint.replay.backup_sha256, checkpoint=checkpoint.replay)
        customers = CustomerRequests(replica, self.customers.source_id, self.customers.schema_digest,
                                     CustomerRequests._identity(replica), checkpoint=checkpoint.customer,
                                     restored_from=checkpoint.customer.backup_sha256)
        return ConversationLedgerFixture(store, self.ledger, replay, customers,
                                         checkpoint=checkpoint, live=self.adapter)

    def test_paired_restore_verifies_original_and_rejects_stale_or_mixed_points(self):
        first = self.confirm("first", "Amina bought goods for {N}10.01. She paid {N}0 reference BACKUP")
        customer = self.confirm("new", "Add customer Bisi")
        history, financial, before = self.paired_copy("before")
        restored = self.restored(history, financial, before)
        self.assertEqual(self.recover("first-yes", adapter=restored), first)
        self.assertEqual(self.recover("new-yes", adapter=restored), customer)
        self.assertEqual(self.send("x", "Add customer Closed", adapter=restored).state, State.UNKNOWN)
        self.confirm("later", "Amina paid me {N}1 for her debt reference AFTER")
        latest_history, latest_financial, latest = self.paired_copy("after")
        for old_history, old_financial in ((history, financial), (latest_history, financial),
                                           (history, latest_financial)):
            with self.subTest(history=old_history.name, financial=old_financial.name), \
                    self.assertRaises((PermissionError, ValueError)):
                adapter = self.restored(old_history, old_financial, latest)
                self.recover("first-yes", adapter=adapter)
        with self.ledger.connect() as db:
            db.execute("DELETE FROM sessions WHERE user_id=?", (self.route.actor_id,))
        with self.assertRaises(PermissionError):
            self.recover("first-yes", adapter=restored)
