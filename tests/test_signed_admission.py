import hashlib
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from app.operations.mapping_catchup import fingerprint
from app.operations.tenant_readiness import verify_tenant_readiness
from app.services.financial_authorization import FinancialCapability, require_financial_permission
from tests import fence_restore_harness as restore
from tests.durable_admission_journal import DecisionRegistry
from tests import signed_admission_harness as trust
from tests import test_fence_restore_admission as fixtures


BASELINE = "9b276ac0782a6df83f7f34d829e8b69993a792df"
ARTIFACT = b"KudiLedger disposable artifact descriptor v1"
NOW = 1_800_000_000


class TestSignedAdmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = TemporaryDirectory(prefix="kld-synthetic-signing-")
        cls.addClassCleanup(root.cleanup)
        cls.root = Path(root.name)
        cls.keys = {}
        for role in sorted(trust.ROLES):
            key_id = f"synthetic-{role}"
            private = cls.root / f"{key_id}.pem"
            if trust.openssl("genpkey", "-algorithm", "ED25519", "-out", private).returncode:
                raise RuntimeError("Synthetic Ed25519 key generation failed")
            public = trust.openssl("pkey", "-in", private, "-pubout", "-outform", "DER")
            if public.returncode:
                raise RuntimeError("Synthetic Ed25519 public key export failed")
            cls.keys[key_id] = trust.TrustedKey(key_id, role, public.stdout)

    def setUp(self):
        self.context = dict(version=1, **trust.SYNTHETIC_OPERATION,
                            environment="synthetic-loopback", repository="agbajialexander/kudiledger_ai",
                            revision=BASELINE, artifact_sha256=hashlib.sha256(ARTIFACT).hexdigest(),
                            build_provenance_sha256=trust.sha({"builder": "fixture", "revision": BASELINE}),
                            backup_id="synthetic-backup-12", source_id="synthetic-source",
                            capture_event="synthetic-capture", capture_sequence=12,
                            custody_sha256=trust.sha({"custodian": "synthetic-backup-custodian", "transfer": "fixture"}),
                            sqlite_runtime=sqlite3.sqlite_version, epoch=1, versions=[1, 2, 3])
        for binding in ("backup", "frozen", "fence", "readiness", "reconciliation"):
            self.context[f"{binding}_sha256"] = trust.sha(binding)
        journal_root = TemporaryDirectory(prefix="kld-signed-decisions-")
        self.addCleanup(journal_root.cleanup)
        self.registry = DecisionRegistry._initialize(Path(journal_root.name))
        self.context["target_id"] = trust.custody_target_id(self.registry)

    def signed(self, changes=None, omit=None):
        claims = {**self.context, "case_id": str(uuid4()), "approval_id": str(uuid4()),
                  "issued_at": NOW - 10, "expires_at": NOW + 60, **(changes or {})}
        signatures = []
        with TemporaryDirectory(prefix="kld-test-sign-message-") as folder:
            data = Path(folder) / "evidence"
            for key_id, key in self.keys.items():
                if key.role == omit:
                    continue
                metadata = {"key_id": key_id, "authority": key.authority, "role": key.role, "algorithm": "Ed25519"}
                data.write_bytes(trust.signature_message(claims, metadata))
                result = trust.openssl("pkeyutl", "-sign", "-inkey", self.root / f"{key_id}.pem",
                                       "-rawin", "-in", data)
                self.assertEqual(result.returncode, 0)
                signatures.append({**metadata, "signature": result.stdout.hex()})
        return {"claims": claims, "signatures": signatures}

    def verifier(self, keys=None, target=None):
        return trust.SignedAdmission(self.keys if keys is None else keys, self.context, self.registry,
                                     target_path=target)

    def assert_invalid(self, reason, envelope, keys=None, now=NOW):
        wire = envelope if isinstance(envelope, bytes) else trust.canonical(envelope)
        with self.assertRaisesRegex(trust.TrustRejected, f"^{reason}$"):
            self.verifier(keys).verify(wire, now=now)

    def test_signatures_require_distinct_authorities_and_proper_roles(self):
        envelope = self.signed()
        self.assertEqual(self.verifier().verify(trust.canonical(envelope), now=NOW), envelope["claims"])
        self.assert_invalid("required_approvals_missing", self.signed(omit="security-reviewer"))
        entry = envelope["signatures"][0]
        self.assert_invalid("wrong_or_duplicate_role",
                            {**envelope, "signatures": [entry, entry, *envelope["signatures"][2:]]})
        entry["role"] = "security-reviewer"
        self.assert_invalid("wrong_or_duplicate_role", envelope)
        key_id = next(iter(self.keys))
        alias = replace(self.keys[key_id], authority="synthetic-alias", role="security-reviewer")
        with self.assertRaisesRegex(trust.TrustRejected, "duplicate_trusted_authority"):
            self.verifier({**self.keys, "synthetic-alias": alias})

    def test_tampered_signature_claim_key_and_revocation(self):
        envelope = self.signed()
        key_id = envelope["signatures"][0]["key_id"]
        keys = {k: v for k, v in self.keys.items() if k != key_id}
        self.assert_invalid("untrusted_signing_key", envelope, keys)
        self.assert_invalid("untrusted_signing_key", envelope,
                            {**self.keys, key_id: replace(self.keys[key_id], revoked=True)})
        self.assert_invalid("invalid_signature", {**envelope, "claims": {
            **envelope["claims"], "case_id": str(uuid4()),
        }})
        previous = envelope["signatures"][0]["signature"]
        envelope["signatures"][0]["signature"] = ("1" if previous[0] == "0" else "0") + previous[1:]
        self.assert_invalid("invalid_signature", envelope)
        envelope["signatures"][0]["signature"] = envelope["signatures"][1]["signature"]
        self.assert_invalid("invalid_signature", envelope)
        with self.assertRaisesRegex(trust.TrustRejected, "invalid_trusted_key"):
            self.verifier({**self.keys, key_id: replace(self.keys[key_id], public_der=b"malformed")})

    def test_canonical_encoding_fields_and_supported_formats(self):
        envelope = self.signed()
        raw = trust.canonical(envelope)
        self.assert_invalid("noncanonical_encoding", raw + b"\n")
        self.assert_invalid("duplicate_field", raw.replace(b'"epoch":1', b'"epoch":1,"epoch":1'))
        self.assert_invalid("invalid_encoding", b'{"claims":NaN}')
        self.assert_invalid("unexpected_fields", {**envelope, "public_key": "untrusted"})
        self.assert_invalid("unexpected_fields", {**envelope, "claims": {**envelope["claims"], "superuser": True}})
        self.assert_invalid("unsupported_version", {**envelope, "claims": {**envelope["claims"], "version": 2}})
        self.assert_invalid("unsupported_schema", {**envelope, "claims": {**envelope["claims"], "versions": [1, 3]}})
        envelope["signatures"][0]["algorithm"] = "HS256"
        self.assert_invalid("unsupported_algorithm", envelope)

    def test_valid_signatures_cannot_override_current_policy_or_time(self):
        for field, changed in (
            ("environment", "another-environment"), ("purpose", "other-purpose"), ("operation", "backup-only"),
            ("scope", "unsafe-operation"), ("artifact_sha256", "a" * 64), ("backup_sha256", "b" * 64),
            ("target_id", "wrong-target"), ("epoch", 2), ("versions", [1, 2]),
            ("revision", "a" * 40), ("backup_id", "older-snapshot"), ("capture_sequence", 11),
            ("build_provenance_sha256", "c" * 64), ("custody_sha256", "d" * 64),
        ):
            with self.subTest(field=field):
                self.assert_invalid("admission_policy_mismatch", self.signed({field: changed}))
        self.assert_invalid("approval_outside_time_policy", self.signed({"expires_at": NOW}))
        self.assert_invalid("approval_outside_time_policy", self.signed({"issued_at": NOW + 16}))
        self.assert_invalid("approval_outside_time_policy", self.signed({"expires_at": NOW + 301}))

    def test_case_and_approval_single_use_is_atomic(self):
        envelope = self.signed()
        claims = self.verifier().verify(trust.canonical(envelope), now=NOW)

        def consume():
            try:
                self.registry._reserve_verified(claims, trust.sha(envelope), trust.sha("verified fixture roles"), NOW)
                return "consumed"
            except trust.TrustRejected as error:
                return str(error)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: consume(), range(2)))
        self.assertCountEqual(results, ["consumed", "replayed_decision"])
        for field in ("approval_id", "case_id"):
            with self.assertRaisesRegex(trust.TrustRejected, "replayed_decision"):
                self.registry._reserve_verified({**claims, field: str(uuid4())}, trust.sha(envelope),
                                                trust.sha("verified fixture roles"), NOW)

    def fixture(self, problem=None):
        fx = fixtures.TestFenceRestoreAdmission()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        source = fx.seed_and_fence()
        if problem == "readiness":
            with source.connect() as db:
                db.execute("DELETE FROM organization_memberships WHERE organization_id=? AND role='OWNER'", (fx.org,))
        elif problem == "recovery":
            with source.connect() as db:
                db.execute("UPDATE recovery_attempts SET stage='sending' WHERE id=?", (fx.pending_recovery,))
        backup = fx.backup()
        if problem == "later":
            source.record_expense(fx.owner, fx.business, "SIGNED-LATER", "Travel", "Synthetic later note", "0.10", True)
        frozen = fx.frozen()
        manifest = restore.capture_fixture_manifest(fx.lab.backup)
        if problem == "fence":
            trigger = next(row[1] for row in manifest.schema if row[1].startswith("test_epoch_"))
            with closing(sqlite3.connect(fx.lab.backup)) as db, db:
                db.execute(f"DROP TRIGGER {trigger}")
            backup = fingerprint(fx.lab.backup)
        self.context.update(backup_sha256=backup, frozen_sha256=frozen, fence_sha256=manifest.sha256,
                            readiness_sha256=trust.sha(verify_tenant_readiness(fx.lab.backup)),
                            sqlite_runtime=manifest.runtime)
        self.context["reconciliation_sha256"] = trust.sha(trust.reconciliation_binding(self.context, fx.lab))
        return fx, manifest

    def restore(self, fx, manifest, wire, artifact=ARTIFACT, target_id=None):
        return self.verifier(target=fx.lab.destination).restore_and_admit(
            wire, now=NOW, lab=fx.lab, manifest=manifest, artifact=artifact,
            target_id=target_id or self.context["target_id"],
        )

    def test_signed_admission_checks_files_and_preserves_user_scope(self):
        fx, manifest = self.fixture()
        envelope = self.signed()
        wire = trust.canonical(envelope)
        with self.assertRaisesRegex(trust.TrustRejected, "runtime_binding_mismatch"):
            self.restore(fx, manifest, wire, artifact=b"substituted test binary")
        with self.assertRaisesRegex(trust.TrustRejected, "runtime_binding_mismatch"):
            self.restore(fx, manifest, wire, target_id="different-target")
        with self.assertRaisesRegex(trust.TrustRejected, "unowned_fixture"):
            self.verifier(target=fx.lab.frozen).restore_and_admit(
                wire, now=NOW, lab=fx.lab, manifest=manifest, artifact=ARTIFACT, target_id=self.context["target_id"],
            )
        original = fx.lab.backup.read_bytes()
        fx.lab.backup.write_bytes(original + b"changed")
        with self.assertRaisesRegex(trust.TrustRejected, "snapshot_binding_mismatch"):
            self.restore(fx, manifest, wire)
        fx.lab.backup.write_bytes(original)
        self.assertFalse(fx.lab.destination.exists())
        evidence, writer = self.restore(fx, manifest, wire)
        owner = writer.login("owner@example.test", fx.password)
        cashier = writer.login("cashier@example.test", fx.password)
        self.assertEqual(writer.get_balance(owner, fx.business, fx.customer).as_integer_ratio(), (3749, 50))
        with writer.connect() as db:
            db.execute("BEGIN")
            with self.assertRaises(PermissionError):
                require_financial_permission(db, cashier, fx.org, fx.branch, FinancialCapability.CUSTOMER_READ)
        with self.assertRaisesRegex(trust.TrustRejected, "replayed_decision"):
            self.restore(fx, manifest, wire)
        with self.assertRaisesRegex(restore.RestoreRejected, "destination_exists"):
            self.restore(fx, manifest, trust.canonical(self.signed()))
        self.evidence = {"case_id": envelope["claims"]["case_id"], "roles_verified": sorted(trust.ROLES),
                         "envelope_sha256": trust.sha(envelope), "admission": evidence, "balance_kobo": 7498,
                         "substitution_rejected": True, "replay_rejected": True, "revoked_grant_denied": True}

    def test_valid_signatures_cannot_bypass_failed_restore_safeguards(self):
        for problem, reason in (("later", "source_reconciliation_required"),
                                ("recovery", "unresolved_recovery_evidence"),
                                ("readiness", "tenant_not_ready"), ("fence", "fence_inventory_mismatch"),
                                ("publication", "publication_failed")):
            with self.subTest(problem=problem):
                fx, manifest = self.fixture(problem)
                wire = trust.canonical(self.signed())
                self.verifier().verify(wire, now=NOW)
                if problem == "publication":
                    with patch("app.operations.pilot.os.link", side_effect=InterruptedError):
                        with self.assertRaisesRegex(restore.RestoreRejected, reason):
                            self.restore(fx, manifest, wire)
                else:
                    with self.assertRaisesRegex(restore.RestoreRejected, reason):
                        self.restore(fx, manifest, wire)
                self.assertFalse(fx.lab.destination.exists())
                with self.assertRaisesRegex(restore.RestoreRejected, "writer_admission_required"):
                    fx.lab.issue_writer()
                with self.assertRaisesRegex(trust.TrustRejected, "replayed_decision"):
                    self.restore(fx, manifest, wire)
