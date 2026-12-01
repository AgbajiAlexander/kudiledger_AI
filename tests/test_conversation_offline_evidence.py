import copy
import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

from app.conversation.durable import _file_digest
from tests import test_conversation_custody as fixtures
from tests.admission_crypto import canonical, sha
from tests.conversation_custody import CustodyError, database
from tests.conversation_evidence_export import Credential, EvidenceExporter, ManagedWitness, legacy_records
from tests.conversation_identity import (
    ARTIFACT, RECOVERY, ROOT, ZERO, IdentityRegistry, RegistryView, VerificationError, key_id, parse, wire,
)
from tests.conversation_offline_evidence import checkpoint_claim, verify


REGISTRY_CHILD = """
import json, os, sys
from tests.conversation_identity import IdentityRegistry
data = json.load(sys.stdin)
registry = IdentityRegistry(data["path"], bytes.fromhex(data["root"]), bytes.fromhex(data["recovery"]),
                            data["private"])
if data["phase"] == "before":
    original = registry._insert
    def stop(*args):
        original(*args)
        os._exit(61)
    registry._insert = stop
registry.change(data["change"], data["previous"])
os._exit(62)
"""

# The exporter process receives its own signing handle and public trust only.
EXPORT_CHILD = fixtures.CHILD.split("if phase.startswith(", 1)[0] + """
from tests.test_conversation_custody import checkpoints
from tests.conversation_identity import RegistryReader
from tests.conversation_evidence_export import Credential, EvidenceExporter, ManagedWitness
from tests.conversation_handoff import Handoff
value = json.loads(bytes.fromhex(data["proposal"][0]))
point = checkpoints(value)
history_store = DurableConversation(paths["snapshot"], store.source, restored=point.conversation,
                                     live_authority=store, clock=lambda: now)
history_replay = ReplayRetention(paths["financial"], replay.source_id, paths["archives"],
                                  restored_from=point.replay.backup_sha256, checkpoint=point.replay)
history_customers = CustomerRequests(paths["financial"], customers.source_id, customers.schema_digest,
                                     CustomerRequests._identity(paths["financial"]), checkpoint=point.customer,
                                     restored_from=point.customer.backup_sha256)
history = ConversationLedgerFixture(history_store, ledger, history_replay, history_customers,
                                     checkpoint=point, live=adapter)
handoff = Handoff(investigation, CustodyReader(paths["custody_db"], trust, witness))
policy = data["policy"]
registry = RegistryReader(paths["registry"], bytes.fromhex(policy["root"]), bytes.fromhex(policy["recovery"]))
managed = ManagedWitness(paths["managed"], None, registry, lambda: policy)
credential = Credential(data["case_key_id"], paths["case_private"])
exporter = EvidenceExporter(paths["exports"], handoff, credential, registry, managed, lambda: policy)
if phase == "before":
    stop(exporter, "_insert")
else:
    stop(exporter, "export")
exporter.export(data["case"], data["token"], history, decode(data["approval"]), data["handoff"],
                grant=data["grant"], ack=data["ack"])
"""


