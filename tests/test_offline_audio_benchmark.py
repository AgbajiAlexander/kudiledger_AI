"""Synthetic WAV and metadata tests. The generated silence is not a speech corpus."""

import copy
import hashlib
import io
import json
import tempfile
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app.conversation.transcription import MAX_AUDIO_BYTES, TranscriptionResult, TranscriptionStatus
from tests.offline_audio_benchmark import BenchmarkError, aggregate, financial_case, main, run, score
from tests.run_transcription_evaluation import NOT_MEASURED


def pcm(frames=160):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\0" * (frames * 2))
    return buffer.getvalue()


class TestOfflineAudioBenchmark(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root / "manifest.json"
        self.wav = self.root / "sample.wav"
        self.audio = pcm()
        self.case = {
            "id": "case-1", "language": "en-NG", "reference": "Musa paid back 5.01", "file": "sample.wav",
            "format": "audio/wav", "sha256": hashlib.sha256(self.audio).hexdigest(), "duration_ms": 10,
            "source": "synthetic", "provenance": "test-silence", "license_or_consent": "CC0-1-0",
            "approval": "unit-test", "scope": "offline-benchmark", "retention": "ephemeral",
            "split": "test", "acoustic": "silence",
            "expected": {"kind": "repayment", "total_kobo": None, "paid_kobo": None, "amount_kobo": 501,
                         "customer_name": "Musa", "customer_id": "musa", "ready": True,
                         "conflicting_payment": False},
            "customers": {"musa": "Musa", "moosa": "Moosa"},
        }
        self.wav.write_bytes(self.audio)
        self.write_manifest()

    def write_manifest(self):
        self.manifest.write_text(json.dumps({"version": 1, "cases": [self.case]}), encoding="utf-8")

    def rejected(self, code):
        self.write_manifest()
        with self.assertRaisesRegex(BenchmarkError, code):
            run(self.manifest)

    def replace_audio(self, data):
        self.wav.write_bytes(data)
        self.case["sha256"] = hashlib.sha256(data).hexdigest()

    def test_default_and_mock_are_offline_read_only(self):
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        with patch("socket.socket", side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")), \
                patch("subprocess.Popen", side_effect=AssertionError("process")):
            result = run(self.manifest)
            simulated = run(self.manifest, provider="mock")
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
        self.assertEqual(result["classification"], "VALIDATION_ONLY")
        self.assertEqual(simulated["classification"], "SIMULATED")
        for report in (result, simulated):
            self.assertEqual(report["readiness"], "INCONCLUSIVE")
            self.assertEqual(report["summary"]["audio"]["decoded_duration_ms"]["value"], 10)
            self.assertEqual(report["summary"]["audio"]["wer"]["value"], NOT_MEASURED)
            self.assertEqual(report["summary"]["audio"]["model_latency_ms"]["value"], NOT_MEASURED)

    def test_empty_manifest_has_no_audio_measurements(self):
        self.manifest.write_text('{"version":1,"cases":[]}', encoding="utf-8")
        report = run(self.manifest)
        self.assertEqual(report["readiness"], "INCONCLUSIVE")
        self.assertTrue(all(item["value"] == NOT_MEASURED for item in report["summary"]["audio"].values()))

    def test_invalid_schema_and_provenance(self):
        for field, value, code in (
            ("approval", "", "INVALID_PROVENANCE"), ("license_or_consent", None, "INVALID_PROVENANCE"),
            ("source", "merchant", "INVALID_PROVENANCE"), ("scope", "hosted", "INVALID_PROVENANCE"),
            ("format", "audio/ogg", "UNSUPPORTED_FORMAT"), ("duration_ms", 30001, "DURATION_LIMIT"),
            ("duration_ms", True, "DURATION_LIMIT"), ("duration_ms", 11, "DURATION_MISMATCH"),
            ("file", "../sample.wav", "UNSAFE_AUDIO_PATH"), ("file", "absent.wav", "AUDIO_MISSING"),
        ):
            with self.subTest(field=field, value=value):
                old = self.case[field]
                self.case[field] = value
                self.rejected(code)
                self.case[field] = old
        self.manifest.write_text('{"version":1,"version":1,"cases":[]}', encoding="utf-8")
        with self.assertRaisesRegex(BenchmarkError, "DUPLICATE_MANIFEST_FIELD"):
            run(self.manifest)
        self.case.pop("expected")
        self.rejected("INVALID_CASE")

    def test_audio_integrity_size_duration_and_format(self):
        self.wav.write_bytes(b"corrupted")
        self.rejected("AUDIO_HASH_MISMATCH")
        self.replace_audio(b"x" * (MAX_AUDIO_BYTES + 1))
        self.rejected("AUDIO_TOO_LARGE")
        self.replace_audio(self.audio[:-1])
        self.rejected("MALFORMED_WAV")
        sample = bytearray(self.audio)
        sample[34:36] = b"\x08\x00"
        self.replace_audio(bytes(sample))
        self.rejected("UNSUPPORTED_WAV_ENCODING")
        # An 8 kHz file can exceed 30 seconds while remaining below 512 KiB only
        # for this restricted PCM layout, so check the actual decoded frame count.
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            writer.writeframes(b"\0" * (240001 * 2))
        self.replace_audio(buffer.getvalue())
        self.case["duration_ms"] = 30000
        self.rejected("DURATION_LIMIT")

    def test_cli_rejects_disabled_provider_and_integrity_failure(self):
        for provider, expected in (("hosted", "PROVIDER_DISABLED"), ("dry-run", "AUDIO_HASH_MISMATCH")):
            self.wav.write_bytes(b"changed")
            stderr = io.StringIO()
            with redirect_stderr(stderr), redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(self.manifest), "--provider", provider]), 1)
            self.assertIn(expected, stderr.getvalue())
            self.assertNotIn(str(self.root), stderr.getvalue())

    def test_financial_risks_include_values_and_case_identity(self):
        model = TranscriptionResult(TranscriptionStatus.OK, "test-fixture", True, text="Moosa paid back 5.10")
        scored = score(self.case, model, 0)
        self.assertEqual(scored["id"], "case-1")
        findings = {item["risk"]: item for item in scored["findings"]}
        self.assertEqual(findings["WRONG_CUSTOMER_RESOLUTION"]["observed"], "moosa")
        self.assertEqual(findings["WRONG_AMOUNT"]["expected"]["amount_kobo"], 501)
        self.assertEqual(findings["WRONG_AMOUNT"]["observed"]["amount_kobo"], 510)
        self.assertIn("FALSE_CONFIRMABLE_DRAFT", findings)
        conflict = copy.deepcopy(self.case)
        conflict["expected"].update(kind=None, ready=False, conflicting_payment=True, amount_kobo=None,
                                    customer_name=None, customer_id=None)
        _, findings = financial_case(conflict, "Musa bought goods for 50 and paid 20")
        self.assertIn("CONFLICTING_PAYMENT_RESOLVED", {item["risk"] for item in findings})
        self.assertIn("WRONG_TRANSACTION_TYPE", {item["risk"] for item in findings})

    def test_metric_calculations_use_exact_edit_counts(self):
        # This exercises the arithmetic only. The CLI cannot run a real model.
        model = TranscriptionResult(TranscriptionStatus.OK, "test-fixture", False, text="Musa paid back 5.10")
        metrics = aggregate([score(self.case, model, 5_000_000)])["audio"]
        self.assertEqual(metrics["wer"], {"numerator": 1, "denominator": 4, "value": 0.25})
        self.assertEqual(metrics["cer"]["numerator"], 2)
        self.assertEqual(metrics["cer"]["denominator"], len(self.case["reference"]))
        self.assertEqual(metrics["model_latency_ms"]["value"], 5)
        self.assertEqual(metrics["throughput_audio_seconds_per_second"]["value"], 2)
