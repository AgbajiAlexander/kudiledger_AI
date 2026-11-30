import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.api import branch_writes
from app.api.branch_reads import PREFIX
from app.api.main import create_app
from app.operations.migration_reconciliation import FINANCIAL, _metrics, _row_digest
from app.operations.pilot import backup_database, restore_database
from app.services.telemetry import StagingLedger
from tests import customer_idempotency_harness as requests
from tests import replay_retention_harness as replay
from tests import test_branch_writes as fixtures
from tests.admission_crypto import sha


CHILD = """
import json, os, sys
from fastapi.testclient import TestClient
from app.api.branch_reads import PREFIX
from app.api.branch_writes import branch_write_router
from app.api.main import create_app
from app.services.telemetry import StagingLedger
from tests.customer_idempotency_harness import CustomerRequests

data = json.load(sys.stdin)
ledger = StagingLedger(data['database'])
policy = CustomerRequests(data['database'], data['source'], data['schema'], data['file_identity'])
phase = data['phase']
record = policy._record
create = ledger.create_customer
def create_or_interrupt(*args, **kwargs):
    if phase == 'before_customer':
        os._exit(31)
    return create(*args, **kwargs)
def record_or_interrupt(*args):
    if phase == 'before_record':
        os._exit(32)
    record(*args)
    if phase == 'before_commit':
        os._exit(33)
policy._record = record_or_interrupt
ledger.create_customer = create_or_interrupt
app = create_app(data['database'])
app.include_router(branch_write_router(ledger, customer_requests=policy))
@app.middleware('http')
async def lose_reply(request, call_next):
    response = await call_next(request)
    if phase == 'after_commit' and response.status_code == 201:
        os._exit(34)
    return response
with TestClient(app) as client:
    response = client.post(PREFIX.format(organization_id=data['org'], branch_id=data['branch']) + '/customers',
                           headers={'Authorization': 'Bearer ' + data['token'], 'Idempotency-Key': data['key']},
                           json={'name': data['name']})
print(json.dumps([response.status_code, response.json()]))
"""