class TestConversationOfflineEvidence(unittest.TestCase):
    def setUp(self):
        self.case_fixture = fixtures.TestConversationCustody()
        self.addCleanup(self.case_fixture.doCleanups)
        self.case_fixture.setUp()
        self.fx = self.case_fixture
        self.root_path, root = self.fx.key("registry-root")
        self.recovery_path, recovery = self.fx.key("outside-recovery")
        self.registry = IdentityRegistry(self.fx.root / "registry.sqlite", root, recovery, self.root_path)
        self.registry.initialize()
        self.policy = {
            "version": 1, "root": root.hex(), "recovery": recovery.hex(), "registry": ZERO, "witness": ZERO,
            "legacy": {"producer": self.fx.trust.producer.hex(), "custodian": self.fx.trust.custodian.hex(),
                       "identity": self.fx.trust.identity},
            "services": {role: role + "-identity" for role in ("producer", "custodian", "witness", "case")},
            "sources": {"conversation": self.fx.trust.conversation,
                        "ledger": sha([1, self.fx.trust.replay, self.fx.trust.customer]),
                        "replay": self.fx.trust.replay, "customer": self.fx.trust.customer},
            "case": None, "reviewer": self.fx.fx.fx.staff["ACCOUNTANT"][0]["user_id"], "grant": None,
        }
        self.credentials = {}
        for role in ("producer", "custodian", "witness", "case", "reviewer"):
            change, credential = self.replacement(role, action="enroll")
            self.change(change)
            self.credentials[role] = credential
        self.managed = ManagedWitness(self.fx.root / "managed.sqlite", self.credentials["witness"],
                                      self.registry.reader(), self.policy.copy)
        self.managed.initialize()
        self.exporter = EvidenceExporter(self.fx.root / "export.sqlite", self.fx.handoff, self.credentials["case"],
                                         self.registry.reader(), self.managed, self.policy.copy)
        self.exporter.initialize()

    def replacement(self, role, *, action="rotate", identity=None, expires=None):
        private, public = self.fx.key("managed-" + role + "-" + str(len(list(self.fx.root.glob("*.pem")))))
        identity = identity or (self.policy["reviewer"] if role == "reviewer" else self.policy["services"][role])
        kid = key_id(role, public)
        change = dict(action=action, role=role, identity=identity, key=kid, public=public.hex(), expires=expires)
        if action != "enroll":
            change["old"] = self.credentials[role].kid
        return change, Credential(kid, private)

    def change(self, event):
        self.policy["registry"] = self.registry.change(event, self.policy["registry"])

    def view(self):
        return self.registry.read(self.policy["registry"])[1]

    def sign(self, role, operation, payload, *, view=None):
        view = view or self.view()
        return self.credentials[role].sign(view, operation, payload, self.policy["registry"])

    def certify(self, *, producer=None, custodian=None):
        items, head = legacy_records(self.fx.reader)
        item = items[-1]
        claim = checkpoint_claim(item, head, item["proposal"]["body"]["previous"])
        item.update(producer=producer or self.sign("producer", "propose", claim),
                    custodian=custodian or self.sign("custodian", "accept", claim))
        self.policy["witness"] = self.managed.observe(item)
        return item

    def checkpoint(self, label, sequence):
        proposal, paths = self.fx.capture(label, sequence)
        self.fx.publish(proposal, paths)
        self.certify()
        return proposal, paths

    def ready(self, *, checkpoint=True):
        self.case, self.token = self.fx.grant()
        if checkpoint:
            self.proposal, self.paths = self.checkpoint("portable", 1)
        return self.bind_handoff()

    def bind_handoff(self):
        self.history = self.fx.history(self.proposal, self.paths)
        self.approval = self.fx.approval(self.case)
        self.bundle = self.fx.handoff.deliver(self.case, self.token, self.history, self.approval)
        self.fx.handoff.acknowledge(self.case, self.token, self.history, self.approval,
                                    self.bundle.handoff, "acknowledge " + self.bundle.commitment)
        with self.fx.fx.store._transaction(read=True) as db:
            self.policy["grant"] = db.execute("SELECT digest FROM investigation_cases WHERE id=?",
                                              (self.case,)).fetchone()[0]
            audit = db.execute("SELECT digest FROM evidence_handoffs WHERE id=?", (self.bundle.handoff,)).fetchone()[0]
            acknowledgement = db.execute("SELECT digest FROM evidence_acknowledgements WHERE id=?",
                                         (self.bundle.handoff,)).fetchone()[0]
        self.policy["case"] = self.case
        scope = {name: self.policy[name] for name in ("case", "reviewer", "grant")}
        scope.update(checkpoint=self.bundle.checkpoint, reveal=False)
        grant = self.sign("case", "grant", scope)
        ack = self.sign("reviewer", "acknowledge", {**scope, "id": self.bundle.handoff, "audit": audit,
                                                   "bundle": self.bundle.commitment, "acknowledgement": acknowledgement})
        return grant, ack

    def export(self, grant, ack):
        return self.exporter.export(self.case, self.token, self.history, self.approval, self.bundle.handoff,
                                    grant=grant, ack=ack)

    def offline(self, raw, **changes):
        trust = canonical({**self.policy, **changes})
        return verify(raw, trust, hashlib.sha256(trust).hexdigest())

    def test_portable_export_offline_cli_freshness_and_revoked_reviewer(self):
        grant, ack = self.ready()
        before = _file_digest(self.fx.fx.fx.path)
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            self.export(grant, {**ack, "signature": "0" * 128})
        self.assertEqual(_file_digest(self.fx.fx.fx.path), before)
        raw = self.export(grant, ack)
        self.assertEqual(raw, self.export(grant, ack))
        result = self.offline(raw)
        self.assertEqual((result.status, result.freshness, result.financial_report, result.financial_effect_verified),
                         ("VERIFIED", "LATEST_WITNESSED", "VERIFIED_COMMITTED", False))
        self.assertEqual(self.offline(raw, witness=None).status, "FRESHNESS_UNVERIFIABLE")
        for secret in (b"Example", self.token.encode(), b"PRIVATE KEY", b".sqlite"):
            self.assertNotIn(secret, raw)
        package, trust = self.fx.root / "package.json", self.fx.root / "offline-trust.json"
        package.write_bytes(raw)
        trust.write_bytes(canonical(self.policy))
        cmd = [sys.executable, "-m", "tests.verify_conversation_evidence", str(package),
               "--trust", str(trust), "--trust-sha256", _file_digest(trust)]
        financial = self.fx.fx.fx.path
        withheld = financial.with_suffix(".withheld")
        financial.rename(withheld)
        try:
            child = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        finally:
            withheld.rename(financial)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(json.loads(child.stdout)["status"], "VERIFIED")
        self.fx.review.revoke_case(self.case)
        with self.assertRaises(PermissionError):
            self.export(grant, ack)
        self.assertEqual(self.offline(raw).status, "VERIFIED")
        self.assertEqual(_file_digest(self.fx.fx.fx.path), before)

    def test_wrong_roles_unknown_signer_rotation_race_and_backdated_key(self):
        self.assertFalse(hasattr(self.managed.registry, "change"))
        self.assertFalse(hasattr(self.exporter.registry, "private"))
        for role, operation in (("producer", "accept"), ("producer", "witness"), ("reviewer", "witness"),
                                ("reviewer", "accept"), ("custodian", "acknowledge")):
            with self.subTest(role=role, operation=operation), self.assertRaisesRegex(VerificationError, "UNTRUSTED_SIGNER"):
                self.sign(role, operation, {})
        change, new = self.replacement("producer")
        competing, alternative = self.replacement("producer")
        old = self.credentials["producer"]
        predecessor = self.policy["registry"]
        def rotate(candidate):
            try:
                return self.registry.change(candidate, predecessor)
            except VerificationError as error:
                return str(error)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(rotate, (change, competing)))
        self.assertEqual(results.count("TRUST_CHAIN_INCOMPLETE"), 1)
        if results[0] == "TRUST_CHAIN_INCOMPLETE":
            new = alternative
        self.policy["registry"] = next(item for item in results if item != "TRUST_CHAIN_INCOMPLETE")
        self.credentials["producer"] = new
        self.assertEqual(self.sign("producer", "propose", {})["body"]["key"], new.kid)
        with self.assertRaisesRegex(VerificationError, "KEY_RETIRED"):
            old.sign(self.view(), "propose", {"issued_at": "backdated"}, self.policy["registry"])
        now = self.view()
        backdated = wire(old.private, ARTIFACT, {"version": 1, "operation": "propose", "key": old.kid,
                                                "sequence": now.sequence, "registry": now.head,
                                                "payload": {"issued_at": "before rotation"}})
        with self.assertRaisesRegex(VerificationError, "KEY_RETIRED"):
            now.verify(backdated, "propose", boundary=now.sequence)
        with self.assertRaisesRegex(VerificationError, "UNTRUSTED_SIGNER"):
            self.view().key_at("unknown", self.view().sequence, "accept")
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            self.registry.read(predecessor)

    def test_registry_rejects_forged_rotation_role_replacement_and_reused_key(self):
        records, view = self.registry.read(self.policy["registry"])
        candidate, _ = self.replacement("producer")
        bad_role, _ = self.replacement("custodian")
        bad_role.update({"identity": candidate["identity"], "old": candidate["old"]})
        enroll_record = records[0]["body"]["change"]
        reused = {**candidate, "key": enroll_record["key"], "public": enroll_record["public"]}
        for change in (bad_role, reused, {**candidate, "old": "missing"}):
            with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
                self.registry.change(change, view.head)
        forged = wire(self.credentials["producer"].private, ROOT,
                      {"version": 1, "sequence": view.sequence + 1, "previous": view.head, "change": candidate})
        with self.assertRaisesRegex(VerificationError, "SIGNATURE_INVALID"):
            RegistryView([*records, forged], self.registry.root, self.registry.recovery, sha(forged))
        self.assertEqual(self.view().head, view.head)

    def test_rotation_preserves_old_witnesses_and_rejects_new_retired_acceptance(self):
        self.case, self.token = self.fx.grant()
        self.proposal, self.paths = self.checkpoint("previous", 1)
        old_grant, old_ack = self.bind_handoff()
        old_package = self.export(old_grant, old_ack)
        old_policy = self.policy.copy()
        for role in ("producer", "custodian", "witness"):
            event, replacement = self.replacement(role)
            self.change(event)
            self.credentials[role] = replacement
        self.managed.credential = self.credentials["witness"]
        self.proposal, self.paths = self.fx.capture("new", 2)
        self.fx.publish(self.proposal, self.paths)
        with self.assertRaisesRegex(CustodyError, "CHECKPOINT_STALE"):
            self.export(old_grant, old_ack)
        with self.assertRaisesRegex(VerificationError, "TRUST_CHAIN_INCOMPLETE"):
            self.certify(custodian=parse(old_package)["chain"][0]["custodian"])
        self.certify()
        fresh = self.export(*self.bind_handoff())
        self.assertEqual(len(parse(fresh)["chain"]), 2)
        self.assertEqual(self.offline(fresh).status, "VERIFIED")
        reversed_chain = parse(fresh)
        reversed_chain["chain"].reverse()
        self.assertEqual(self.offline(canonical(reversed_chain)).status, "PAIR_CONTINUITY_UNKNOWN")
        self.assertEqual(self.offline(old_package).status, "TRUST_CHAIN_INCOMPLETE")
        self.assertEqual(self.offline(old_package, **{k: old_policy[k] for k in ("registry", "witness")}).status,
                         "VERIFIED")
        self.assertEqual(self.offline(fresh, witness=old_policy["witness"]).status, "CHECKPOINT_STALE")
        self.change({"action": "revoke", "identity": self.policy["services"]["custodian"],
                     "old": self.credentials["custodian"].kid, "reason": "compromise"})
        with self.assertRaisesRegex(VerificationError, "KEY_REVOKED"):
            self.sign("custodian", "accept", {})
        carried = self.export(*self.bind_handoff())
        self.assertEqual(self.offline(carried).status, "VERIFIED")
        self.assertEqual(parse(carried)["chain"], parse(fresh)["chain"])
        incomplete = copy.deepcopy(parse(carried))
        incomplete["registry"].pop()
        self.assertEqual(self.offline(canonical(incomplete)).status, "TRUST_CHAIN_INCOMPLETE")

    def test_revocation_expiration_recovery_and_no_self_authorization(self):
        for role in ("producer", "custodian", "witness"):
            old = self.credentials[role]
            self.change({"action": "revoke", "identity": self.policy["services"][role],
                         "old": old.kid, "reason": "compromise"})
            operation = {"producer": "propose", "custodian": "accept", "witness": "witness"}[role]
            with self.assertRaisesRegex(VerificationError, "KEY_REVOKED"):
                self.sign(role, operation, {})
            change, new = self.replacement(role, action="recover")
            previous = self.policy["registry"]
            statement = {"previous": previous, "sequence": self.view().sequence + 1, "change": change}
            with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
                self.registry.recover(change, previous, wire(old.private, RECOVERY, statement))
            self.policy["registry"] = self.registry.recover(change, previous,
                                                           wire(self.recovery_path, RECOVERY, statement))
            self.credentials[role] = new
            self.assertEqual(self.sign(role, operation, {})["body"]["key"], new.kid)
        event, new_case = self.replacement("case", expires=self.view().sequence + 2)
        self.change(event)
        self.credentials["case"] = new_case
        self.change({"action": "tick"})
        with self.assertRaisesRegex(VerificationError, "KEY_EXPIRED"):
            self.sign("case", "grant", {})
        self.change({"action": "revoke", "identity": self.policy["services"]["case"],
                     "old": new_case.kid, "reason": "authorization_removed"})
        event, _ = self.replacement("case", action="recover")
        previous = self.policy["registry"]
        proof = wire(self.recovery_path, RECOVERY, {"previous": previous, "sequence": self.view().sequence + 1,
                                                     "change": event})
        with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
            self.registry.recover(event, previous, proof)

    def test_package_mutation_scope_chain_and_file_format_negatives(self):
        grant, ack = self.ready()
        original = self.export(grant, ack)
        baseline = parse(original)
        for mutate, status in (
            (lambda d: d["manifest"].update(original_id="hidden"), "DISCLOSURE_UNAUTHORIZED"),
            (lambda d: d["manifest"].update(draft="a" * 64), "EVIDENCE_TAMPERED"),
            (lambda d: d["manifest"].update(case="other"), "DISCLOSURE_UNAUTHORIZED"),
            (lambda d: d["chain"].clear(), "TRUST_CHAIN_INCOMPLETE"),
            (lambda d: d["chain"][0]["proposal"]["body"]["ledger"].update(sha256="a" * 64), "SIGNATURE_INVALID"),
            (lambda d: d["ack"]["body"].update(key=self.credentials["custodian"].kid), "UNTRUSTED_SIGNER"),
            (lambda d: d["registry"].pop(), "TRUST_CHAIN_INCOMPLETE"),
            (lambda d: d.update(filename="../../finance.sqlite"), "EVIDENCE_TAMPERED"),
        ):
            with self.subTest(expected=status):
                package = copy.deepcopy(baseline)
                mutate(package)
                self.assertEqual(self.offline(canonical(package)).status, status)
        self.assertEqual(self.offline(original, reviewer="unrelated").status, "DISCLOSURE_UNAUTHORIZED")
        for malformed in (b'{"id":1,"id":2}', b"{" + b"x" * 1_048_576, original + b" "):
            self.assertEqual(self.offline(malformed).status, "EVIDENCE_TAMPERED")
        trust = canonical(self.policy)
        self.assertEqual(verify(original, trust, "0" * 64).status, "UNTRUSTED_SIGNER")
        altered = canonical({**self.policy, "root": self.policy["recovery"]})
        self.assertEqual(verify(original, altered, hashlib.sha256(trust).hexdigest()).status, "UNTRUSTED_SIGNER")

    def test_registry_process_boundaries_and_root_state_recovery(self):
        def child(event, phase, status):
            data = dict(path=str(self.registry.path), private=str(self.root_path), change=event, phase=phase,
                        root=self.policy["root"], recovery=self.policy["recovery"], previous=self.policy["registry"])
            run = subprocess.run([sys.executable, "-c", REGISTRY_CHILD], input=json.dumps(data), text=True,
                                 capture_output=True, check=False, timeout=45)
            self.assertEqual(run.returncode, status, run.stderr)
        original = self.view().sequence
        new, _ = self.replacement("producer", action="enroll", identity="spare-producer")
        child(new, "before", 61)
        self.assertEqual(self.view().sequence, original)
        child(new, "after", 62)
        old_db = self.fx.root / "older-registry.sqlite"
        shutil.copyfile(self.registry.path, old_db)
        self.refresh_committed_root()
        self.assertEqual(self.view().sequence, original + 1)
        rotation, _ = self.replacement("custodian")
        child(rotation, "before", 61)
        self.assertEqual(self.view().sequence, original + 1)
        revoke = {"action": "revoke", "identity": self.policy["services"]["custodian"],
                  "old": self.credentials["custodian"].kid, "reason": "compromise"}
        child(revoke, "after", 62)
        self.refresh_committed_root()
        with self.assertRaisesRegex(VerificationError, "KEY_REVOKED"):
            self.sign("custodian", "accept", {})
        old = IdentityRegistry(old_db, self.registry.root, self.registry.recovery, self.root_path)
        with self.assertRaisesRegex(VerificationError, "TRUST_RECOVERY_REQUIRED"):
            old.recover(rotation, self.policy["registry"], {"invalid": True})

    def refresh_committed_root(self):
        # Trusted fixture coordinator verifies the signed next committed record after response loss.
        with self.registry._db() as db:
            records = self.registry._records(db)
        self.assertEqual(records[-1]["body"]["previous"], self.policy["registry"])
        head = sha(records[-1])
        self.registry.read(head)
        self.policy["registry"] = head

    def test_export_process_exits_and_package_recovery_do_not_change_ledger(self):
        grant, ack = self.ready()
        before = _file_digest(self.fx.fx.fx.path)
        a = self.fx.fx
        data = dict(store=str(a.store.path), ledger=str(a.fx.path), archives=str(a.archives),
                    conversation_source=a.store.source, replay_source=a.replay.source_id,
                    customer_source=a.customers.source_id, schema=a.customers.schema_digest,
                    identity=a.customers.file_identity, route={}, token=self.token, at=a.now.isoformat(),
                    producer_pub=self.fx.trust.producer.hex(), custodian_pub=self.fx.trust.custodian.hex(),
                    case=self.case, handoff=self.bundle.handoff, policy=self.policy, grant=grant, ack=ack,
                    case_key_id=self.credentials["case"].kid)
        data["files"] = {key: str(value) for key, value in {
            "witness": self.fx.witness.path, "custody_db": self.fx.custodian.path, "archives": a.archives,
            "snapshot": self.paths[0], "financial": self.paths[1], "registry": self.registry.path,
            "managed": self.managed.path, "exports": self.exporter.path, "case_private": self.credentials["case"].private,
        }.items()}
        for name, envelope in (("proposal", self.proposal), ("approval", self.approval)):
            data[name] = [envelope.content.hex(), envelope.signature.hex()]
        for phase, count in (("before", 0), ("after", 1)):
            run = subprocess.run([sys.executable, "-c", EXPORT_CHILD], input=json.dumps({**data, "phase": phase}),
                                 capture_output=True, text=True, check=False, timeout=55)
            self.assertEqual(run.returncode, 57, run.stderr)
            with database(self.exporter.path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM exports").fetchone()[0], count)
        self.assertEqual(self.offline(self.export(grant, ack)).status, "VERIFIED")
        self.assertEqual(_file_digest(self.fx.fx.fx.path), before)
