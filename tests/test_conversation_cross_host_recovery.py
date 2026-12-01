import json
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

from app.conversation.durable import _file_digest
from tests import test_conversation_sandbox_recovery as fixtures
from tests.admission_crypto import canonical, sha
from tests.conversation_cross_host_recovery import ExternalArchive, Observer, RootCeremony
from tests.conversation_cross_host_trust import (
    ACTIVATION, APPROVAL, AUDIT, OBSERVATION, STALE, TRANSITION, UNAVAILABLE, root_claim, verify_portable,
)
from tests.conversation_custody import database
from tests.conversation_identity import ROOT, ZERO, IdentityRegistry, RegistryView, VerificationError, parse, wire
from tests.conversation_trust_envelope import digest


CHILD = """
import json, os, sys
from datetime import datetime
from tests.conversation_cross_host_recovery import ExternalArchive
data = json.load(sys.stdin)
archive = ExternalArchive(data["path"], data["anchor"], data["private"],
                          lambda: datetime.fromisoformat(data["now"]))
if data["phase"] == "before":
    old = archive._insert
    def stop(*args):
        old(*args)
        os._exit(81)
    archive._insert = stop
archive.append(data["observation"], data["expected"])
os._exit(82)
"""


class TestCrossHostRootRecovery(unittest.TestCase):
    def setUp(self):
        self.environment = fixtures.TestSandboxRecovery()
        self.addCleanup(self.environment.doCleanups)
        self.environment.setUp()
        self.fx = self.environment.fx
        self.old = self.environment.registry
        self.policy = self.fx.policy
        self.now = self.environment.now
        self.path = self.environment.root
        self.ledger = self.environment.ledger
        observer_key, observer = self.fx.fx.key("external-observer")
        archive_key, archive = self.fx.fx.key("external-archive")
        self.approvers = {}
        self.anchor = {"version": 1, "domain": str(uuid4()), "sources": self.policy["sources"],
                       "root": self.policy["root"], "recovery": self.policy["recovery"],
                       "observer": observer.hex(), "archive": archive.hex(), "approvers": {}, "head": ZERO}
        for number in range(3):
            identity = str(uuid4())
            key, public = self.fx.fx.key("root-approver-" + str(number))
            self.approvers[identity] = key
            self.anchor["approvers"][identity] = public.hex()
        self.archive = ExternalArchive(self.path / "external.sqlite", self.anchor, archive_key, lambda: self.now)
        self.archive.initialize()
        self.observer = Observer(observer_key, self.anchor, self.environment.continuity,
                                 self.environment.emergency, lambda: self.now)
        self.ceremony = RootCeremony(self.archive, self.observer)
        self.new_key, self.new_public = self.fx.fx.key("replacement-root")

    @property
    def head(self):
        return self.anchor["head"]

    def remember(self, record):
        self.anchor["head"] = sha(record)
        return record

    def store(self, observation):
        return self.remember(self.archive.append(observation, self.head))

    def current(self):
        return self.archive.current(self.head)

    def initial(self):
        return self.store(self.observer.checkpoint(self.policy))

    def declared(self):
        return self.store(self.ceremony.declaration(self.policy, self.head, str(uuid4()), "compromise"))

    def approval(self, claim, identity=None, private=None):
        identity = identity or next(iter(self.approvers))
        return {"identity": identity, "signature": wire(private or self.approvers[identity], APPROVAL, claim)["signature"]}

    def approved(self):
        state = self.current()
        claim = root_claim(state, self.anchor, state.incident, self.new_public)
        approvals = [self.approval(claim, identity) for identity in list(self.approvers)[:2]]
        return self.ceremony.approve(self.policy, self.head, claim, approvals)

    def activation(self, private=None):
        state = self.current()
        proof = wire(private or self.new_key, ACTIVATION, {"claim": state.transition, "approved": self.head})
        return self.ceremony.activate(self.policy, self.head, proof)

    def archive_bytes(self, records=None):
        return canonical({"version": 1, "records": self.archive.records() if records is None else records})

    def offline(self, package, *, policy=None, anchor=None, records=None, pin=None, historical=False):
        anchor_bytes = canonical(self.anchor if anchor is None else anchor)
        return verify_portable(package, canonical(self.policy if policy is None else policy),
                               self.archive_bytes(records), anchor_bytes, pin or digest(anchor_bytes),
                               historical=historical)

    def spawn(self, observation, phase, status):
        data = {"path": str(self.archive.path), "anchor": self.anchor, "private": str(self.archive.private),
                "now": self.now.isoformat(), "expected": self.head, "observation": observation, "phase": phase}
        run = subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(data), text=True,
                             capture_output=True, timeout=45, check=False)
        self.assertEqual(run.returncode, status, run.stderr)

    def resume(self):
        self.policy["registry"] = self.ceremony.change(self.policy, self.head, self.new_key, {"action": "tick"})
        state = self.current()
        self.store(self.observer.checkpoint(self.policy, state))
        reader = self.observer.reader(self.old.path, self.current())
        self.fx.registry = IdentityRegistry(reader.path, reader.root, reader.recovery, self.new_key,
                                           epochs=reader.epochs)
        self.fx.exporter.registry = self.fx.managed.registry = reader
        pinned = self.policy.copy

        def current_policy():
            policy = pinned()
            self.ceremony.current(policy, self.head)
            return policy

        self.fx.exporter.policy = current_policy
        return self.fx.export(*self.fx.bind_handoff())

    def test_end_to_end_root_loss_current_and_historical_verification(self):
        before = _file_digest(self.ledger)
        self.initial()
        old_package = self.fx.export(self.environment.grant, self.environment.ack)
        old_policy = self.policy.copy()
        self.assertEqual(self.offline(old_package).status, "TRUST_CONTINUITY_VERIFIED")
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.ceremony.change(self.policy, self.head, self.new_key, {"action": "tick"})
        self.declared()
        self.assertEqual(self.offline(old_package).status, TRANSITION)
        with self.assertRaisesRegex(VerificationError, TRANSITION):
            self.ceremony.change(self.policy, self.head, self.fx.root_path, {"action": "tick"})
        retired = self.fx.root_path.with_suffix(".withheld")
        self.fx.root_path.rename(retired)
        try:
            self.store(self.approved())
            self.store(self.activation())
            self.assertEqual(self.offline(old_package).status, TRANSITION)
            new_package = self.resume()
        finally:
            retired.rename(self.fx.root_path)
        result = self.offline(new_package)
        self.assertEqual((result.status, result.financial_effect_verified), ("TRUST_CONTINUITY_VERIFIED", False))
        self.assertEqual(self.offline(old_package, policy=old_policy).status, STALE)
        self.assertEqual(self.offline(old_package, policy=old_policy, historical=True).status, "HISTORICALLY_VERIFIED")
        self.assertEqual(parse(old_package)["chain"], parse(new_package)["chain"])
        self.assertEqual(parse(new_package)["registry"][:-1], parse(old_package)["registry"])
        self.assertEqual(self.fx.view().root_at(self.fx.view().sequence), self.new_public)
        changed = parse(new_package)
        changed["manifest"]["original_id"] = "prohibited"
        self.assertEqual(self.offline(canonical(changed)).status, "DISCLOSURE_UNAUTHORIZED")
        changed = parse(new_package)
        changed["manifest"]["draft"] = ZERO
        self.assertEqual(self.offline(canonical(changed)).status, "EVIDENCE_TAMPERED")
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.ceremony.change(self.policy, self.head, self.fx.root_path, {"action": "tick"})
        self.assertEqual(_file_digest(self.ledger), before)

    def test_unwitnessed_compromised_root_events_are_quarantined(self):
        before = _file_digest(self.ledger)
        self.initial()
        trusted = self.path / "last-witnessed-registry.sqlite"
        shutil.copyfile(self.old.path, trusted)
        self.declared()
        previous = self.policy["registry"]
        untrusted = self.old.change({"action": "tick"}, previous)
        self.assertNotEqual(untrusted, previous)
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            self.approved()
        candidate = self.ceremony.validate_restore(self.policy, self.head, trusted)
        self.assertEqual(candidate.read(previous)[1].head, previous)
        quarantine = self.path / "quarantined-original.sqlite"
        shutil.copyfile(self.old.path, quarantine)
        self.old.path.write_bytes(trusted.read_bytes())  # Explicit operator adoption in this disposable test.
        self.store(self.approved())
        self.store(self.activation())
        package = self.resume()
        self.assertEqual(self.offline(package).status, "TRUST_CONTINUITY_VERIFIED")
        self.assertNotEqual(quarantine.read_bytes(), trusted.read_bytes())
        self.assertEqual(_file_digest(self.ledger), before)

    def test_quorum_wrong_root_wrong_domain_duplicate_approvals_and_old_root_forgery(self):
        self.initial()
        self.declared()
        state = self.current()
        claim = root_claim(state, self.anchor, state.incident, self.new_public)
        first, second = [self.approval(claim, ident) for ident in list(self.approvers)[:2]]
        for approvals in ([first], [first, first], [first, {**second, "identity": str(uuid4())}],
                          [first, self.approval(claim, list(self.approvers)[1], self.fx.root_path)]):
            with self.assertRaises(VerificationError):
                self.ceremony.approve(self.policy, self.head, claim, approvals)
        for changed in ({**claim, "domain": str(uuid4())}, {**claim, "registry": ZERO},
                        {**claim, "activate_at": claim["activate_at"] - 1}, {**claim, "external": ZERO}):
            with self.assertRaisesRegex(VerificationError, TRANSITION):
                self.ceremony.approve(self.policy, self.head, changed, [first, second])
        other = self.fx.fx.key("other-replacement")[1]
        wrong = root_claim(state, self.anchor, state.incident, other)
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.ceremony.approve(self.policy, self.head, wrong, [first, second])
        self.store(self.approved())
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.activation(private=self.fx.root_path)
        old = self.current()
        original = self.activation()
        bad_observation = wire(self.fx.root_path, OBSERVATION, original["body"])
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.archive.append(bad_observation, old.head)
        records, view = self.old.read(self.policy["registry"])
        forged = wire(next(iter(self.approvers.values())), ROOT, {"version": 1,
                      "sequence": view.sequence + 1, "previous": view.head, "change": {"action": "tick"}})
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            RegistryView([*records, forged], self.old.root, self.old.recovery, sha(forged))

    def test_archive_crash_and_replay_boundaries(self):
        first = self.observer.checkpoint(self.policy)
        self.spawn(first, "before", 81)
        self.assertEqual(self.archive.records(), [])
        self.spawn(first, "after", 82)
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            self.current()
        recorded = self.archive.append(first, ZERO)
        self.remember(recorded)
        self.assertEqual(self.archive.append(first, ZERO), recorded)
        forged_same = wire(self.observer.private, OBSERVATION, {**first["body"], "created": (self.now - timedelta(days=5)).isoformat()})
        with self.assertRaisesRegex(VerificationError, STALE):
            self.archive.append(forged_same, ZERO)
        declaration = self.ceremony.declaration(self.policy, self.head, str(uuid4()), "lost_key")
        for observation, target in ((declaration, "declared"),):
            self.assert_crash_step(observation, target)
        approval = self.approved()
        self.assert_crash_step(approval, "approved")
        activation = self.activation()
        self.assert_crash_step(activation, "activated")
        self.assertEqual(len(self.archive.records()), 4)

    def assert_crash_step(self, observation, phase):
        count, prior = len(self.archive.records()), self.head
        self.spawn(observation, "before", 81)
        self.assertEqual(len(self.archive.records()), count)
        self.spawn(observation, "after", 82)
        with self.assertRaisesRegex(VerificationError, STALE):
            self.current()
        self.remember(self.archive.append(observation, prior))
        self.assertEqual(self.current().phase, phase)

    def test_concurrent_archive_and_root_replacements_and_clock_backdating(self):
        self.initial()
        starting = self.head
        first = self.ceremony.declaration(self.policy, starting, str(uuid4()), "compromise")
        self.now -= timedelta(days=90)
        second = self.ceremony.declaration(self.policy, starting, str(uuid4()), "lost_key")

        def compete(observation, past):
            try:
                return self.archive.append(observation, past)
            except VerificationError as error:
                return str(error)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda proposal: compete(proposal, starting), (first, second)))
        self.assertEqual(results.count(STALE), 1)
        self.remember(next(record for record in results if isinstance(record, dict)))
        state = self.current()
        other = self.fx.fx.key("competing-new-root")[1]
        def candidate(public):
            claim = root_claim(state, self.anchor, state.incident, public)
            approvals = [self.approval(claim, identity) for identity in list(self.approvers)[:2]]
            return self.ceremony.approve(self.policy, state.head, claim, approvals)
        proposals = [candidate(self.new_public), candidate(other)]
        with ThreadPoolExecutor(2) as pool:
            chosen = list(pool.map(lambda proposal: compete(proposal, state.head), proposals))
        self.assertEqual(chosen.count(STALE), 1)
        self.remember(next(record for record in chosen if isinstance(record, dict)))
        self.assertEqual(self.current().phase, "approved")

    def test_surviving_external_pin_rejects_restores_and_missing_anchors(self):
        self.initial()
        former = self.archive.records()
        former_policy = self.policy.copy()
        package = self.fx.export(self.environment.grant, self.environment.ack)
        backup = {}
        for role, path in {
            "registry": self.old.path, "custody": self.fx.fx.custodian.path,
            "witness": self.fx.managed.path, "producer": self.fx.fx.producer.path,
            "legacy": self.fx.fx.witness.path, "archive": self.archive.path,
        }.items():
            destination = self.path / (role + "-older.sqlite")
            shutil.copyfile(path, destination)
            backup[role] = path, destination
        self.fx.change({"action": "tick"})
        self.fx.proposal, self.fx.paths = self.fx.checkpoint("later", 2)
        self.store(self.observer.checkpoint(self.policy, self.current()))
        newest = self.policy.copy()
        for role, (path, previous) in backup.items():
            active = path.read_bytes()
            path.write_bytes(previous.read_bytes())
            try:
                with self.subTest(role=role), self.assertRaises(VerificationError):
                    self.ceremony.current(newest, self.head)
            finally:
                path.write_bytes(active)
        self.assertEqual(self.offline(package, policy=former_policy, records=former).status, STALE)
        self.assertEqual(self.offline(package, policy=former_policy, records=former,
                                      anchor={**self.anchor, "head": None}).status, UNAVAILABLE)
        static = self.anchor.copy()
        self.assertEqual(self.offline(package, policy=former_policy, anchor={**static, "domain": str(uuid4())},
                                      pin=digest(canonical(static))).status, "UNTRUSTED_SIGNER")
        for role in ("registry", "witness", "custody", "legacy", "producer"):
            current, previous = backup[role]
            current.write_bytes(previous.read_bytes())
        with self.assertRaises(VerificationError):
            self.ceremony.current(former_policy, self.head)
        archived = self.archive.path.with_suffix(".withheld")
        self.archive.path.rename(archived)
        with self.assertRaisesRegex(VerificationError, UNAVAILABLE):
            self.archive.current(self.head)

    def test_archive_transfer_and_credential_abuse(self):
        from tests.conversation_cross_host_drill import receive

        observation = self.observer.checkpoint(self.policy)
        for credential in (self.fx.credentials["producer"], self.fx.credentials["reviewer"]):
            forged = wire(credential.private, OBSERVATION, observation["body"])
            with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
                self.archive.append(forged, ZERO)
        key = self.path / "restricted-bootstrap.json"
        key.write_bytes(canonical(self.anchor))
        request = self.path / "request.json"
        request.write_bytes(canonical(observation))
        out = self.path / "transfer-output"
        result = receive(self.archive.path, key, digest(key.read_bytes()), request, self.archive.private, out)
        self.assertEqual(receive(self.archive.path, key, digest(key.read_bytes()), request,
                                 self.archive.private, out), result)
        package = self.fx.export(self.environment.grant, self.environment.ack)
        self.assertEqual(verify_portable(package, canonical(self.policy), (out / "archive.json").read_bytes(),
                                         (out / "anchor.json").read_bytes(), result["anchor_sha256"]).status,
                         "TRUST_CONTINUITY_VERIFIED")
        self.assertFalse(any(b"PRIVATE KEY" in path.read_bytes() for path in out.iterdir()))

    def test_audit_rollback_and_cloned_external_history_are_detected(self):
        self.initial()
        stale = self.path / "before-service-incident.sqlite"
        shutil.copyfile(self.old.path, stale)
        incident = self.environment.declare("producer")
        self.environment.revoke(incident)
        self.environment.recover(incident, "producer")
        state = self.current()
        self.store(self.observer.checkpoint(self.policy, state))
        approved_copy = self.path / "independent-snapshot.sqlite"
        shutil.copyfile(self.old.path, approved_copy)
        self.ceremony.validate_restore(self.policy, self.head, approved_copy)
        with self.assertRaises(VerificationError):
            self.ceremony.validate_restore(self.policy, self.head, stale)
        with self.old._db(write=True) as db:
            db.execute("DROP TRIGGER incidents_no_delete")
            db.execute("DELETE FROM incidents WHERE sequence=4")
        with self.assertRaisesRegex(VerificationError, AUDIT):
            self.ceremony.current(self.policy, self.head)
        with database(self.archive.path, read=False) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("DELETE FROM retained")
        self.assertEqual(self.ceremony.validate_restore(self.policy, self.head, approved_copy).path, approved_copy)
