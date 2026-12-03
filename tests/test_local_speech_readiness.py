"""Readiness checks use only disposable synthetic metadata and weights placeholders."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.local_speech_readiness import assess, main, verify_weights
from tests.offline_audio_benchmark import BenchmarkError
from tests.run_transcription_evaluation import NOT_MEASURED


class TestLocalSpeechReadiness(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.corpus = self.root / "manifest.json"
        self.corpus.write_text('{"version":1,"cases":[]}', encoding="utf-8")
        self.model = self.root / "fixture.bin"
        self.data = b"placeholder, not executable weights"
        self.model.write_bytes(self.data)
        self.pin = hashlib.sha256(self.data).hexdigest()

    def test_empty_inventory_stays_inconclusive_and_uses_no_egress_or_ledger(self):
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        with patch("socket.socket", side_effect=AssertionError("network")), \
                patch("subprocess.Popen", side_effect=AssertionError("process")), \
                patch("sqlite3.connect", side_effect=AssertionError("ledger")):
            report = assess(self.corpus)
        self.assertEqual(report["adapter"], "DISABLED")
        self.assertEqual(report["readiness"], "INCONCLUSIVE")
        self.assertIn("NO_VALIDATED_CORPUS_CASES", report["blockers"])
        self.assertIn("PINNED_WEIGHTS_NOT_SUPPLIED", report["blockers"])
        self.assertEqual(set(report["recognition"].values()), {NOT_MEASURED})
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.root.iterdir()})

    def test_matching_weight_pin_does_not_authorize_execution(self):
        report = assess(self.corpus, self.model, "fixture", self.pin)
        self.assertEqual(report["model"]["status"], "HASH_VERIFIED")
        self.assertEqual(report["model"]["sha256"], self.pin)
        self.assertEqual(report["corpus"]["approval"], "NOT_VERIFIED")
        self.assertEqual(report["adapter"], "DISABLED")
        self.assertIn("APPROVAL_NOT_VERIFIED", report["blockers"])
        self.assertNotIn(str(self.root), json.dumps(report))

    def test_invalid_weight_inputs_are_rejected(self):
        for path, name, pin, code in (
            (self.model, None, self.pin, "INVALID_MODEL_PIN"),
            (self.model, "fixture", "bad", "INVALID_MODEL_PIN"),
            (self.model, "fixture", "ab" * 32, "MODEL_HASH_MISMATCH"),
            (self.root / "missing.bin", "fixture", self.pin, "MODEL_UNAVAILABLE"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(BenchmarkError, code):
                verify_weights(path, name, pin)
        with patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaisesRegex(BenchmarkError, "LOCAL_PATH_REQUIRED"):
                verify_weights(self.model, "fixture", self.pin)
        with patch("tests.local_speech_readiness.MAX_WEIGHT_BYTES", 4):
            with self.assertRaisesRegex(BenchmarkError, "MODEL_SIZE_LIMIT"):
                verify_weights(self.model, "fixture", self.pin)

    def test_cli_has_controlled_failure_and_redacted_output(self):
        self.corpus.write_text("malformed", encoding="utf-8")
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            self.assertEqual(main(["--manifest", str(self.corpus)]), 1)
        self.assertEqual(err.getvalue().strip(), "INVALID_MANIFEST_JSON")
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(str(self.root), err.getvalue())
