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
from tests import test_conversation_offline_evidence as fixtures
from tests.admission_crypto import canonical, sha
from tests.conversation_custody import CustodyReader
from tests.conversation_identity import RECOVERY, ZERO, VerificationError, parse, wire
from tests.conversation_offline_evidence import verify
from tests.conversation_sandbox_recovery import CEREMONY, Continuity, Emergency, TrustPublisher, recovery_claim
from tests.conversation_sandbox_signer import launch
from tests.conversation_trust_envelope import DISTRIBUTION, authenticated_policy, digest, policy_binding


CHILD = """
import json, os, shutil, sys
from datetime import datetime
from tests.conversation_custody import CustodyReader, Trust, Witness
from tests.conversation_evidence_export import ManagedWitness
from tests.conversation_identity import IdentityRegistry, RegistryReader
from tests.conversation_sandbox_recovery import Continuity, Emergency, TrustPublisher
data = json.load(sys.stdin)
paths, policy = data["paths"], data["policy"]
now = datetime.fromisoformat(data["now"])
if data["action"] == "restore-stage":
    shutil.copyfile(paths["backup"], paths["staged"])
    os._exit(73)
root, recovery = bytes.fromhex(policy["root"]), bytes.fromhex(policy["recovery"])
registry = (RegistryReader(paths["registry"], root, recovery) if data["action"] == "publish" else
            IdentityRegistry(paths["registry"], root, recovery, paths["own_private"]))
legacy = policy["legacy"]
sources = policy["sources"]
trust = Trust(legacy["identity"], bytes.fromhex(legacy["producer"]), bytes.fromhex(legacy["custodian"]),
              sources["conversation"], sources["replay"], sources["customer"])
reader = CustodyReader(paths["custody"], trust, Witness(paths["legacy_witness"], trust).latest)
managed = ManagedWitness(paths["managed"], None, registry, lambda: policy)
continuity = Continuity(registry, managed, reader, paths["producer"])
emergency = Emergency(registry, continuity, lambda: now)
if data["action"] == "publish":
    service = TrustPublisher(paths["publication"], paths["own_private"], data["anchor"], emergency.gate, lambda: now)
    method = service.publish
    args = (policy, data["previous"])
else:
    service = emergency
    method = getattr(service, data["action"])
    args = (data["incident"], policy, *data["arguments"])
if data["phase"] == "before":
    original = service._insert
    def interrupt(*args):
        original(*args)
        os._exit(71)
    service._insert = interrupt
method(*args)
os._exit(72)
"""