class TestCustomerCreationIdempotency(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestGatedBranchWrites()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.path = self.fx.fx.path
        self.policy = requests.CustomerRequests._initialize(self.ledger)
        self.client = self.router(self.ledger, self.policy)

    def router(self, ledger, policy, *, financial_replay=None):
        app = create_app(ledger.database_path, require_https=False)
        app.include_router(branch_writes.branch_write_router(
            ledger, replay=financial_replay, customer_requests=policy,
        ))
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def post(self, key, name="Synthetic repeat", *, token=None, org=None, branch=None, client=None, headers=None):
        target = PREFIX.format(organization_id=org or self.fx.fx.org, branch_id=branch or self.fx.fx.branch)
        fields = [("Authorization", f"Bearer {self.fx.owner if token is None else token}")]
        if headers is not None:
            fields.extend(("Idempotency-Key", item) for item in headers)
        elif key is not None:
            fields.append(("Idempotency-Key", str(key)))
        return (client or self.client).post(target + "/customers", json={"name": name}, headers=fields)

    def issue(self):
        key = uuid4()
        self.policy.issue(self.ledger, key)
        return key

    def counts(self, ledger=None):
        with (ledger or self.ledger).connect() as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("customers", "synthetic_customer_requests"))

    def child(self, phase, key, name="Synthetic process"):
        data = {"phase": phase, "key": str(key), "name": name, "database": str(self.path),
                "source": self.policy.source_id, "schema": self.policy.schema_digest,
                "file_identity": self.policy.file_identity, "org": self.fx.fx.org,
                "branch": self.fx.fx.branch, "token": self.fx.owner}
        return subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(data), capture_output=True,
                              text=True, timeout=35, check=False)

    def created(self, key, name="Synthetic repeat", **kwargs):
        result = self.post(key, name, **kwargs)
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()["id"]

    def test_message_redelivery_conflict_and_same_name_distinct_keys(self):
        before = self.counts()
        key = self.issue()
        first = self.created(key, "  Synthetic repeat  ")
        # Simulate the transport dropping the first acknowledgement.
        with ThreadPoolExecutor(2) as executor:
            replies = list(executor.map(lambda _: self.post(key), range(2)))
        self.assertEqual([reply.json() for reply in replies], [{"id": first}] * 2)
        after_retry = self.counts()
        self.assertEqual(after_retry, tuple(value + 1 for value in before))
        changed = self.post(key, "Synthetic Repeat")
        self.assertEqual(changed.status_code, 409)
        self.assertNotIn(first, changed.text)
        other = self.created(self.issue())
        self.assertNotEqual(other, first)
        self.assertEqual(self.created(key), first)
        after = self.counts()
        self.assertEqual(after, tuple(value + 2 for value in before))
        self.evidence = {"request_key_commitment": sha(str(key)), "customer_id_commitment": sha(first),
                         "counts_before": list(before), "counts_after_same_key_retries": list(after_retry),
                         "counts_after_distinct_same_name_key": list(after),
                         "exact_replay": True, "changed_request_rejected": True}

    def test_header_and_legacy_customer_creation_contract(self):
        before = self.counts()
        key = self.issue()
        for headers in ([], ["not-a-uuid"], [str(key).upper()], [key.hex],
                        [str(UUID(int=0))], [str(key), str(key)], [str(key) + "," + str(key)]):
            self.assertEqual(self.post(None, headers=headers).status_code, 400)
        self.assertEqual(self.post(uuid4()).status_code, 409)
        self.assertEqual(self.counts(), before)
        url = f"/api/v1/businesses/{self.fx.fx.default}/customers"
        ids = []
        for _ in range(2):
            response = self.client.post(url, json={"name": "Synthetic legacy"},
                                        headers={"Authorization": f"Bearer {self.fx.owner}", "Idempotency-Key": str(key)})
            self.assertEqual(response.status_code, 201)
            ids.append(response.json()["id"])
        self.assertNotEqual(*ids)
        self.assertEqual(self.counts(), (before[0] + 2, before[1]))

    def test_operation_keys_are_shared_with_financial_recovery(self):
        folder = TemporaryDirectory(prefix="kld-customer-finance-integration-")
        self.addCleanup(folder.cleanup)
        policy = replay.ReplayRetention._initialize(self.ledger, Path(folder.name))
        client = self.router(self.ledger, self.policy, financial_replay=policy)
        customer_key = self.issue()
        self.created(customer_key, client=client)
        policy.issued.add(str(customer_key))
        before = self.counts()
        result = self.fx.request("POST", "/sales", client=client, attempt=customer_key, payload=self.fx.sale())
        self.assertEqual(result.status_code, 409)
        finance_key = policy.mint()
        saved = self.fx.request("POST", "/sales", client=client, attempt=finance_key, payload=self.fx.sale())
        self.assertEqual(saved.status_code, 201, saved.text)
        policy.archive(self.ledger, finance_key)
        self.assertEqual(self.post(finance_key, client=client).status_code, 409)
        with self.assertRaisesRegex(requests.CustomerRequestRejected, "KEY_CONFLICT"):
            self.policy.issue(self.ledger, finance_key)
        self.assertEqual(self.counts(), before)

    def test_cross_scope_live_revocation_expiry_and_capability(self):
        key = self.issue()
        first = self.created(key, token=self.fx.manager)
        before = self.counts()
        for kwargs, status in (
            ({"token": self.fx.cashier}, 409),
            ({"branch": self.fx.fx.default}, 409),
            ({"org": self.fx.fx.other_org, "branch": self.fx.fx.other_branch, "token": self.fx.fx.other[1]}, 409),
            ({"token": self.fx.fx.staff["ACCOUNTANT"][1]}, 403),
            ({"token": self.fx.fx.staff["UNASSIGNED"][1]}, 403),
            ({"token": ""}, 401),
        ):
            with self.subTest(status=status):
                outcome = self.post(key, **kwargs)
                self.assertEqual(outcome.status_code, status)
                self.assertNotIn(first, outcome.text)
        entered = Event()
        connect = self.ledger.connect

        def entering():
            entered.set()
            return connect()

        with self.ledger._using_connection(immediate=True) as db, ThreadPoolExecutor(1) as executor:
            with patch.object(self.ledger, "connect", side_effect=entering):
                retry = executor.submit(self.post, key, token=self.fx.manager)
                self.assertTrue(entered.wait(5))
                db.execute("DELETE FROM branch_assignments WHERE branch_id=? AND user_id=?",
                           (self.fx.fx.branch, self.fx.fx.staff["MANAGER"][0]["user_id"]))
                db.commit()
                denied = retry.result(timeout=10)
                self.assertEqual(denied.status_code, 403)
                self.assertNotIn(first, denied.text)
        with self.ledger.connect() as db:
            db.execute("UPDATE sessions SET expires_at=0")
        self.assertEqual(self.post(key).status_code, 403)
        self.assertEqual(self.counts(), before)

    def test_process_concurrent_identical_and_conflicting_unique_keys(self):
        before = self.counts()
        for names in (("Synthetic twins", "Synthetic twins"), ("Synthetic other", "Synthetic conflict")):
            key = self.issue()
            with ThreadPoolExecutor(2) as executor:
                processes = list(executor.map(lambda name: self.child("race", key, name), names))
            for process in processes:
                self.assertEqual(process.returncode, 0, process.stderr)
            outcomes = [json.loads(process.stdout.splitlines()[-1]) for process in processes]
            if names[0] == names[1]:
                self.assertEqual(outcomes[0], outcomes[1])
                self.assertEqual(outcomes[0][0], 201)
            else:
                self.assertCountEqual([status for status, _ in outcomes], [201, 409])
        self.assertEqual(self.counts(), tuple(value + 2 for value in before))

    def test_process_crash_and_restart_share_durable_result(self):
        for phase, exit_code in (("before_customer", 31), ("before_record", 32),
                                 ("before_commit", 33), ("after_commit", 34)):
            with self.subTest(phase=phase):
                key = self.issue()
                before = self.counts()
                failed = self.child(phase, key)
                self.assertEqual(failed.returncode, exit_code, failed.stderr)
                committed = tuple(value + 1 for value in before)
                self.assertEqual(self.counts(), committed if exit_code == 34 else before)
                first = self.child("restart", key)
                self.assertEqual(first.returncode, 0, first.stderr)
                status, result = json.loads(first.stdout.splitlines()[-1])
                self.assertEqual(status, 201)
                self.assertEqual(self.created(key, "Synthetic process"), result["id"])
                self.assertEqual(self.post(key, "Synthetic changed after restart").status_code, 409)
                self.assertEqual(self.counts(), committed)

    def test_queued_retry_checks_customer_link_and_writer_freeze(self):
        key = self.issue()
        customer_id = self.created(key)
        before = self.counts()
        for statement, parameters in (
            ("UPDATE customers SET name='Synthetic renamed' WHERE id=?", (customer_id,)),
            ("UPDATE synthetic_customer_source SET frozen=1", ()),
        ):
            with self.subTest(statement=statement):
                entered = Event()
                connect = self.ledger.connect

                def entering():
                    entered.set()
                    return connect()

                with self.ledger._using_connection(immediate=True) as db, ThreadPoolExecutor(1) as executor:
                    with patch.object(self.ledger, "connect", side_effect=entering):
                        held = executor.submit(self.post, key)
                        self.assertTrue(entered.wait(5))
                        db.execute(statement, parameters)
                        db.commit()
                        outcome = held.result(timeout=10)
                self.assertEqual(outcome.status_code, 409)
                self.assertNotIn(customer_id, outcome.text)
        self.assertEqual(self.counts(), before)

    def test_registry_faults_and_missing_or_moved_customer_fail_closed(self):
        for kind in ("delete", "move", "tamper", "missing_guard"):
            with self.subTest(kind=kind):
                key = self.issue()
                customer_id = self.created(key)
                with closing(sqlite3.connect(self.path)) as db, db:
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute("INSERT OR REPLACE INTO synthetic_customer_requests "
                                   "SELECT * FROM synthetic_customer_requests WHERE id=?", (str(key),))
                    if kind == "delete":
                        db.execute("DELETE FROM customers WHERE id=?", (customer_id,))
                    elif kind == "move":
                        db.execute("UPDATE customers SET business_id=? WHERE id=?", (self.fx.fx.default, customer_id))
                    else:
                        verb = "DELETE" if kind == "missing_guard" else "UPDATE"
                        name = "synthetic_customer_requests_" + verb
                        trigger = db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()[0]
                        db.execute(f"DROP TRIGGER {name}")
                        if kind == "missing_guard":
                            db.execute("DELETE FROM synthetic_customer_requests WHERE id=?", (str(key),))
                        else:
                            db.execute("UPDATE synthetic_customer_requests SET digest=? WHERE id=?", ("0" * 64, str(key)))
                        db.execute(trigger)
                before = self.counts()
                self.assertEqual(self.post(key).status_code, 409)
                self.assertEqual(self.counts(), before)
        key = self.issue()
        with patch.object(self.policy, "_record", side_effect=sqlite3.OperationalError("synthetic I/O")):
            before = self.counts()
            self.assertEqual(self.post(key).status_code, 503)
            self.assertEqual(self.counts(), before)
        with self.ledger.connect() as db:
            db.execute("DROP TABLE synthetic_customer_requests")
        self.assertEqual(self.post(key).status_code, 409)

    def test_unknown_schema_version_denies_new_and_exact_requests(self):
        used, unused = self.issue(), self.issue()
        self.created(used)
        before = self.counts()
        with self.ledger.connect() as db:
            db.execute("INSERT INTO kudiledger_schema_versions(version) VALUES (99)")
        self.assertEqual(self.post(used).status_code, 409)
        self.assertEqual(self.post(unused).status_code, 409)
        self.assertEqual(self.counts(), before)

    def test_restore_continuity_and_exact_kobo_history(self):
        fx = self.fx.fx
        existing, business = fx.foreign_customer, fx.default
        self.ledger.reverse_unpaid_sale(self.fx.owner, business, fx.foreign_sale, "REV", "Synthetic reversal", True)
        self.ledger.add_sale(self.fx.owner, business, existing, "CREDIT", "100.01", "20.01", True)
        self.ledger.add_repayment(self.fx.owner, business, existing, "REPAY", "5.01", True)
        self.ledger.adjust_customer_balance(self.fx.owner, business, existing, "ADJ", "-0.01", "Synthetic adj", True)
        with self.ledger.connect() as db:
            finances = {table: _row_digest(db, table) for table in FINANCIAL}
            metrics = _metrics(db)
        key = self.issue()
        original = self.created(key, "Synthetic primary customer", branch=business)
        self.assertNotEqual(original, existing)
        self.assertEqual(self.created(key, "Synthetic primary customer", branch=business), original)
        self.assertEqual(self.post(key, branch=business).status_code, 409)
        folder = TemporaryDirectory(prefix="kld-customer-backups-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        backup = root / "before.sqlite"
        backup_database(self.path, backup)
        before = self.policy.checkpoint_for(backup)
        restored = root / "restored.sqlite"
        restore_database(backup, restored, before.backup_sha256)
        replica = StagingLedger(restored)
        token = replica.login("owner@example.test", fx.password)
        restored_policy = requests.CustomerRequests(restored, self.policy.source_id, self.policy.schema_digest,
                                                    self.policy._identity(restored), restored_from=before.backup_sha256,
                                                    checkpoint=before)
        client = self.router(replica, restored_policy)
        self.assertEqual(self.created(key, "Synthetic primary customer", branch=business, token=token, client=client),
                         original)
        self.assertEqual(self.post(key, branch=business, token=token, client=client).status_code, 409)
        later_key = self.issue()
        later_customer = self.created(later_key, branch=business)
        later = root / "latest.sqlite"
        backup_database(self.path, later)
        latest = self.policy.checkpoint_for(later)
        restored_policy.checkpoint = latest
        original_counts = self.counts(replica)
        denied = self.post(later_key, branch=business, token=token, client=client)
        self.assertEqual(denied.status_code, 409)
        self.assertNotIn(later_customer, denied.text)
        self.assertEqual(self.counts(replica), original_counts)
        with replica.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM customers WHERE id=?", (later_customer,)).fetchone())
            self.assertEqual({table: _row_digest(db, table) for table in FINANCIAL}, finances)
            self.assertEqual(_metrics(db), metrics)
        self.assertEqual(replica.get_balance(token, business, existing).as_integer_ratio(), (3749, 50))
        self.evidence = {"balance_kobo": 7498, "before_financial_totals": metrics["financial"],
                         "after_financial_totals": metrics["financial"], "financial_rows_unchanged": True,
                         "exact_restore_replay": True, "post_backup_missing_key_denied": True,
                         "restored_counts": list(original_counts)}
