import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api import branch_writes
from app.api.branch_reads import PREFIX
from app.api.main import create_app
from app.services.authorization import LegacyScope
from app.services.telemetry import StagingLedger
from tests import test_financial_authorization as fixtures


ROUTES = {("POST", path) for path in ("/customers", "/sales", "/repayments", "/expenses")}
ROUTES.add(("GET", "/recovery/{attempt_id}"))


class TestGatedBranchWrites(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestFinancialAuthorization()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.customer = self.ledger.create_customer(self.fx.branch, "Synthetic customer")
        self.owner = self.fx.owner[1]
        self.manager = self.fx.staff["MANAGER"][1]
        self.cashier = self.fx.staff["CASHIER"][1]
        self.open = self.client(synthetic=True)

    def client(self, *, synthetic=False):
        app = create_app(self.fx.path, require_https=False)
        if synthetic is True:
            app.include_router(branch_writes.branch_write_router(self.ledger))
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def request(self, method, path, *, token=None, org=None, branch=None, attempt=None, payload=None, client=None):
        url = PREFIX.format(organization_id=org or self.fx.org, branch_id=branch or self.fx.branch)
        return (client or self.open).request(
            method, url + path, params={"attempt_id": str(attempt or uuid4()), "enable": "true"},
            headers={"Authorization": f"Bearer {token or self.owner}", "X-Enable-Branch-Writes": "true"},
            json=payload,
        )

    def sale(self, reference="SYNTH-SALE", **overrides):
        return {"customer_id": self.customer, "reference": reference, "total": "10.01",
                "paid": "0", "confirmed": True, **overrides}

    def repayment(self, reference="SYNTH-PAY", **overrides):
        return {"customer_id": self.customer, "reference": reference, "amount": "0.01", "confirmed": True, **overrides}

    def expense(self, **overrides):
        return {"category": "Travel", "description": "Synthetic secret note", "reference": "SYNTH-EXP",
                "amount": "1.01", "confirmed": True, **overrides}

    def test_normal_app_has_no_write_recovery_or_read_mount(self):
        ids = {(method, route.path.removeprefix(PREFIX))
               for route in branch_writes.branch_write_router(self.ledger).routes for method in route.methods}
        self.assertEqual(ids, ROUTES)
        with patch.dict("os.environ", {"KUDILEDGER_ENABLE_BRANCH_WRITES": "1"}):
            with patch.object(StagingLedger, "legacy_scope", LegacyScope.MAPPED_ONLY):
                closed = self.client()
                for method, path in ROUTES | {("GET", "/customers")}:
                    for token in (self.owner, self.manager):
                        self.assertEqual(self.request(method, path.format(attempt_id=uuid4()),
                                                      client=closed, token=token).status_code, 404)

    def test_roles_scope_and_exact_money(self):
        for index, token in enumerate((self.owner, self.manager, self.cashier)):
            self.assertEqual(self.request("POST", "/customers", token=token, payload={"name": "Synthetic"}).status_code, 201)
            self.assertEqual(self.request("POST", "/sales", token=token, payload=self.sale(f"S-{index}")).status_code, 201)
            self.assertEqual(self.request("POST", "/repayments", token=token,
                                          payload=self.repayment(f"P-{index}")).status_code, 201)
            self.assertEqual(self.request("POST", "/expenses", token=token,
                                          payload=self.expense(reference=f"E-{index}")).status_code, 201)
        for role in ("ACCOUNTANT", "UNASSIGNED"):
            token = self.fx.staff[role][1]
            for path, payload in (("/sales", self.sale()), ("/repayments", self.repayment()),
                                  ("/expenses", self.expense()), ("/customers", {"name": "Denied"})):
                self.assertEqual(self.request("POST", path, token=token, payload=payload).status_code, 403)
        for org, branch in ((self.fx.other_org, self.fx.branch), (self.fx.org, self.fx.default)):
            denied = self.request("POST", "/sales", org=org, branch=branch, token=self.cashier, payload=self.sale())
            self.assertEqual((denied.status_code, denied.json()), (403, {"detail": "Access denied"}))
        with self.ledger.connect() as db:
            self.assertEqual(self.ledger._balance_kobo(db, self.fx.branch, self.customer), 3000)
            self.assertEqual(db.execute("SELECT SUM(amount_kobo) FROM expenses").fetchone()[0], 303)

    def test_rejections_do_not_leave_rows_or_leak_foreign_identifiers(self):
        for payload, status in (
            (self.sale(total="-1"), 400), (self.sale(total="1.001"), 400),
            (self.sale(confirmed=False), 400), (self.sale(total=1), 422),
            (self.sale(role="OWNER"), 422), (self.sale(customer_id=self.fx.foreign_customer), 400),
        ):
            result = self.request("POST", "/sales", payload=payload)
            self.assertEqual(result.status_code, status, result.text)
            self.assertNotIn(self.fx.foreign_customer, result.text)
        self.assertEqual(self.request("POST", "/repayments", payload=self.repayment(amount="100")).status_code, 400)
        self.assertEqual(self.request("POST", "/repayments",
                                      payload=self.repayment(customer_id=self.fx.foreign_customer)).status_code, 400)
        with self.assertLogs("kudiledger.operations", "INFO") as logs:
            denied = self.request("POST", "/expenses", token=self.fx.staff["ACCOUNTANT"][1], payload=self.expense())
            self.assertEqual((denied.status_code, denied.json()), (403, {"detail": "Access denied"}))
        for private in (self.fx.staff["ACCOUNTANT"][1], self.fx.org, "Synthetic secret note", "SYNTH-EXP"):
            self.assertNotIn(private, "\n".join(logs.output))
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recovery_attempts").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sales WHERE business_id=?", (self.fx.branch,)).fetchone()[0], 0)

    def test_lost_response_snapshot_replay_and_foreign_attempt(self):
        attempt = uuid4()
        first = self.request("POST", "/sales", token=self.manager, attempt=attempt, payload=self.sale())
        self.assertEqual(first.status_code, 201)
        restarted = self.client(synthetic=True)
        path = f"/recovery/{attempt}"
        replay = self.request("POST", "/sales", token=self.manager, attempt=attempt,
                              payload=self.sale(), client=restarted)
        self.assertEqual(replay.json(), first.json())
        check = self.request("GET", path, token=self.manager, client=restarted)
        self.assertEqual(check.json(), {**first.json(), "status": "committed"})
        self.assertEqual(self.request("GET", path, token=self.cashier).status_code, 404)
        self.assertEqual(self.request("GET", path, branch=self.fx.default).status_code, 404)
        self.assertEqual(self.request("GET", path, token=self.fx.other[1], org=self.fx.other_org,
                                      branch=self.fx.other_branch).status_code, 404)
        self.assertEqual(self.request("GET", f"/recovery/{uuid4()}", token=self.manager).status_code, 404)
        self.assertEqual(self.request("POST", "/sales", token=self.manager,
                                      attempt=attempt, payload=self.sale(total="11")).status_code, 409)
        self.assertEqual(self.request("POST", "/sales", token=self.manager, payload=self.sale()).status_code, 400)
        paid = self.request("POST", "/repayments", token=self.manager, payload=self.repayment())
        self.assertEqual(paid.status_code, 201)
        self.assertEqual(self.request("POST", "/repayments", token=self.manager, payload=self.repayment()).status_code, 400)
        with self.ledger.connect() as db:
            db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?",
                       (self.fx.org, self.fx.staff["MANAGER"][0]["user_id"]))
        self.assertTrue(self.ledger.is_active_session(self.manager))
        self.assertEqual(self.request("GET", path, token=self.manager).status_code, 403)
        self.assertEqual(self.request("POST", "/sales", attempt=attempt, token=self.manager, payload=self.sale()).status_code, 403)
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            self.assertEqual(branch_writes.verify_gated_attempt_snapshot(
                self.ledger, db, self.fx.org, self.fx.branch, attempt), check.json())
            self.assertEqual(self.ledger._balance_kobo(db, self.fx.branch, self.customer), 1000)

    def test_concurrent_duplicates_and_forced_journal_rollback(self):
        attempt = uuid4()
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda _: self.request("POST", "/sales", attempt=attempt, payload=self.sale()), range(2)))
        self.assertEqual([answer.status_code for answer in answers], [201, 201])
        self.assertEqual(answers[0].json(), answers[1].json())
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda _: self.request("POST", "/sales", payload=self.sale("OTHER-SALE")), range(2)))
        self.assertCountEqual([answer.status_code for answer in answers], [201, 400])
        with self.ledger.connect() as db:
            db.execute("""CREATE TRIGGER synthetic_failure BEFORE INSERT ON recovery_attempts
                          BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        self.assertEqual(self.request("POST", "/expenses", payload=self.expense()).status_code, 500)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM expenses").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM recovery_attempts").fetchone()[0], 2)

    def test_queued_write_rechecks_after_membership_revocation(self):
        queued = Event()
        # Observe the actual BEGIN IMMEDIATE statement through SQLite's trace hook.
        connect = self.ledger.connect

        @contextmanager
        def observe():
            with connect() as db:
                db.set_trace_callback(lambda sql: queued.set() if sql == "BEGIN IMMEDIATE" else None)
                yield db

        account = self.fx.staff["CASHIER"][0]
        attempt = uuid4()
        with connect() as db, ThreadPoolExecutor(max_workers=1) as pool:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?", (self.fx.org, account["user_id"]))
            db.execute("DELETE FROM organization_memberships WHERE organization_id=? AND user_id=?",
                       (self.fx.org, account["user_id"]))
            with patch.object(self.ledger, "connect", observe):
                future = pool.submit(self.request, "POST", "/sales", attempt=attempt, token=self.cashier, payload=self.sale())
                try:
                    self.assertTrue(queued.wait(5))
                finally:
                    db.commit()
                self.assertEqual(future.result(timeout=10).status_code, 403)
        self.assertTrue(self.ledger.is_active_session(self.cashier))
        self.assertEqual(self.request("GET", f"/recovery/{attempt}", token=self.cashier).status_code, 403)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recovery_attempts").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sales WHERE business_id=?", (self.fx.branch,)).fetchone()[0], 0)
