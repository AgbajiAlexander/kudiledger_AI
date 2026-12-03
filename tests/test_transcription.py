"""Contract and text evaluation tests with no audio input from a device."""

import csv
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from app.conversation.transcription import (
    MAX_AUDIO_BYTES, MockTranscriber, TranscriptionRequest, TranscriptionStatus, transcribe,
)
from tests.run_transcription_evaluation import NOT_MEASURED, error_rate, evaluate


class TestTranscription(unittest.TestCase):
    request = TranscriptionRequest(b"synthetic-placeholder", "audio/webm", 1000, "en-NG")

    def test_mock_is_offline_and_metadata_is_safe(self):
        with patch("socket.socket", side_effect=AssertionError("network")),                 patch("builtins.open", side_effect=AssertionError("file")),                 patch("sqlite3.connect", side_effect=AssertionError("database")):
            result = transcribe(self.request)
        self.assertEqual(result.status, TranscriptionStatus.OK)
        self.assertTrue(result.simulated)
        self.assertEqual((result.model, result.language, result.duration_ms, result.audio_bytes),
                         ("offline-mock-v1", "en-NG", 1000, len(self.request.audio)))
        self.assertEqual(result.text, "I spent two hundred naira on transport")
        self.assertNotIn(result.text, repr(result))
        self.assertNotIn("synthetic-placeholder", repr(self.request))
        self.assertEqual(MockTranscriber("  Musa   paid back 5 ").transcribe(self.request).text,
                         "Musa paid back 5")

    def test_limits_media_language_and_disabled_provider(self):
        for fields, status in (
            ({"audio": b""}, "INVALID_INPUT"),
            ({"audio": b"x" * (MAX_AUDIO_BYTES + 1)}, "INVALID_INPUT"),
            ({"audio": "not bytes"}, "INVALID_INPUT"),
            ({"duration_ms": True}, "INVALID_INPUT"),
            ({"duration_ms": 0}, "INVALID_INPUT"),
            ({"duration_ms": 30001}, "INVALID_INPUT"),
            ({"media_type": []}, "UNSUPPORTED_FORMAT"),
            ({"media_type": "video/webm"}, "UNSUPPORTED_FORMAT"),
            ({"language": "en-US"}, "UNSUPPORTED_LANGUAGE"),
        ):
            with self.subTest(fields=tuple(fields), status=status):
                result = transcribe(replace(self.request, **fields))
                self.assertEqual(result.status, status)
                self.assertIsNone(result.text)
        with patch.object(MockTranscriber, "transcribe", side_effect=AssertionError("unexpected adapter call")):
            self.assertEqual(transcribe(self.request, provider="hosted").status, "PROVIDER_DISABLED")
            self.assertEqual(transcribe(self.request, provider="local").status, "PROVIDER_DISABLED")

    def test_simulated_failure_has_no_transcript(self):
        for fixture in (None, " ", "bad\ntranscript", "x" * 501):
            with self.subTest(fixture=type(fixture)):
                result = MockTranscriber(fixture).transcribe(self.request)
                self.assertEqual(result.status, "TRANSCRIPTION_FAILED")
                self.assertTrue(result.simulated)
                self.assertIsNone(result.text)

    def test_error_rate_calculates_word_and_character_edits(self):
        self.assertEqual(error_rate("musa paid back".split(), "moosa paid".split()), 2 / 3)
        self.assertEqual(error_rate("500.01", "500.10"), 2 / 6)
        self.assertEqual(error_rate("ab", "axb"), 1 / 2)
        self.assertEqual(error_rate("", ""), NOT_MEASURED)

    def test_synthetic_report_flags_financial_corruption(self):
        with Path(__file__).with_name("transcription_evaluation.tsv").open(encoding="ascii", newline="") as source:
            cases = list(csv.DictReader(source, delimiter="|"))
        directory = {"musa": ["musa"], "moosa": ["moosa"], "joy": ["joy-a", "joy-b"]}
        result = evaluate(cases, lambda name: directory.get(name.casefold(), []))
        self.assertEqual(result["classification"], "SIMULATED_TEXT_ONLY")
        self.assertEqual(result["high_severity_case_rows"], [10, 11, 12])
        self.assertEqual(set(result["audio_metrics"].values()), {NOT_MEASURED})
        self.assertEqual(result["text_metrics"]["false_confirmable"]["numerator"], 3)
        self.assertEqual(result["text_metrics"]["ambiguous_rejection"]["numerator"], 6)
        # A separate directory cannot resolve a customer from the first synthetic tenant.
        isolated = evaluate(cases[:1], lambda _: [])
        self.assertEqual(isolated["text_metrics"]["customer_resolution"]["numerator"], 0)
        self.assertEqual(isolated["text_metrics"]["false_confirmable"]["numerator"], 0)
        self.assertEqual(evaluate([], lambda _: [])["text_metrics"]["amount"]["rate"], NOT_MEASURED)
