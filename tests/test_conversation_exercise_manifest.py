"""Synthetic regression coverage for the independent acceptance inventory."""

import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from tests.admission_crypto import canonical, sha
from tests.conversation_exercise_manifest import HOSTS, PROBES, accept, build
from tests.conversation_identity import ZERO, VerificationError
from tests.conversation_recovery_exercise import exercise
from tests.conversation_trust_envelope import digest


class TestExerciseManifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = exercise()
        cls.package["report"]["worktree_dirty"] = False  # Synthetic clean-checkout metadata.

    def setUp(self):
        self.package = copy.deepcopy(type(self).package)
        report, evidence = self.package["report"], self.package["evidence"]
        self.trust = dict(version=1, commit=report["commit"], report=sha(self.package),
                          anchor=sha(evidence["anchor"]), retainer=evidence["retainer_public"],
                          retention_head=report["references"]["final_retention"], roster={}, mode="synthetic")
        self.observations = dict(hosts={role: str(uuid4()) for role in HOSTS},
                                 financial=report["financial_digest"].copy(), classification="SIMULATED",
                                 probes=dict.fromkeys(PROBES, "12" * 32),
                                 stages=dict.fromkeys(map(str, range(1, 20)), "34" * 32))
        self.manifest = build(canonical(self.package), canonical(self.trust), self.observations, ZERO)

    def evaluate(self, manifest_pin=None, head=ZERO):
        raw = canonical(self.manifest)
        trust = canonical(self.trust)
        return accept(raw, manifest_pin if manifest_pin is not None else digest(raw),
                      canonical(self.package), trust, digest(trust), [], head)

    def test_valid_inventory_is_verified_as_of_independent_pins(self):
        result = self.evaluate()
        self.assertEqual(result["stage_b"], "NOT_VERIFIED")
        self.assertEqual(result["observations"], "SIMULATED")
        self.assertEqual(set(result["signoff"].values()), {"PENDING"})
        self.assertEqual(result["deployment"], "NO_GO")

    def test_replacement_manifest_and_stale_retention_pin_rejected(self):
        with self.assertRaisesRegex(VerificationError, "MANIFEST_PIN_MISMATCH"):
            self.evaluate("12" * 32)
        self.trust["retention_head"] = self.package["report"]["references"]["initial_retention"]
        with self.assertRaisesRegex(VerificationError, "TRUST_HEAD_STALE"):
            self.evaluate()

    def test_duplicates_and_false_independence_claims_rejected(self):
        self.manifest["hosts"]["archive"] = self.manifest["hosts"]["source"]
        with self.assertRaises(VerificationError):
            self.evaluate()
        self.manifest["classification"] = "VERIFIED_CROSS_HOST"
        with self.assertRaisesRegex(VerificationError, "MANIFEST_INVALID"):
            self.evaluate()

    def test_financial_mismatch_missing_probe_and_conflicting_signoff_rejected(self):
        before = self.manifest["financial"]["before"]
        self.manifest["financial"]["after"] = "ab" * 32
        with self.assertRaisesRegex(VerificationError, "FINANCIAL_BYTES_CHANGED"):
            self.evaluate()
        self.manifest["financial"]["after"] = before
        self.manifest["probes"].pop(PROBES[0])
        with self.assertRaises(VerificationError):
            self.evaluate()
        with self.assertRaisesRegex(VerificationError, "SIGNOFF_CONFLICT"):
            self.evaluate(head="13" * 32)

    def test_cli_round_trip_and_traversal_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, value in (("report", self.package), ("trust", self.trust),
                                ("observations", self.observations)):
                (root / name).write_bytes(canonical(value))
            common = ["--report", str(root / "report"), "--trust", str(root / "trust"), "--signoff-head", ZERO]
            cli = [sys.executable, "-m", "tests.run_independent_recovery"]
            subprocess.run(cli + ["build-manifest", *common, "--observations", str(root / "observations"),
                                   "--output", str(root / "manifest")], check=True, capture_output=True)
            args = ["--manifest-sha256", sha(self.manifest), "--trust-sha256", sha(self.trust)]
            result = subprocess.run(cli + ["review-manifest", *common, *args,
                                          "--manifest", str(root / "manifest")], check=True, capture_output=True)
            self.assertIn(b'"stage_b": "NOT_VERIFIED"', result.stdout)
            result = subprocess.run(cli + ["review-manifest", *common, *args,
                                          "--manifest", str(root / ".." / "manifest")], capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"UNSAFE_PATH", result.stdout)
