import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import branch_reads
from app.api.main import create_app
from app.services.authorization import LegacyScope
from app.services.telemetry import StagingLedger
from tests import test_financial_authorization as fixture_module


ROUTES = {
    "/customers": {"OWNER", "MANAGER", "CASHIER", "ACCOUNTANT"},
    "/customers/{customer_id}/balance": {"OWNER", "MANAGER", "CASHIER", "ACCOUNTANT"},
    "/customers/{customer_id}/repayments": {"OWNER", "MANAGER", "CASHIER", "ACCOUNTANT"},
    "/expenses": {"OWNER", "MANAGER", "ACCOUNTANT"},
    "/expenses/summary": {"OWNER", "MANAGER", "ACCOUNTANT"},
    "/customers/{customer_id}/statement": {"OWNER", "MANAGER", "ACCOUNTANT"},
    "/reports/daily": {"OWNER", "MANAGER", "ACCOUNTANT"},
}
CAPABILITIES = {
    "/customers": "customer.read",
    "/customers/{customer_id}/balance": "customer.read",
    "/customers/{customer_id}/repayments": "repayment.read",
    "/expenses": "expense.read",
    "/expenses/summary": "expense.read",
    "/customers/{customer_id}/statement": "statement.read",
    "/reports/daily": "report.daily",
}


