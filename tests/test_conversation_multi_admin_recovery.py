import concurrent.futures
import json
import shutil
import sqlite3
import subprocess
import sys
import unittest
from datetime import timedelta
from uuid import uuid4

from app.conversation.durable import _file_digest
from tests import test_conversation_cross_host_recovery as fixtures
from tests.admission_crypto import sha
from tests.conversation_archive_restoration import EpochEmergency, RestorationAudit, prepare_restoration
from tests.conversation_cross_host_recovery import ExternalArchive
from tests.conversation_cross_host_trust import (
    AUDIT, DISABLE, QUORUM, RECOVERY_REQUIRED, STALE, TRANSITION, UNAVAILABLE, disable_claim, root_claim,
)
from tests.conversation_custody import database
from tests.conversation_identity import ZERO, IdentityRegistry, VerificationError, wire
from tests.conversation_sandbox_recovery import Continuity


RESTORE_CHILD = """
import json, os, sys
from datetime import datetime
from tests.conversation_archive_restoration import RestorationAudit
d = json.load(sys.stdin)
audit = RestorationAudit(d["path"], d["anchor"], d["private"], lambda: datetime.fromisoformat(d["time"]))
if d["phase"] == "before":
    save = audit._insert
    def stop(*args):
        save(*args)
        os._exit(91)
    audit._insert = stop
audit.append(d["approval"], d["expected"])
os._exit(92)
"""

EPOCH_CHILD = """
import json, os, sys
from datetime import datetime
from tests.conversation_archive_restoration import EpochEmergency
from tests.conversation_cross_host_recovery import ExternalArchive, Observer, RootCeremony
from tests.conversation_custody import CustodyReader, Trust, Witness
from tests.conversation_evidence_export import ManagedWitness
from tests.conversation_identity import IdentityRegistry
from tests.conversation_sandbox_recovery import Continuity
d = json.load(sys.stdin)
now = lambda: datetime.fromisoformat(d["time"])
anchor, policy, paths = d["anchor"], d["policy"], d["paths"]
archive = ExternalArchive(paths["archive"], anchor, None, now)
state = archive.current(anchor["head"])
registry = IdentityRegistry(paths["registry"], bytes.fromhex(anchor["root"]), bytes.fromhex(anchor["recovery"]),
                            paths["root_key"], epochs=state.epochs)
keys, source = policy["legacy"], policy["sources"]
trust = Trust(keys["identity"], bytes.fromhex(keys["producer"]), bytes.fromhex(keys["custodian"]),
              source["conversation"], source["replay"], source["customer"])
custody = CustodyReader(paths["custody"], trust, Witness(paths["legacy_witness"], trust).latest)
witness = ManagedWitness(paths["managed"], None, registry.reader(), lambda: policy)
continuity = Continuity(registry.reader(), witness, custody, paths["producer"])
observer = Observer(None, anchor, continuity, None, now)
ceremony = RootCeremony(archive, observer)
audit = EpochEmergency(registry, continuity, now, ceremony, anchor["head"])
observer.emergency = audit
if d["phase"] == "before":
    save = audit._insert
    def stop(*args):
        save(*args)
        os._exit(91)
    audit._insert = stop
getattr(audit, d["step"])(d["incident"], policy, *d["args"])
os._exit(92)
"""


