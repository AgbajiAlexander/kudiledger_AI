import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api import branch_writes
from app.api.main import create_app
from app.operations.mapping_catchup import fingerprint
from app.operations.pilot import backup_database, restore_database
from app.services.recovery import RecoveryNotFound
from app.services.telemetry import StagingLedger
from tests import replay_retention_harness as replay
from tests import test_branch_writes as fixtures
from tests.admission_crypto import canonical, sha


CHILD = """
import json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from app.api.branch_reads import PREFIX
from app.api.branch_writes import branch_write_router
from app.api.main import create_app
from app.services.telemetry import StagingLedger
from tests.replay_retention_harness import ReplayRetention, ReplayRejected

request = json.load(sys.stdin)
database = Path(request['database'])
ledger = StagingLedger(database)
policy = ReplayRetention(database, request['source'], request['archive_root'], issued=[request['attempt']])
phase = request['phase']
if phase == 'archive':
    try:
        policy.archive(ledger, request['attempt'], archive_id=request['archive_id'])
        print('archived')
    except ReplayRejected:
        print('rejected')
    raise SystemExit()
app = create_app(database)
app.include_router(branch_write_router(ledger, replay=policy))
real_record = policy.record
def interrupt(ledger, db, scope, attempt, kind, payload, transaction_id):
    if phase == 'before_evidence':
        os._exit(31)
    real_record(ledger, db, scope, attempt, kind, payload, transaction_id)
    if phase == 'before_commit':
        os._exit(32)
@app.middleware('http')
async def lose_reply(request, call_next):
    response = await call_next(request)
    if phase == 'after_commit' and response.status_code == 201:
        os._exit(33)
    return response
policy.record = interrupt
with TestClient(app) as client:
    response = client.post(PREFIX.format(organization_id=request['org'], branch_id=request['branch']) + '/sales',
                           params={'attempt_id': request['attempt']}, json=request['payload'],
                           headers={'Authorization': 'Bearer ' + request['token']})
raise SystemExit(response.status_code != 201)
"""