class TestBranchReads(unittest.TestCase):
    def setUp(self):
        self.fx = fixture_module.TestFinancialAuthorization()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.customer = self.fx.foreign_customer
        self.owner = self.fx.owner[1]
        with self.ledger.connect() as db:
            db.execute("UPDATE branch_assignments SET branch_id=? WHERE organization_id=?",
                       (self.fx.default, self.fx.org))
        self.same_name = self.ledger.create_customer(self.fx.branch, "Synthetic primary customer")
        self.ledger.record_sale(self.fx.branch, self.same_name, "SECONDARY-SALE", "26.99", "0", confirmed=True)
        self.ledger.add_repayment(self.owner, self.fx.default, self.customer, "PRIVATE-REPAY-1", "1.01", confirmed=True)
        self.ledger.record_expense(self.owner, self.fx.default, "EXP-1", "Transport", "Private expense note",
                                   "0.01", confirmed=True)
        self.open = self.client(enable_synthetic_reads=True)
        self.closed = self.client()

    def client(self, *, enable_synthetic_reads=False):
        app = create_app(self.fx.path, require_https=False)
        if enable_synthetic_reads is True:
            app.include_router(branch_reads.branch_read_router(self.ledger))
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def get(self, client, token, route, *, org=None, branch=None, customer=None, params=None):
        base = branch_reads.PREFIX.format(organization_id=org or self.fx.org, branch_id=branch or self.fx.default)
        return client.get(base + route.format(customer_id=customer or self.customer),
                          headers={"Authorization": f"Bearer {token}", "X-Enable-Branch-Reads": "true"},
                          params=params or {"report_date": "2026-11-30"})

    def test_route_inventory_and_production_gate(self):
        registration = branch_reads.branch_read_router(self.ledger)
        self.assertEqual({r.path.removeprefix(branch_reads.PREFIX) for r in registration.routes}, ROUTES.keys())
        self.assertEqual(CAPABILITIES.keys(), ROUTES.keys())
        self.assertTrue(all(r.methods == {"GET"} for r in registration.routes))
        with patch.object(branch_reads, "require_financial_permission",
                          wraps=branch_reads.require_financial_permission) as authorize:
            for route, capability in CAPABILITIES.items():
                self.assertEqual(self.get(self.open, self.owner, route).status_code, 200)
                self.assertEqual(authorize.call_args.args[-1].value, capability)
        with patch.dict("os.environ", {"KUDILEDGER_ENABLE_BRANCH_READS": "1",
                                       "KUDILEDGER_LEGACY_SCOPE": "mapped_only"}):
            with patch.object(StagingLedger, "legacy_scope", LegacyScope.MAPPED_ONLY):
                closed = self.client()
                for route in ROUTES:
                    self.assertEqual(self.get(closed, self.owner, route).status_code, 404)
                    self.assertEqual(self.get(closed, self.fx.staff["MANAGER"][1], route).status_code, 404)
        self.assertFalse(any(path.startswith(branch_reads.PREFIX) for path in self.open.app.openapi()["paths"]))

    def test_every_route_has_explicit_role_coverage_and_approved_fields(self):
        identities = {"OWNER": self.owner, **{role: pair[1] for role, pair in self.fx.staff.items()}}
        for route, allowed in ROUTES.items():
            for role, token in identities.items():
                with self.subTest(route=route, role=role):
                    response = self.get(self.open, token, route)
                    self.assertEqual(response.status_code, 200 if role in allowed else 403, response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
        cashier = self.fx.staff["CASHIER"][1]
        repayments = self.get(self.open, cashier, "/customers/{customer_id}/repayments").json()
        self.assertEqual(set(repayments[0]), {"amount", "created_at"})
        self.assertNotIn("PRIVATE-REPAY-1", str(repayments))
        self.assertEqual(self.get(self.open, self.owner, "/customers/{customer_id}/balance").json(),
                         {"outstanding_balance": "9", "currency": "NGN"})
        expenses = self.get(self.open, self.fx.staff["ACCOUNTANT"][1], "/expenses").json()
        self.assertNotIn("description", expenses[0])
        self.assertNotIn("Private expense note", str(expenses))
        base = branch_reads.PREFIX.format(organization_id=self.fx.org, branch_id=self.fx.default)
        self.assertEqual(self.open.post(base + "/customers").status_code, 405)

    def test_all_routes_deny_foreign_branch_and_preserve_same_name_records(self):
        manager = self.fx.staff["MANAGER"][1]
        for route in ROUTES:
            for org, branch in ((self.fx.org, self.fx.branch), (self.fx.other_org, self.fx.default)):
                with self.subTest(route=route, branch=branch):
                    self.assertEqual(self.get(self.open, manager, route, org=org, branch=branch).status_code, 403)
        primary = self.get(self.open, self.owner, "/customers").json()
        secondary = self.get(self.open, self.owner, "/customers", branch=self.fx.branch).json()
        first, second = primary["customers"][0], secondary["customers"][0]
        self.assertEqual(first["name"], second["name"])
        self.assertEqual((first["id"], second["id"], first["outstanding_balance"], second["outstanding_balance"]),
                         (self.customer, self.same_name, "9", "26.99"))
        with self.assertLogs("kudiledger.operations", "INFO") as logs:
            for route in ("/customers/{customer_id}/balance", "/customers/{customer_id}/repayments",
                          "/customers/{customer_id}/statement"):
                response = self.get(self.open, manager, route, customer=self.same_name,
                                    params={"reference": "PRIVATE-REPAY-1"})
                self.assertEqual((response.status_code, response.json()), (404, {"detail": "Record not found"}))
            response = self.get(self.open, self.owner, "/customers/{customer_id}/repayments",
                                branch=self.fx.branch, customer=self.same_name,
                                params={"reference": "PRIVATE-REPAY-1"})
            self.assertEqual((response.status_code, response.json()), (200, []))
            response = self.get(self.open, self.owner, "/repayments/PRIVATE-REPAY-1", branch=self.fx.branch)
            self.assertEqual(response.status_code, 404)
        for value in (manager, self.same_name, self.fx.org, "PRIVATE-REPAY-1", "Synthetic primary customer"):
            self.assertNotIn(value, "\n".join(logs.output))

    def test_existing_sessions_lose_branch_or_membership_access(self):
        for role, remove_membership in (("CASHIER", False), ("MANAGER", True)):
            account, token = self.fx.staff[role]
            self.assertEqual(self.get(self.open, token, "/customers").status_code, 200)
            with self.ledger.connect() as db:
                db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?",
                           (self.fx.org, account["user_id"]))
                if remove_membership:
                    db.execute("DELETE FROM organization_memberships WHERE organization_id=? AND user_id=?",
                               (self.fx.org, account["user_id"]))
            self.assertTrue(self.ledger.is_active_session(token))
            for route in ROUTES:
                self.assertEqual(self.get(self.open, token, route).status_code, 403)

    def test_missing_mapping_and_partial_schema_fail_closed(self):
        account, token = self.fx.register("unmapped-read")
        for route in ROUTES:
            self.assertEqual(self.get(self.open, token, route, branch=account["business_id"]).status_code, 403)
        with self.ledger.connect() as db:
            db.execute("DROP TABLE branch_assignments")
        for route in ROUTES:
            self.assertEqual(self.get(self.open, self.owner, route).status_code, 403)

    def test_revoked_inflight_read_cannot_see_new_data(self):
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        token = self.fx.staff["MANAGER"][1]
        entered, resume = Event(), Event()
        original = branch_reads.require_financial_permission

        def pause(db, *args):
            scope = original(db, *args)
            if not entered.is_set():
                entered.set()
                if not resume.wait(10):
                    raise RuntimeError("Synthetic snapshot barrier timed out")
            return scope

        with patch.object(branch_reads, "require_financial_permission", pause), ThreadPoolExecutor(max_workers=1) as pool:
            prior = pool.submit(self.get, self.open, token, "/customers")
            try:
                self.assertTrue(entered.wait(5))
                with self.ledger.connect() as db:
                    db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?",
                               (self.fx.org, self.fx.staff["MANAGER"][0]["user_id"]))
                    db.execute("UPDATE customers SET name='Post-revocation value' WHERE id=?", (self.customer,))
                self.assertEqual(self.get(self.open, token, "/customers").status_code, 403)
            finally:
                resume.set()
            result = prior.result(timeout=10)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["customers"][0]["name"], "Synthetic primary customer")