class TestSandboxRecovery(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestConversationOfflineEvidence()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.grant, self.ack = self.fx.ready()
        self.ledger = self.fx.fx.fx.fx.path
        self.root = self.fx.fx.root
        self.now = self.fx.fx.fx.now
        self.registry = self.fx.registry
        self.continuity = Continuity(self.registry.reader(), self.fx.managed, self.fx.fx.reader,
                                     self.fx.fx.producer.path)
        self.emergency = Emergency(self.registry, self.continuity, lambda: self.now)
        self.emergency.initialize()
        private, distributor = self.fx.fx.key("outside-distribution")
        self.distributor = private
        bound = policy_binding(self.fx.policy)
        self.anchor = {"version": 1, "domain": str(uuid4()), "distributor": distributor.hex(),
                       **{field: bound[field] for field in ("root", "recovery", "custodian", "sources", "services")},
                       "head": None}
        self.publisher = TrustPublisher(self.root / "publication.sqlite", private, self.anchor,
                                        self.emergency.gate, lambda: self.now)
        self.publisher.initialize()
        pinned = self.fx.policy.copy
        self.fx.managed.policy = self.fx.exporter.policy = lambda: self.emergency.service_policy(pinned)

    def publish(self, previous=ZERO):
        published = self.publisher.publish(self.fx.policy, previous)
        self.anchor["head"] = sha(published)
        return published

    def accept(self, policy=None, *, records=None, anchor=None, pin=None, now=None):
        policy = canonical(self.fx.policy if policy is None else policy)
        anchor_bytes = canonical(self.anchor if anchor is None else anchor)
        chain = canonical({"envelopes": self.publisher.records() if records is None else records})
        return authenticated_policy(policy, chain, anchor_bytes, pin or digest(anchor_bytes), now=now or self.now)

    def prepare(self, role, incident):
        change, credential = self.fx.replacement(role, action="recover")
        policy = self.fx.policy
        approval = wire(self.fx.recovery_path, CEREMONY, recovery_claim(incident, policy, change))
        registry_approval = wire(self.fx.recovery_path, RECOVERY, {
            "previous": policy["registry"], "sequence": self.fx.view().sequence + 1, "change": change,
        })
        return (change, approval, registry_approval), credential

    def declare(self, role):
        incident = str(uuid4())
        self.emergency.declare(incident, self.fx.policy, self.fx.policy["services"][role],
                               self.fx.credentials[role].kid)
        return incident

    def revoke(self, incident):
        result = self.emergency.revoke(incident, self.fx.policy)
        self.fx.policy["registry"] = result["registry_after"]
        return result

    def recover(self, incident, role):
        args, credential = self.prepare(role, incident)
        self.emergency.approve(incident, self.fx.policy, *args)
        record = self.emergency.recover(incident, self.fx.policy)
        self.fx.policy["registry"] = record["registry_after"]
        self.fx.credentials[role] = credential
        if role == "witness":
            self.fx.managed.credential = credential
        return record

    def records(self):
        with self.registry._db() as db:
            return self.emergency._read(db)[0]

    def spawn(self, action, phase, status, *, incident=None, arguments=(), previous=ZERO, backup=None, staged=None):
        paths = {
            "registry": self.registry.path, "managed": self.fx.managed.path, "producer": self.fx.fx.producer.path,
            "custody": self.fx.fx.custodian.path, "legacy_witness": self.fx.fx.witness.path,
            "publication": self.publisher.path,
            "own_private": self.distributor if action == "publish" else self.fx.root_path,
        }
        if backup:
            paths.update(backup=backup, staged=staged)
        data = dict(paths={key: str(value) for key, value in paths.items()}, policy=self.fx.policy,
                    anchor=self.anchor, now=self.now.isoformat(), action=action, phase=phase,
                    incident=incident, arguments=arguments, previous=previous)
        child = subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(data), text=True,
                               capture_output=True, timeout=55, check=False)
        self.assertEqual(child.returncode, status, child.stderr)

    def test_trust_distribution_and_offline_cli(self):
        envelope = self.publish()
        raw = self.fx.export(self.grant, self.ack)
        trust = canonical(self.fx.policy)
        self.assertEqual(verify(raw, trust, self.accept()).status, "VERIFIED")
        self.assertEqual(self.publisher.publish(self.fx.policy, ZERO), envelope)
        values = {
            "package": raw, "policy": trust, "anchor": canonical(self.anchor),
            "chain": canonical({"envelopes": self.publisher.records()}),
        }
        for kind, value in values.items():
            (self.root / (kind + ".json")).write_bytes(value)
        child = subprocess.run([sys.executable, "-m", "tests.verify_conversation_evidence",
                                str(self.root / "package.json"), "--trust", str(self.root / "policy.json"),
                                "--trust-envelope", str(self.root / "chain.json"),
                                "--trust-anchor", str(self.root / "anchor.json"),
                                "--trust-anchor-sha256", digest(values["anchor"])],
                               capture_output=True, text=True, timeout=45, check=False)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertFalse(json.loads(child.stdout)["financial_effect_verified"])
        with self.assertRaisesRegex(VerificationError, "FRESHNESS_UNVERIFIABLE"):
            self.accept(now=self.now + timedelta(hours=2))
        with self.assertRaisesRegex(VerificationError, "FRESHNESS_UNVERIFIABLE"):
            self.accept(anchor={**self.anchor, "head": None})
        with self.assertRaises(PermissionError):
            self.fx.fx.review.revoke_case(self.fx.case)
            self.fx.export(self.grant, self.ack)

    def test_forged_envelope_stale_pin_source_substitution_and_concurrent_publication(self):
        origin = self.publish()
        pin = digest(canonical(self.anchor))
        for field, value in (("root", self.anchor["recovery"]), ("domain", str(uuid4())),
                             ("sources", {**self.anchor["sources"], "ledger": ZERO})):
            with self.assertRaisesRegex(VerificationError, "UNTRUSTED_ENVELOPE"):
                self.accept(anchor={**self.anchor, field: value}, pin=pin)
            with self.assertRaisesRegex(VerificationError, "UNTRUSTED_ENVELOPE"):
                self.accept(anchor={**self.anchor, field: value})
        for field, value in (("version", 0), ("algorithm", "ignored"), ("root", ZERO), ("domain", str(uuid4()))):
            forged = wire(self.distributor, DISTRIBUTION, {**origin["body"], field: value})
            with self.assertRaisesRegex(VerificationError, "UNTRUSTED_ENVELOPE"):
                self.accept(records=[forged], anchor={**self.anchor, "head": sha(forged)})
        wrong = wire(self.fx.credentials["producer"].private, DISTRIBUTION, origin["body"])
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.accept(records=[wrong], anchor={**self.anchor, "head": sha(wrong)})
        predecessor = self.anchor["head"]
        changed_services = {**self.fx.policy["services"], "producer": "substituted"}
        with self.assertRaises(VerificationError):
            self.publisher.publish({**self.fx.policy, "services": changed_services}, predecessor)
        self.fx.change({"action": "tick"})
        candidate = self.fx.policy.copy()
        different = {**candidate, "case": str(uuid4())}
        def publish(item):
            try:
                return self.publisher.publish(item, predecessor)
            except VerificationError as error:
                return str(error)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(publish, (candidate, different)))
        self.assertEqual(results.count("CHECKPOINT_STALE"), 1)
        winner = next(result for result in results if isinstance(result, dict))
        self.anchor["head"] = sha(winner)
        with self.assertRaisesRegex(VerificationError, "CHECKPOINT_STALE"):
            self.accept(records=[origin])
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            self.accept(records=[winner])

    def test_crash_before_and_after_trust_publication(self):
        self.spawn("publish", "before", 71)
        self.assertEqual(self.publisher.records(), [])
        self.spawn("publish", "after", 72)
        self.assertEqual(len(self.publisher.records()), 1)
        with self.assertRaisesRegex(VerificationError, "FRESHNESS_UNVERIFIABLE"):
            self.accept()
        self.publish()
        self.assertEqual(self.accept(), digest(canonical(self.fx.policy)))

    def test_emergency_producer_custodian_and_witness_recovery_preserves_history_and_ledger(self):
        before = _file_digest(self.ledger)
        self.publish()
        old_package = self.fx.export(self.grant, self.ack)
        old_policy = self.fx.policy.copy()
        for role, operation in (("producer", "propose"), ("custodian", "accept"), ("witness", "witness")):
            incumbent = self.fx.credentials[role]
            incident = self.declare(role)
            with self.assertRaisesRegex(VerificationError, "EMERGENCY_FROZEN"):
                self.publisher.publish(self.fx.policy, self.anchor["head"])
            with self.assertRaisesRegex(VerificationError, "EMERGENCY_FROZEN"):
                self.fx.export(self.grant, self.ack)
            with self.assertRaisesRegex(VerificationError, "EMERGENCY_FROZEN"):
                self.fx.managed.observe(parse(old_package)["chain"][-1])
            self.revoke(incident)
            with self.assertRaisesRegex(VerificationError, "KEY_REVOKED"):
                incumbent.sign(self.fx.view(), operation, {"claimed_time": "before"}, self.fx.policy["registry"])
            with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
                self.emergency.recover(incident, self.fx.policy)
            args, _ = self.prepare(role, incident)
            wrong = wire(incumbent.private, CEREMONY, recovery_claim(incident, self.fx.policy, args[0]))
            with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
                self.emergency.approve(incident, self.fx.policy, args[0], wrong, args[2])
            completed = self.recover(incident, role)
            self.assertNotEqual(completed["old"], completed["new"])
            self.assertEqual(completed["witness"], self.fx.policy["witness"])
            self.assertEqual(self.fx.sign(role, operation, {})["body"]["key"], completed["new"])
            with self.assertRaisesRegex(VerificationError, "KEY_REVOKED"):
                incumbent.sign(self.fx.view(), operation, {}, self.fx.policy["registry"])
        grants = self.fx.bind_handoff()
        package = self.fx.export(*grants)
        self.publish(self.anchor["head"])
        result = verify(package, canonical(self.fx.policy), self.accept())
        self.assertEqual(result.status, "VERIFIED")
        self.assertFalse(result.financial_effect_verified)
        self.assertEqual(parse(old_package)["chain"], parse(package)["chain"])
        self.assertEqual(self.fx.offline(old_package, **{"registry": old_policy["registry"]}).status, "VERIFIED")
        self.assertEqual(len(self.records()), 12)
        self.assertEqual(_file_digest(self.ledger), before)

    def test_crashes_approval_revocation_and_recovery_audit_commit(self):
        before = _file_digest(self.ledger)
        role = "custodian"
        incident = self.declare(role)
        original = self.fx.policy.copy()
        self.spawn("revoke", "before", 71, incident=incident)
        self.assertEqual([record["step"] for record in self.records()], ["DECLARED"])
        self.assertEqual(self.fx.view().head, original["registry"])
        self.spawn("revoke", "after", 72, incident=incident)
        revoke = self.emergency.revoke(incident, original)
        self.assertEqual(revoke, self.records()[-1])
        self.fx.policy["registry"] = revoke["registry_after"]
        args, _ = self.prepare(role, incident)
        self.spawn("approve", "before", 71, incident=incident, arguments=args)
        self.assertEqual(self.records()[-1]["step"], "REVOKED")
        self.spawn("approve", "after", 72, incident=incident, arguments=args)
        self.assertEqual(self.emergency.approve(incident, self.fx.policy, *args), self.records()[-1])
        staged = self.fx.policy.copy()
        self.spawn("recover", "before", 71, incident=incident)
        self.assertEqual(self.fx.view().head, staged["registry"])
        self.assertEqual(len(self.records()), 3)
        self.spawn("recover", "after", 72, incident=incident)
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            with self.emergency.gate(staged):
                self.fail("Unacknowledged registry commit became current")
        result = self.emergency.recover(incident, staged)
        self.fx.policy["registry"] = result["registry_after"]
        self.assertEqual(len(self.records()), 4)
        with self.assertRaises(sqlite3.IntegrityError), self.registry._db(write=True) as db:
            db.execute("DELETE FROM incidents")
        self.assertEqual(_file_digest(self.ledger), before)

    def test_actual_subprocess_keys_are_scoped_to_the_administered_request(self):
        records, _ = self.registry.read(self.fx.policy["registry"])
        for role, permitted, denied in (("producer", "propose", "accept"),
                                        ("reviewer", "acknowledge", "witness"),
                                        ("witness", "witness", "export")):
            own = self.fx.credentials[role]
            config = dict(private=str(own.private), key=own.kid, records=records, root=self.fx.policy["root"],
                          recovery=self.fx.policy["recovery"], expected=self.fx.policy["registry"])
            accepted = launch(config, {"operation": permitted, "payload": {}})
            self.assertEqual(accepted.returncode, 0)
            self.fx.view().verify(parse(accepted.stdout.rstrip()), permitted, boundary=self.fx.view().sequence)
            for request in ({"operation": denied, "payload": {}},
                            {"operation": permitted, "payload": {}, "private": str(self.fx.credentials["custodian"].private)}):
                rejected = launch(config, request)
                self.assertEqual(rejected.returncode, 1)
                self.assertEqual(json.loads(rejected.stdout), {"status": "UNTRUSTED_SIGNER"})
        step, _ = self.fx.replacement("producer", expires=self.fx.view().sequence + 2)
        self.fx.change(step)
        self.fx.change({"action": "tick"})
        with self.assertRaisesRegex(VerificationError, "KEY_EXPIRED"):
            self.fx.view().key_at(step["key"], self.fx.view().sequence, "propose")
        forged = {"body": {"version": 1, "operation": "accept", "key": self.fx.credentials["custodian"].kid,
                           "registry": self.fx.policy["registry"], "sequence": 1, "payload": {}}, "signature": ZERO * 2}
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            self.fx.view().verify(forged, "accept", boundary=self.fx.view().sequence)

    def test_rotation_and_revocation_serialize_at_same_registry_boundary(self):
        incident = self.declare("producer")
        predecessor = self.fx.policy.copy()
        rotation, _ = self.fx.replacement("producer")

        def attempt(action):
            try:
                return action()
            except VerificationError as error:
                return str(error)

        with ThreadPoolExecutor(2) as pool:
            rotating = pool.submit(attempt, lambda: {"registry_after": self.registry.change(
                rotation, predecessor["registry"])})
            revoking = pool.submit(attempt, lambda: self.emergency.revoke(incident, predecessor))
            results = (rotating.result(), revoking.result())
        self.assertEqual(sum(isinstance(item, dict) for item in results), 1)
        self.assertIn("TRUST_CHAIN_INCOMPLETE", results)
        self.fx.policy["registry"] = next(item["registry_after"] for item in results if isinstance(item, dict))
        with self.assertRaisesRegex(VerificationError, "EMERGENCY_FROZEN"):
            with self.emergency.gate(self.fx.policy):
                self.fail("Incident unexpectedly unfrozen")

    def test_disaster_loss_stale_copies_and_recovery_disagreement(self):
        before = _file_digest(self.ledger)
        healthy = self.fx.policy.copy()
        self.publish()
        branches = {"registry": self.registry.path, "custody": self.fx.fx.custodian.path,
                    "managed": self.fx.managed.path, "legacy-witness": self.fx.fx.witness.path,
                    "producer": self.fx.fx.producer.path}
        backups = {}
        for label, path in branches.items():
            saved = self.root / (label + "-backup.sqlite")
            shutil.copyfile(path, saved)
            backups[label] = saved
            lost = path.with_suffix(".lost")
            path.rename(lost)
            try:
                with self.assertRaisesRegex((VerificationError, sqlite3.Error), "TRUST_RECOVERY_REQUIRED|database"):
                    self.continuity.verify(healthy)
            finally:
                lost.rename(path)
        self.fx.change({"action": "tick"})
        self.fx.proposal, self.fx.paths = self.fx.checkpoint("later", 2)
        latest = self.fx.policy.copy()
        for label in ("managed", "registry", "legacy-witness"):
            current = branches[label]
            preserved = current.read_bytes()
            current.write_bytes(backups[label].read_bytes())
            try:
                with self.assertRaises(VerificationError):
                    self.continuity.verify(latest)
            finally:
                current.write_bytes(preserved)
        staged = self.root / "restored-unvalidated.sqlite"
        self.spawn("restore-stage", "unused", 73, backup=backups["custody"], staged=staged)
        restored = CustodyReader(staged, self.fx.fx.trust, self.fx.fx.witness.latest)
        isolated = Continuity(self.registry.reader(), self.fx.managed, restored, branches["producer"])
        with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
            isolated.verify(latest)
        broken = branches["registry"].read_bytes()
        branches["registry"].write_bytes(b"not SQLite")
        try:
            with self.assertRaises(VerificationError):
                self.continuity.verify(latest)
        finally:
            branches["registry"].write_bytes(broken)
        with self.assertRaisesRegex(VerificationError, "FRESHNESS_UNVERIFIABLE"):
            self.continuity.verify({**latest, "witness": None})
        # A coordinated rollback of all stores plus the externally trusted pins is outside the model.
        for label, current in branches.items():
            current.write_bytes(backups[label].read_bytes())
        self.assertEqual(self.continuity.verify(healthy)[1].head, healthy["registry"])
        with self.assertRaises(VerificationError):
            self.continuity.verify(latest)
        self.assertEqual(_file_digest(self.ledger), before)