class TestMultiAdminRecovery(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestCrossHostRootRecovery()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.initial()
        self.audit = RestorationAudit(self.fx.path / "restore-audit.sqlite", self.fx.anchor,
                                      self.fx.archive.private, lambda: self.fx.now)
        self.audit.initialize()
        self.before = _file_digest(self.fx.ledger)

    def tearDown(self):
        self.assertEqual(_file_digest(self.fx.ledger), self.before)

    def candidate(self, name="staged"):
        return ExternalArchive(self.fx.path / (name + ".sqlite"), self.fx.anchor,
                               self.fx.archive.private, lambda: self.fx.now)

    def proposal(self, candidate, incident, pin=None):
        return prepare_restoration(self.fx.ceremony, candidate, self.fx.policy,
                                   self.fx.head if pin is None else pin, incident)

    def restore_child(self, proposal, phase, expected=ZERO):
        data = {"path": str(self.audit.path), "anchor": self.fx.anchor, "private": str(self.audit.private),
                "time": self.fx.now.isoformat(), "phase": phase, "expected": expected, "approval": proposal}
        self.process(RESTORE_CHILD, data, 91 if phase == "before" else 92)

    def process(self, code, data, status):
        result = subprocess.run([sys.executable, "-c", code], input=json.dumps(data), text=True,
                                capture_output=True, check=False, timeout=60)
        self.assertEqual(result.returncode, status, result.stderr)

    def test_loss_staged_restoration_then_root_recovery_and_historical_verification(self):
        f = self.fx
        historical = f.fx.export(f.environment.grant, f.environment.ack)
        historical_policy = f.policy.copy()
        staged = self.candidate()
        shutil.copyfile(f.archive.path, staged.path)
        originals = f.archive.path.with_suffix(".withheld")
        f.archive.path.rename(originals)
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            f.declared()
        incident = str(uuid4())
        proposal = self.proposal(staged, incident)
        with self.assertRaisesRegex(VerificationError, AUDIT):
            self.audit.admit(f.ceremony, staged, f.policy, f.head, incident, ZERO)
        event = self.audit.append(proposal, ZERO)
        state = self.audit.admit(f.ceremony, staged, f.policy, f.head, incident, sha(event))
        self.assertEqual(state.head, f.head)
        f.archive = f.ceremony.archive = staged
        f.declared()
        claim = root_claim(f.current(), f.anchor, f.current().incident, f.new_public)
        for approvals in ([], [f.approval(claim)]):
            with self.assertRaisesRegex(VerificationError, QUORUM):
                f.ceremony.approve(f.policy, f.head, claim, approvals)
        self.assertEqual(f.offline(historical).status, TRANSITION)
        f.store(f.approved())
        f.store(f.activation())
        current = f.resume()
        self.assertEqual(f.offline(current).status, "TRUST_CONTINUITY_VERIFIED")
        self.assertEqual(f.offline(historical, policy=historical_policy, historical=True).status,
                         "HISTORICALLY_VERIFIED")

    def test_corrupt_partial_stale_missing_and_mixed_archive_candidates(self):
        f = self.fx
        staged = self.candidate()
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            self.proposal(staged, str(uuid4()))
        shutil.copyfile(f.archive.path, staged.path)
        previous = staged.path.read_bytes()
        f.declared()
        f.store(f.approved())
        f.store(f.activation())
        f.resume()
        with self.assertRaisesRegex(VerificationError, STALE):
            self.proposal(staged, str(uuid4()))
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            self.proposal(staged, str(uuid4()), ZERO)
        current = f.archive.path.read_bytes()
        staged.path.write_bytes(b"corrupted")
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            self.proposal(staged, str(uuid4()))
        staged.path.write_bytes(current)
        with database(staged.path, read=False) as db:
            db.execute("DROP TRIGGER retained_no_update")
        with self.assertRaisesRegex(VerificationError, RECOVERY_REQUIRED):
            self.proposal(staged, str(uuid4()))
        staged.path.write_bytes(current)
        other = self.candidate("mixed")
        other.path.write_bytes(previous)
        with database(staged.path, read=False) as db, database(other.path) as old:
            guard = db.execute("SELECT sql FROM sqlite_schema WHERE name='retained_no_update' COLLATE NOCASE").fetchone()[0]
            db.execute("DROP TRIGGER retained_no_update")
            first = old.execute("SELECT record FROM retained WHERE sequence=1").fetchone()[0]
            db.execute("UPDATE retained SET record=? WHERE sequence=2", (first,))
            db.execute(guard)
        with self.assertRaises(VerificationError):
            self.proposal(staged, str(uuid4()))
        staged.path.write_bytes(current)
        with database(staged.path, read=False) as db:
            sql = db.execute("SELECT sql FROM sqlite_schema WHERE name='retained_no_delete' COLLATE NOCASE").fetchone()[0]
            db.execute("DROP TRIGGER retained_no_delete")
            db.execute("DELETE FROM retained WHERE sequence=(SELECT max(sequence) FROM retained)")
            db.execute(sql)
        with self.assertRaisesRegex(VerificationError, STALE):
            self.proposal(staged, str(uuid4()))
        staged.path.write_bytes(current)
        witness = f.fx.managed.path
        withheld = witness.with_suffix(".withheld")
        witness.rename(withheld)
        with self.assertRaisesRegex(VerificationError, RECOVERY_REQUIRED):
            self.proposal(staged, str(uuid4()))

    def test_restoration_crash_boundaries_exact_retry_and_racing_incidents(self):
        f = self.fx
        staged = self.candidate()
        shutil.copyfile(f.archive.path, staged.path)
        incident = str(uuid4())
        proposal = self.proposal(staged, incident)
        self.restore_child(proposal, "before")
        with database(self.audit.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM restorations").fetchone()[0], 0)
        self.restore_child(proposal, "after")
        with database(self.audit.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM restorations").fetchone()[0], 1)
        with self.assertRaisesRegex(VerificationError, AUDIT):
            self.audit.admit(f.ceremony, staged, f.policy, f.head, incident, ZERO)
        prior = self.audit.append(proposal, ZERO)
        self.audit.admit(f.ceremony, staged, f.policy, f.head, incident, sha(prior))
        proposals = [self.proposal(staged, str(uuid4())) for _ in range(2)]

        def append(item):
            try:
                return self.audit.append(item, sha(prior))
            except VerificationError as error:
                return str(error)

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(append, proposals))
        self.assertEqual(results.count(AUDIT), 1)
        with database(self.audit.path, read=False) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("DELETE FROM restorations")

    def test_disabling_approver_invalidates_pending_approval_and_stale_messages(self):
        f = self.fx
        f.declared()
        old = f.approved()
        f.store(old)
        current = f.current()
        compromised, second, third = list(f.approvers)
        disable = disable_claim(current, f.anchor, compromised)
        approvals = [{"identity": key, "signature": wire(f.approvers[key], DISABLE, disable)["signature"]}
                     for key in (second, third)]
        f.store(f.observer.sign(current, "disable_approver", {"claim": disable, "approvals": approvals}))
        self.assertEqual(f.current().phase, "declared")
        self.assertEqual(f.current().disabled, (compromised,))
        claim = root_claim(f.current(), f.anchor, f.current().incident, f.new_public)
        for bad in ([], [f.approval(claim, second)] * 2,
                    [f.approval(claim, compromised), f.approval(claim, second)]):
            with self.assertRaisesRegex(VerificationError, QUORUM):
                f.ceremony.approve(f.policy, f.head, claim, bad)
        with self.assertRaisesRegex(VerificationError, TRANSITION):
            f.ceremony.approve(f.policy, f.head, old["body"]["payload"]["claim"],
                               old["body"]["payload"]["approvals"])
        valid = [f.approval(claim, second), f.approval(claim, third)]
        f.now += timedelta(days=2)
        f.store(f.ceremony.approve(f.policy, f.head, claim, valid))
        f.store(f.activation())
        self.assertEqual(f.current().phase, "activated")

    def epoch(self, private=None):
        f = self.fx
        registry = f.fx.registry
        if private is not None:
            registry = IdentityRegistry(registry.path, registry.root, registry.recovery, private,
                                        epochs=registry.epochs)
        original = f.environment.continuity
        continuity = Continuity(registry.reader(), original.witness, original.custody, original.producer_store)
        return EpochEmergency(registry, continuity, lambda: f.now, f.ceremony, f.head)

    def retain(self):
        f = self.fx
        f.observer.emergency = self.epoch()
        f.store(f.observer.checkpoint(f.policy, f.current()))
        f.observer.emergency = self.epoch()

    def epoch_child(self, incident, step, phase, args=()):
        f = self.fx
        data = {"anchor": f.anchor, "policy": f.policy, "time": f.now.isoformat(), "incident": incident,
                "step": step, "phase": phase, "args": args, "paths": {key: str(value) for key, value in {
                    "archive": f.archive.path, "registry": f.old.path, "root_key": f.new_key,
                    "custody": f.fx.fx.custodian.path, "legacy_witness": f.fx.fx.witness.path,
                    "managed": f.fx.managed.path, "producer": f.fx.fx.producer.path,
                }.items()}}
        self.process(EPOCH_CHILD, data, 91 if phase == "before" else 92)

    def test_epoch_audit_keeps_old_signatures_and_replays_commits_after_process_exit(self):
        f = self.fx
        earlier = f.environment.declare("producer")
        f.environment.revoke(earlier)
        f.environment.recover(earlier, "producer")
        with f.old._db() as db:
            past = db.execute("SELECT audit FROM incidents ORDER BY sequence").fetchall()
        f.store(f.observer.checkpoint(f.policy, f.current()))
        f.declared()
        f.store(f.approved())
        f.store(f.activation())
        f.resume()
        f.observer.emergency = self.epoch()
        incident = str(uuid4())
        identity = f.policy["services"]["custodian"]
        old = f.fx.credentials["custodian"].kid
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.epoch(f.fx.root_path).declare(incident, f.policy, identity, old)
        self.epoch_child(incident, "declare", "before", (identity, old))
        self.epoch_child(incident, "declare", "after", (identity, old))
        declared = self.epoch().declare(incident, f.policy, identity, old)
        self.assertEqual(declared["epoch"], 1)
        self.retain()
        with self.assertRaisesRegex(VerificationError, "EMERGENCY_FROZEN"):
            f.declared()
        self.epoch_child(incident, "revoke", "before")
        self.assertEqual(f.fx.view().head, f.policy["registry"])
        self.epoch_child(incident, "revoke", "after")
        revoked = self.epoch().revoke(incident, f.policy)
        f.policy["registry"] = revoked["registry_after"]
        self.retain()
        args, credential = f.environment.prepare("custodian", incident)
        self.epoch_child(incident, "approve", "before", args)
        self.epoch_child(incident, "approve", "after", args)
        self.epoch().approve(incident, f.policy, *args)
        self.retain()
        self.epoch_child(incident, "recover", "before")
        self.epoch_child(incident, "recover", "after")
        recovered = self.epoch().recover(incident, f.policy)
        f.policy["registry"] = recovered["registry_after"]
        self.retain()
        with f.old._db() as db:
            events, _ = self.epoch()._read(db)
            unchanged = db.execute("SELECT audit FROM incidents WHERE sequence<=4 ORDER BY sequence").fetchall()
        self.assertEqual(unchanged, past)
        self.assertEqual([row.get("epoch", 0) for row in events], [0] * 4 + [1] * 4)
        self.assertEqual(f.fx.view().key_at(credential.kid, f.fx.view().sequence, "accept")["identity"], identity)
        staged = self.candidate("retained-epoch")
        shutil.copyfile(f.archive.path, staged.path)
        held = f.archive.path.with_suffix(".held")
        f.archive.path.rename(held)
        try:
            restore_id = str(uuid4())
            approval = self.proposal(staged, restore_id)
            recorded = self.audit.append(approval, ZERO)
            admitted = self.audit.admit(f.ceremony, staged, f.policy, f.head, restore_id, sha(recorded))
            self.assertEqual(admitted.epochs, f.fx.registry.epochs)
        finally:
            held.rename(f.archive.path)
        with f.old._db(write=True) as db:
            db.execute("DROP TRIGGER incidents_no_delete")
            db.execute("DELETE FROM incidents WHERE sequence=8")
        with self.assertRaisesRegex(VerificationError, AUDIT):
            f.ceremony.current(f.policy, f.head)


    def test_competing_epoch_incidents_cannot_share_one_retained_predecessor(self):
        f = self.fx
        f.declared()
        f.store(f.approved())
        f.store(f.activation())
        f.resume()
        f.observer.emergency = self.epoch()

        def declare(role):
            try:
                return self.epoch().declare(str(uuid4()), f.policy, f.policy["services"][role],
                                            f.fx.credentials[role].kid)
            except VerificationError as error:
                return str(error)

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(declare, ("witness", "custodian")))
        self.assertEqual(sum(isinstance(item, dict) for item in results), 1)
        self.assertIn(AUDIT, results)
        with f.old._db() as db:
            records, _ = self.epoch()._read(db)
            self.assertEqual(len(records), 1)