class TestDurableReplayRetention(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestGatedBranchWrites()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.ledger = self.fx.ledger
        self.database = self.fx.fx.path
        folder = TemporaryDirectory(prefix="kld-retained-replay-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.policy = replay.ReplayRetention._initialize(self.ledger, self.root)
        self.client = self.open_client(self.ledger, self.policy)

    def open_client(self, ledger, policy):
        app = create_app(ledger.database_path, require_https=False)
        app.include_router(branch_writes.branch_write_router(ledger, replay=policy))
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def post(self, attempt, payload, *, path="/sales", **kwargs):
        kwargs.setdefault("client", self.client)
        return self.fx.request("POST", path, attempt=attempt, payload=payload, **kwargs)

    def check(self, attempt, **kwargs):
        kwargs.setdefault("client", self.client)
        return self.fx.request("GET", f"/recovery/{attempt}", **kwargs)

    def counts(self, ledger=None):
        with (ledger or self.ledger).connect() as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("sales", "repayments", "expenses", "recovery_attempts", "synthetic_replay"))

    def commit(self, reference="ARCHIVE-SALE"):
        attempt = self.policy.mint()
        payload = self.fx.sale(reference)
        result = self.post(attempt, payload)
        self.assertEqual(result.status_code, 201, result.text)
        return attempt, payload, result.json()["id"]

    def child(self, phase, attempt, payload=None, archive_id=None):
        arguments = {"phase": phase, "attempt": str(attempt), "payload": payload,
                     "database": str(self.database), "source": self.policy.source_id,
                     "archive_root": str(self.root), "org": self.fx.fx.org, "branch": self.fx.fx.branch,
                     "token": self.fx.owner, "archive_id": str(archive_id)}
        child = subprocess.Popen([sys.executable, "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.kill)
        return child, json.dumps(arguments)

    def test_all_financial_types_replay_archived_commitment_without_active_payload(self):
        sale, sale_payload, sale_id = self.commit()
        expense, repayment = self.policy.mint(), self.policy.mint()
        expense_payload, repayment_payload = self.fx.expense(), self.fx.repayment()
        original = [(sale, sale_payload, "/sales", sale_id)]
        for attempt, payload, path in ((expense, expense_payload, "/expenses"),
                                       (repayment, repayment_payload, "/repayments")):
            saved = self.post(attempt, payload, path=path)
            self.assertEqual(saved.status_code, 201, saved.text)
            original.append((attempt, payload, path, saved.json()["id"]))
        before = self.counts()
        for attempt, payload, path, transaction in original:
            with self.subTest(path=path):
                archive = self.policy.archive(self.ledger, attempt)
                self.assertEqual(archive.manifest["count"], 1)
                with patch.object(replay, "_attempt", side_effect=AssertionError("active projection unavailable")):
                    self.assertEqual(self.check(attempt).json(), {"id": transaction, "status": "committed"})
                    self.assertEqual(self.post(attempt, payload, path=path).json(), {"id": transaction})
                    self.assertEqual(self.post(attempt, {**payload, "reference": "CONFLICT"}, path=path).status_code, 409)
                    money = "total" if path == "/sales" else "amount"
                    self.assertEqual(self.post(attempt, {**payload, money: "25.01"}, path=path).status_code, 409)
        self.assertEqual(self.post(sale, {**sale_payload, "total": "10.010"}).status_code, 400)
        self.assertEqual(self.post(sale, {**sale_payload, "total": "10.01", "paid": "0.00"}).json(), {"id": sale_id})
        self.assertEqual(self.post(sale, self.fx.expense(), path="/expenses").status_code, 409)
        self.assertEqual(self.counts(), before)
        self.evidence = {"archived_financial_types": len(original), "ledger_and_journal_counts": list(before),
                         "original_ids_returned": True, "changed_payloads_denied": True}

    def test_scope_live_revocation_and_unissued_uuid_fail_closed(self):
        self.assertEqual(self.post(uuid4(), self.fx.sale()).status_code, 409)
        attempt = self.policy.mint()
        payload = self.fx.sale("SCOPED-REPLAY")
        first = self.post(attempt, payload, token=self.fx.manager)
        self.assertEqual(first.status_code, 201, first.text)
        self.policy.archive(self.ledger, attempt)
        before = self.counts()
        self.assertEqual(self.post(attempt, payload, token=self.fx.cashier).status_code, 409)
        self.assertEqual(self.post(attempt, self.fx.sale(customer_id=self.fx.fx.foreign_customer),
                                   branch=self.fx.fx.default).status_code, 409)
        self.assertEqual(self.post(attempt, payload, org=self.fx.fx.other_org,
                                   branch=self.fx.fx.other_branch, token=self.fx.fx.other[1]).status_code, 409)
        entered = Event()
        connect = self.ledger.connect

        def observe():
            entered.set()
            return connect()

        with self.ledger._using_connection(immediate=True) as db, ThreadPoolExecutor(1) as executor:
            # Let the competing connection start before revocation commits.
            with patch.object(self.ledger, "connect", side_effect=observe):
                future = executor.submit(self.post, attempt, payload, token=self.fx.manager)
                self.assertTrue(entered.wait(5))
                db.execute("DELETE FROM branch_assignments WHERE organization_id=? AND branch_id=? AND user_id=?",
                           (self.fx.fx.org, self.fx.fx.branch, self.fx.fx.staff["MANAGER"][0]["user_id"]))
                db.commit()
                self.assertEqual(future.result(timeout=10).status_code, 403)
        self.assertEqual(self.counts(), before)

    def test_held_unresolved_and_legacy_cleanup_cannot_remove_or_relabel(self):
        attempt = self.policy.mint()
        default = self.fx.fx.default
        result = self.post(attempt, self.fx.sale("HELD-GATED", customer_id=self.fx.fx.foreign_customer),
                           branch=default)
        self.assertEqual(result.status_code, 201, result.text)
        legacy = self.ledger.prepare_recovery(self.fx.owner, self.fx.fx.default, "sale", {
            "customer_id": self.fx.fx.foreign_customer, "reference": "LEGACY-HOLD",
            "total": "0.01", "paid": "0", "confirmed": True,
        })["id"]
        with self.ledger.connect() as db:
            db.execute("INSERT INTO synthetic_replay_hold VALUES (?, 'legal')", (str(attempt),))
            db.execute("INSERT INTO synthetic_replay_hold VALUES (?, 'investigation')", (legacy,))
        for held in (str(attempt), legacy):
            with self.assertRaisesRegex(replay.ReplayRejected, "HELD_OR_UNRECONCILED"):
                self.policy.archive(self.ledger, held)
            with self.assertRaises(sqlite3.IntegrityError), self.ledger.connect() as db:
                db.execute("DELETE FROM recovery_attempts WHERE id=?", (held,))
        with self.assertRaises(sqlite3.IntegrityError), self.ledger.connect() as db:
            db.execute("UPDATE recovery_attempts SET payload='{}' WHERE id=?", (str(attempt),))
        with self.assertRaises(sqlite3.IntegrityError), self.ledger.connect() as db:
            db.execute("INSERT OR REPLACE INTO synthetic_replay SELECT * FROM synthetic_replay")
        with self.assertRaises(RecoveryNotFound):
            self.ledger.clear_recovery(self.fx.owner, default, str(attempt))
        self.assertEqual(self.check(attempt, branch=default).status_code, 200)

    def test_archive_and_guard_corruption_fail_closed(self):
        attempt, payload, _ = self.commit()
        archive = self.policy.archive(self.ledger, attempt)
        path = self.root / (archive.manifest["archive_id"] + ".json")
        wire = path.read_bytes()
        data = json.loads(wire)
        before = self.counts()
        for field in ("transaction_id", "organization_id", "branch_id", "commitment"):
            corrupt = json.loads(wire)
            corrupt["records"][0][field] = str(uuid4())
            path.write_bytes(canonical(corrupt))
            self.assertEqual(self.post(attempt, payload).status_code, 409)
        for changed in (wire[:-1], canonical({**data, "records": []}),
                        canonical({**data, "records": data["records"] * 2})):
            path.write_bytes(changed)
            self.assertEqual(self.check(attempt).status_code, 409)
        path.unlink()
        self.assertEqual(self.check(attempt).status_code, 409)
        path.write_bytes(wire)
        for field, value in (("source_id", str(uuid4())), ("version", 2), ("archive_id", str(uuid4()))):
            manifest = {**archive.manifest, field: value}
            self.policy.archives[archive.manifest["archive_id"]] = replay.ArchiveEvidence(manifest, sha(manifest))
            self.assertEqual(self.check(attempt).status_code, 409)
        self.policy.archives[archive.manifest["archive_id"]] = archive
        with self.ledger.connect() as db:
            db.execute("DROP TRIGGER synthetic_replay_UPDATE")
            db.execute("UPDATE synthetic_replay SET digest=? WHERE attempt_id=?", ("0" * 64, str(attempt)))
        self.assertEqual(self.check(attempt).status_code, 409)
        self.assertEqual(self.counts(), before)

    def test_archival_faults_leave_guard_and_active_evidence_in_place(self):
        for phase in ("prepare", "copy", "verify", "publish", "after_publish"):
            with self.subTest(phase=phase):
                attempt, payload, transaction = self.commit("ARCHIVE-" + phase)
                before = self.counts()
                target = {"prepare": ("_history", replay.ReplayRejected("fault")),
                          "copy": ("NamedTemporaryFile", OSError()),
                          "verify": ("verify_archive", replay.ReplayRejected("fault"))}.get(phase)
                if target:
                    with patch.object(replay, target[0], side_effect=target[1]):
                        with self.assertRaises((OSError, replay.ReplayRejected)):
                            self.policy.archive(self.ledger, attempt)
                else:
                    link = replay.os.link

                    def fail(source, destination):
                        if phase == "after_publish":
                            link(source, destination)
                        raise OSError("synthetic interrupted publication")

                    with patch.object(replay.os, "link", side_effect=fail):
                        with self.assertRaises(OSError):
                            self.policy.archive(self.ledger, attempt)
                with self.ledger.connect() as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM synthetic_replay_archive WHERE attempt_id=?",
                                                 (str(attempt),)).fetchone())
                self.assertEqual(self.post(attempt, payload).json(), {"id": transaction})
                self.assertEqual(self.counts(), before)

    def test_retries_race_with_archive_and_conflicting_payloads(self):
        attempt, payload, transaction = self.commit()
        before = self.counts()
        entered, release = Event(), Event()
        verify = replay.verify_archive

        def pause(*args):
            entered.set()
            if not release.wait(10):
                raise AssertionError("Archive barrier timed out")
            return verify(*args)

        with ThreadPoolExecutor(3) as executor, patch.object(replay, "verify_archive", side_effect=pause):
            archive = executor.submit(self.policy.archive, self.ledger, attempt)
            try:
                self.assertTrue(entered.wait(10))
                retry = executor.submit(self.post, attempt, payload)
                conflict = executor.submit(self.post, attempt, {**payload, "paid": "0.01"})
            finally:
                release.set()
            result = archive.result(timeout=10)
            self.assertEqual(retry.result(timeout=10).json(), {"id": transaction})
            self.assertEqual(conflict.result(timeout=10).status_code, 409)
        with ThreadPoolExecutor(2) as executor:
            responses = list(executor.map(lambda _: self.post(attempt, payload), range(2)))
        self.assertEqual([response.json() for response in responses], [{"id": transaction}] * 2)
        self.assertEqual(self.counts(), before)
        self.assertEqual(result.manifest["count"], 1)

    def test_two_processes_cannot_publish_same_archive(self):
        first, _, _ = self.commit("FIRST")
        second, _, _ = self.commit("SECOND")
        archive_id = uuid4()
        children = [self.child("archive", attempt, archive_id=archive_id) for attempt in (first, second)]
        for child, data in children:
            child.stdin.write(data)
            child.stdin.close()
            child.stdin = None
        outcomes = []
        for child, _ in children:
            out, err = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, err)
            outcomes.append(out.strip())
        self.assertCountEqual(outcomes, ["archived", "rejected"])
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM synthetic_replay_archive").fetchone()[0], 1)

    def test_financial_failures_and_read_only_lookup_have_no_effect(self):
        for name, method in (("before_posting", "require_new"), ("after_mutation", "record")):
            attempt = self.policy.mint()
            payload = self.fx.sale(name)
            before = self.counts()
            with patch.object(self.policy, method, side_effect=replay.ReplayRejected("fault")):
                self.assertEqual(self.post(attempt, payload).status_code, 409)
            self.assertEqual(self.counts(), before)
        attempt, payload, _ = self.commit()
        self.policy.archive(self.ledger, attempt)
        before = self.counts()
        with patch.object(replay, "verify_archive", side_effect=replay.ReplayRejected("fault")):
            self.assertEqual(self.check(attempt).status_code, 409)
            self.assertEqual(self.post(attempt, payload).status_code, 409)
        self.assertEqual(self.counts(), before)

    def test_archive_verification_serializes_with_deletion_and_new_post(self):
        attempt, _, _ = self.commit()
        new_attempt = self.policy.mint()
        before = self.counts()
        entered, release = Event(), Event()
        verify = replay.verify_archive

        def pause(*args):
            entered.set()
            if not release.wait(10):
                raise AssertionError("Archive barrier timed out")
            return verify(*args)

        def forbidden_deletion():
            with self.assertRaises(sqlite3.IntegrityError):
                with self.ledger._using_connection(immediate=True) as db:
                    db.execute("DELETE FROM recovery_attempts WHERE id=?", (str(attempt),))

        with ThreadPoolExecutor(3) as executor, patch.object(replay, "verify_archive", side_effect=pause):
            writing_archive = executor.submit(self.policy.archive, self.ledger, attempt)
            try:
                self.assertTrue(entered.wait(10))
                deletion = executor.submit(forbidden_deletion)
                mutation = executor.submit(self.post, new_attempt, self.fx.sale("AFTER-ARCHIVE"))
            finally:
                release.set()
            writing_archive.result(timeout=10)
            deletion.result(timeout=10)
            self.assertEqual(mutation.result(timeout=10).status_code, 201)
        after = self.counts()
        self.assertEqual((after[0], after[-2], after[-1]), (before[0] + 1, before[-2] + 1, before[-1] + 1))

    def test_process_termination_before_commit_and_after_lost_response(self):
        for phase, code in (("before_evidence", 31), ("before_commit", 32), ("after_commit", 33)):
            with self.subTest(phase=phase):
                attempt = self.policy.mint()
                payload = self.fx.sale("PROCESS-" + phase)
                before = self.counts()
                child, data = self.child(phase, attempt, payload)
                _, err = child.communicate(data, timeout=30)
                self.assertEqual(child.returncode, code, err)
                after_exit = self.counts()
                if code == 33:
                    self.assertEqual(after_exit[0], before[0] + 1)
                    self.assertEqual(after_exit[-2:], tuple(value + 1 for value in before[-2:]))
                    saved = self.check(attempt).json()["id"]
                    self.assertEqual(self.post(attempt, payload).json(), {"id": saved})
                    self.assertEqual(self.counts(), after_exit)
                else:
                    self.assertEqual(after_exit, before)
                    self.assertEqual(self.post(attempt, payload).status_code, 201)

    def test_restored_registry_requires_current_independent_history(self):
        fx = self.fx.fx
        customer, business = fx.foreign_customer, fx.default
        self.ledger.reverse_unpaid_sale(self.fx.owner, business, fx.foreign_sale, "REV", "Synthetic reversal", True)
        self.ledger.add_sale(self.fx.owner, business, customer, "CREDIT", "100.01", "20.01", True)
        self.ledger.add_repayment(self.fx.owner, business, customer, "REPAY", "5.01", True)
        self.ledger.adjust_customer_balance(self.fx.owner, business, customer, "ADJ", "-0.01", "Synthetic adj", True)
        before_attempt, before_payload, transaction = self.commit()
        self.policy.archive(self.ledger, before_attempt)
        backup = self.root / "before.sqlite"
        verified = backup_database(self.database, backup)
        prior = self.policy.checkpoint_for(backup)
        self.assertEqual(verified["sha256"], prior.backup_sha256)
        restored = self.root / "restored.sqlite"
        restore_database(backup, restored, prior.backup_sha256)
        replica = StagingLedger(restored)
        owner = replica.login("owner@example.test", fx.password)
        read_policy = replay.ReplayRetention(restored, self.policy.source_id, self.root, archives=self.policy.archives,
                                             checkpoint=prior, restored_from=prior.backup_sha256)
        client = self.open_client(replica, read_policy)
        self.assertEqual(self.post(before_attempt, before_payload, token=owner, client=client).json(), {"id": transaction})
        self.assertEqual(self.post(before_attempt, {**before_payload, "paid": "1"}, token=owner, client=client).status_code, 409)
        self.assertEqual(replica.get_balance(owner, business, customer).as_integer_ratio(), (3749, 50))
        before = self.counts(replica)
        later, later_payload, _ = self.commit("AFTER-BACKUP")
        self.policy.archive(self.ledger, later)
        latest = self.root / "latest.sqlite"
        backup_database(self.database, latest)
        current = self.policy.checkpoint_for(latest)
        read_policy.checkpoint = current
        read_policy.archives = dict(self.policy.archives)
        self.assertEqual(self.post(later, later_payload, token=owner, client=client).status_code, 409)
        self.assertEqual(self.check(later, token=owner, client=client).status_code, 409)
        read_policy.checkpoint = replace(current, backup_sha256=prior.backup_sha256)
        self.assertEqual(self.check(before_attempt, token=owner, client=client).status_code, 409)
        self.assertEqual(self.counts(replica), before)
        self.assertEqual(fingerprint(backup), prior.backup_sha256)
        self.evidence = {"balance_kobo": 7498, "archived_retry_returned_original": True,
                         "post_backup_effect_blocked": True, "backup_preserved": True}
