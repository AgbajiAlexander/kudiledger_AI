import re
import tempfile
import unittest
from pathlib import Path

from app.api.main import create_app
from app.db.migrations import migrate_legacy_database
from app.services.financial_authorization import FinancialCapability as Cap
from app.services.financial_authorization import require_financial_permission
from app.services.telemetry import StagingLedger


class TestFinancialAuthorization(unittest.TestCase):
    password = "SyntheticFinancePolicy123!"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "policy.sqlite"
        self.ledger = StagingLedger(self.path)
        self.owner = self.register("owner")
        self.other = self.register("other")
        self.staff = {role: self.register(role.lower()) for role in ("MANAGER", "CASHIER", "ACCOUNTANT", "UNASSIGNED")}
        with self.ledger.connect() as db:
            for account, _ in self.staff.values():
                db.execute("DELETE FROM memberships WHERE business_id = ?", (account["business_id"],))
                db.execute("DELETE FROM businesses WHERE id = ?", (account["business_id"],))
        migrate_legacy_database(self.path)
        self.default, self.other_branch = self.owner[0]["business_id"], self.other[0]["business_id"]
        self.branch = self.ledger.create_business("Synthetic secondary branch")
        with self.ledger.connect() as db:
            orgs = dict(db.execute("SELECT id, organization_id FROM branches"))
            self.org, self.other_org = orgs[self.default], orgs[self.other_branch]
            db.execute("INSERT INTO branches VALUES (?, ?, 0)", (self.branch, self.org))
            for role, (account, _) in self.staff.items():
                user = account["user_id"]
                db.execute("INSERT INTO organization_memberships VALUES (?, ?, 'MEMBER')", (self.org, user))
                if role != "UNASSIGNED":
                    db.execute("INSERT INTO branch_assignments VALUES (?, ?, ?, ?)", (self.org, self.branch, user, role))
            user = self.staff["MANAGER"][0]["user_id"]
            db.execute("INSERT INTO organization_memberships VALUES (?, ?, 'MEMBER')", (self.other_org, user))
            db.execute("INSERT INTO branch_assignments VALUES (?, ?, ?, 'ACCOUNTANT')",
                       (self.other_org, self.other_branch, user))
        self.foreign_customer = self.ledger.add_customer(self.owner[1], self.default, "Synthetic primary customer")
        self.foreign_sale = self.ledger.add_sale(self.owner[1], self.default, self.foreign_customer,
                                                "PRIMARY-REF", "10.01", "0", confirmed=True)

    def register(self, name):
        email = f"{name}@example.test"
        return self.ledger.register_owner(name, email, self.password), self.ledger.login(email, self.password)

    def test_policy_roles_and_scope_are_separate_from_legacy_authorization(self):
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            for capability in Cap:
                scope = require_financial_permission(db, self.owner[1], self.org, self.branch, capability)
                self.assertEqual((scope.user_id, scope.role, scope.branch_id, scope.organization_id),
                                 (self.owner[0]["user_id"], "OWNER", self.branch, self.org))
            allowed = {
                "MANAGER": {"customer.create", "sale.record", "report.daily", "recovery.change_own"},
                "CASHIER": {"customer.read", "sale.record", "repayment.record", "expense.record"},
                "ACCOUNTANT": {"receipt.read", "report.daily", "statement.read", "export.branch"},
                "UNASSIGNED": set(),
            }
            denied = {
                "MANAGER": {"adjustment.record", "reversal.record", "export.branch"},
                "CASHIER": {"receipt.read", "transaction.lookup", "report.daily", "adjustment.record", "reversal.record"},
                "ACCOUNTANT": {"sale.record", "repayment.record", "expense.record", "recovery.change_own"},
                "UNASSIGNED": {cap.value for cap in Cap},
            }
            for role, (_, token) in self.staff.items():
                for name in allowed[role]:
                    self.assertEqual(require_financial_permission(db, token, self.org, self.branch, Cap(name)).role, role)
                for name in denied[role]:
                    with self.assertRaises(PermissionError):
                        require_financial_permission(db, token, self.org, self.branch, Cap(name))
                with self.assertRaises(PermissionError):
                    require_financial_permission(db, token, self.org, self.default, Cap.CUSTOMER_READ)
            manager = self.staff["MANAGER"][1]
            self.assertEqual(require_financial_permission(db, manager, self.other_org,
                                                          self.other_branch, Cap.BRANCH_EXPORT).role, "ACCOUNTANT")
            for org, branch in ((self.other_org, self.branch), (self.org, self.other_branch)):
                with self.assertRaises(PermissionError):
                    require_financial_permission(db, manager, org, branch, Cap.CUSTOMER_READ)
            with self.assertRaises(PermissionError):
                require_financial_permission(db, self.other[1], self.org, self.branch, Cap.CUSTOMER_READ)

    def test_verified_branch_does_not_authorize_foreign_objects(self):
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            scope = require_financial_permission(db, self.staff["MANAGER"][1], self.org, self.branch, Cap.RECEIPT_READ)
            self.assertIsNone(self.ledger._find_transaction(db, scope.branch_id, "sale", self.foreign_sale, by_id=True))
            self.assertIsNone(self.ledger._find_transaction(db, scope.branch_id, "sale", "PRIMARY-REF"))
            with self.assertRaisesRegex(ValueError, "Customer not found"):
                self.ledger._balance_kobo(db, scope.branch_id, self.foreign_customer)

    def test_missing_mapping_malformed_roles_unknown_capabilities_and_inactive_sessions(self):
        account, token = self.register("unmapped")
        self.assertEqual([row["id"] for row in self.ledger.list_my_businesses(token)], [account["business_id"]])
        with self.ledger.connect() as db:
            with self.assertRaises(PermissionError):
                require_financial_permission(db, token, self.org, self.default, Cap.CUSTOMER_READ)
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(PermissionError):
                require_financial_permission(db, token, self.org, account["business_id"], Cap.CUSTOMER_READ)
            with self.assertRaises(PermissionError):
                require_financial_permission(db, self.owner[1], self.org, self.branch, "report.daily")
            with self.assertRaises(PermissionError):
                require_financial_permission(db, "inactive", self.org, self.branch, Cap.RECEIPT_READ)
            db.execute("PRAGMA ignore_check_constraints = ON")
            user, cashier = self.staff["CASHIER"]
            for invalid in ("OWNER", "cashier", "unexpected"):
                db.execute("UPDATE branch_assignments SET role=? WHERE user_id=?", (invalid, user["user_id"]))
                with self.assertRaises(PermissionError):
                    require_financial_permission(db, cashier, self.org, self.branch, Cap.CUSTOMER_READ)
            db.rollback()

    def test_revocation_is_visible_in_new_read_and_writer_transactions(self):
        user, token = self.staff["MANAGER"]
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode = WAL").fetchone()[0], "wal")
        with self.ledger.connect() as in_flight:
            in_flight.execute("BEGIN")
            require_financial_permission(in_flight, token, self.org, self.branch, Cap.CUSTOMER_READ)
            with self.ledger.connect() as revoking:
                revoking.execute("DELETE FROM branch_assignments WHERE organization_id=? AND user_id=?",
                                 (self.org, user["user_id"]))
                revoking.execute("DELETE FROM organization_memberships WHERE organization_id=? AND user_id=?",
                                 (self.org, user["user_id"]))
            # The existing reader retains the original authorized snapshot.
            require_financial_permission(in_flight, token, self.org, self.branch, Cap.CUSTOMER_READ)
            for start in ("BEGIN", "BEGIN IMMEDIATE"):
                with self.ledger.connect() as new:
                    new.execute(start)
                    with self.assertRaises(PermissionError):
                        require_financial_permission(new, token, self.org, self.branch, Cap.CUSTOMER_READ)
                    with self.assertRaises(PermissionError):
                        require_financial_permission(new, token, self.org, self.branch, Cap.SALE_RECORD)
                    self.assertEqual(require_financial_permission(
                        new, token, self.other_org, self.other_branch, Cap.CUSTOMER_READ).role, "ACCOUNTANT")
        cashier, cashier_token = self.staff["CASHIER"]
        with self.ledger.connect() as db:
            db.execute("DELETE FROM branch_assignments WHERE user_id=?", (cashier["user_id"],))
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            with self.assertRaises(PermissionError):
                require_financial_permission(db, cashier_token, self.org, self.branch, Cap.SALE_RECORD)

    def test_inventory_matches_live_owner_routes_and_adds_no_endpoint(self):
        app = create_app(self.path)
        prefix = "/api/v1/businesses/{business_id}"
        routes = {(method, route.path.removeprefix(prefix)) for route in app.routes
                  if route.path.startswith(prefix) for method in route.methods}
        doc = (Path(__file__).resolve().parents[1] / "docs/KLD-007D-financial-authorization.md").read_text(encoding="utf-8")
        documented = set(re.findall(r"^\| `(GET|POST|DELETE|PATCH|PUT) ([^\x60]+)` \|", doc, re.MULTILINE))
        self.assertEqual(documented, routes)
        self.assertEqual(len(routes), 27)
        self.assertFalse(any("/branches/{branch_id}/" in route.path and "/staff/" not in route.path
                             for route in app.routes))
