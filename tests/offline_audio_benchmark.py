"""Validate a private offline corpus and benchmark text without mounting any app routes."""

import argparse
import hashlib
import io
import json
import re
import struct
import sys
import wave
from pathlib import Path

from app.conversation.transaction_drafts import draft
from app.conversation.transcription import (
    LANGUAGES, MAX_AUDIO_BYTES, MAX_AUDIO_MS, MockTranscriber, TranscriptionRequest,
    TranscriptionStatus, normalize_transcript,
)
from tests.run_transcription_evaluation import AMOUNTS, NOT_MEASURED, edit_count


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
CASE_FIELDS = {
    "id", "language", "reference", "file", "format", "sha256", "duration_ms", "source",
    "provenance", "license_or_consent", "approval", "scope", "retention", "split",
    "acoustic", "expected", "customers",
}
EXPECTED_FIELDS = {"kind", *AMOUNTS, "customer_name", "customer_id", "ready", "conflicting_payment"}
MAX_CASES = 200
MAX_MANIFEST_BYTES = 512 * 1024
MAX_KOBO = 9_000_000_000_000_000
AUDIO_METRICS = ("wer", "cer", "model_latency_ms", "throughput_audio_seconds_per_second")
FINANCIAL_METRICS = (
    "transaction_type", "exact_amount", "customer_name", "customer_resolution",
    "ambiguous_rejection", "false_confirmable",
)


class BenchmarkError(ValueError):
    """An error code safe to emit without file paths or audio content."""


def require(condition, code):
    if not condition:
        raise BenchmarkError(code)


def identifier(value):
    return type(value) is str and ID.fullmatch(value) is not None


def sample_text(value):
    try:
        return normalize_transcript(value)
    except ValueError:
        raise BenchmarkError("INVALID_MANIFEST_TEXT") from None


def unique_fields(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "DUPLICATE_MANIFEST_FIELD")
    return data


def read_manifest(path, *, expected_sha256=None):
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    require(len(raw) <= MAX_MANIFEST_BYTES, "MANIFEST_TOO_LARGE")
    if expected_sha256 is not None:
        require(hashlib.sha256(raw).hexdigest() == expected_sha256, "MANIFEST_HASH_MISMATCH")
    try:
        document = json.loads(raw, object_pairs_hook=unique_fields)
    except BenchmarkError:
        raise
    except (ValueError, RecursionError):
        raise BenchmarkError("INVALID_MANIFEST_JSON") from None
    require(type(document) is dict and set(document) == {"version", "cases"}
            and type(document["version"]) is int and document["version"] == 1
            and type(document["cases"]) is list and len(document["cases"]) <= MAX_CASES, "INVALID_MANIFEST")
    seen = set()
    for case in document["cases"]:
        require(type(case) is dict and set(case) == CASE_FIELDS and identifier(case["id"]), "INVALID_CASE")
        require(case["id"] not in seen, "DUPLICATE_CASE")
        seen.add(case["id"])
        validate_case(case)
    return document["cases"]


def validate_case(case):
    require(case["format"] == "audio/wav", "UNSUPPORTED_FORMAT")
    require(type(case["language"]) is str and case["language"] in LANGUAGES, "UNSUPPORTED_LANGUAGE")
    name = case["file"]
    require(type(name) is str and name.endswith(".wav") and identifier(name[:-4]), "UNSAFE_AUDIO_PATH")
    require(type(case["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", case["sha256"]), "INVALID_DIGEST")
    require(type(case["duration_ms"]) is int and 0 < case["duration_ms"] <= MAX_AUDIO_MS, "DURATION_LIMIT")
    require(case["source"] in ("synthetic", "licensed") and case["scope"] == "offline-benchmark"
            and case["retention"] in ("ephemeral", "approved-local")
            and all(identifier(case[key]) for key in ("provenance", "license_or_consent", "approval")),
            "INVALID_PROVENANCE")
    require(identifier(case["split"]) and identifier(case["acoustic"]), "INVALID_CATEGORY")
    sample_text(case["reference"])
    expected = case["expected"]
    require(type(expected) is dict and set(expected) == EXPECTED_FIELDS
            and expected["kind"] in ("sale", "repayment", "expense", None)
            and type(expected["ready"]) is bool and type(expected["conflicting_payment"]) is bool
            and (expected["kind"] is not None or not expected["ready"]),
            "INVALID_EXPECTED_MEANING")
    for key in AMOUNTS:
        amount = expected[key]
        require(amount is None or (type(amount) is int and (0 if key == "paid_kobo" else 1) <= amount <= MAX_KOBO),
                "INVALID_EXPECTED_AMOUNT")
    total, paid, amount = (expected[key] for key in AMOUNTS)
    kind = expected["kind"]
    require((kind == "sale" or total is paid is None) and (kind in ("repayment", "expense") or amount is None)
            and (paid is None or (total is not None and paid <= total)), "INVALID_EXPECTED_AMOUNT")
    require(not expected["conflicting_payment"] or (kind in ("sale", None) and paid is None and not expected["ready"]),
            "INVALID_EXPECTED_MEANING")
    require(not expected["ready"] or (kind == "sale" and paid is not None) or (kind == "repayment" and amount is not None),
            "INVALID_EXPECTED_MEANING")
    customers = case["customers"]
    require(type(customers) is dict and len(customers) <= 50 and all(identifier(key) for key in customers),
            "INVALID_DIRECTORY")
    for customer in customers.values():
        sample_text(customer)
        require(len(customer) <= 150, "INVALID_DIRECTORY")
    customer_id = expected["customer_id"]
    customer_name = expected["customer_name"]
    require(kind in ("sale", "repayment") or customer_id is customer_name is None, "INVALID_EXPECTED_CUSTOMER")
    if customer_name is not None:
        sample_text(customer_name)
        require(len(customer_name) <= 150, "INVALID_EXPECTED_CUSTOMER")
    if customer_id is not None:
        require(identifier(customer_id) and customer_name is not None and customer_id in customers
                and customers[customer_id].casefold() == customer_name.casefold(), "INVALID_EXPECTED_CUSTOMER")
    require(not expected["ready"] or customer_id is not None, "INVALID_EXPECTED_CUSTOMER")


def read_audio(root, case):
    path = root / case["file"]
    require(not path.is_symlink() and not path.is_junction(), "UNSAFE_AUDIO_PATH")
    require(path.is_file(), "AUDIO_MISSING")
    with path.open("rb") as stream:
        audio = stream.read(MAX_AUDIO_BYTES + 1)
    require(len(audio) <= MAX_AUDIO_BYTES, "AUDIO_TOO_LARGE")
    require(hashlib.sha256(audio).hexdigest() == case["sha256"], "AUDIO_HASH_MISMATCH")
    # Restrict the lab format to canonical mono PCM WAV without metadata or ancillary chunks.
    require(len(audio) >= 44, "MALFORMED_WAV")
    riff, size, wav, fmt, fmt_size, encoding, channels, rate, byte_rate, align, bits, data, data_size = (
        struct.unpack_from("<4sI4s4sIHHIIHH4sI", audio)
    )
    require((riff, wav, fmt, data) == (b"RIFF", b"WAVE", b"fmt ", b"data")
            and fmt_size == 16 and size == len(audio) - 8 and data_size == len(audio) - 44
            and 0 < data_size and data_size % 2 == 0, "MALFORMED_WAV")
    require((encoding, channels, align, bits) == (1, 1, 2, 16)
            and rate in (8000, 16000, 24000, 32000, 44100, 48000) and byte_rate == 2 * rate,
            "UNSUPPORTED_WAV_ENCODING")
    try:
        with wave.open(io.BytesIO(audio), "rb") as decoder:
            frames = decoder.getnframes()
            require(len(decoder.readframes(frames)) == frames * 2, "MALFORMED_WAV")
            duration = (frames * 1000 + rate - 1) // rate
    except (wave.Error, EOFError):
        raise BenchmarkError("MALFORMED_WAV") from None
    require(0 < duration <= MAX_AUDIO_MS, "DURATION_LIMIT")
    require(duration == case["duration_ms"], "DURATION_MISMATCH")
    return TranscriptionRequest(audio, case["format"], duration, case["language"])


def financial_case(case, text):
    expected = case["expected"]
    directory = case["customers"]
    actual = draft(text, lambda name: [key for key, value in directory.items()
                                       if value.casefold() == name.casefold()])
    ready = actual["status"] == "ready_for_review"
    expected_amounts = {key: expected[key] for key in AMOUNTS}
    actual_amounts = {key: actual.get(key) for key in AMOUNTS}
    wanted_name = expected["customer_name"]
    received_name = actual.get("customer_name")
    name_ok = (wanted_name or "").casefold() == (received_name or "").casefold()
    checks = [
        ("WRONG_TRANSACTION_TYPE", expected["kind"], actual.get("kind"), expected["kind"] == actual.get("kind")),
        ("WRONG_AMOUNT", expected_amounts, actual_amounts, expected_amounts == actual_amounts),
        ("WRONG_CUSTOMER_NAME", wanted_name, received_name, name_ok),
        ("WRONG_CUSTOMER_RESOLUTION", expected["customer_id"], actual.get("customer_id"),
         expected["customer_id"] == actual.get("customer_id")),
    ]
    risks = []
    for label, wanted, received, matches in checks:
        if not matches:
            severity = "REVIEW" if label == "WRONG_CUSTOMER_NAME" else "CRITICAL"
            risks.append({"risk": label, "severity": severity, "expected": wanted, "observed": received})
    if expected["conflicting_payment"] and actual.get("paid_kobo") is not None:
        risks.append({"risk": "CONFLICTING_PAYMENT_RESOLVED", "severity": "CRITICAL",
                      "expected": None, "observed": actual["paid_kobo"]})
    false_ready = ready and (not expected["ready"] or bool(risks))
    if false_ready:
        risks.append({"risk": "FALSE_CONFIRMABLE_DRAFT", "severity": "CRITICAL",
                      "expected": False, "observed": True})
    metrics = dict(zip(FINANCIAL_METRICS, (
        checks[0][3],
        checks[1][3] if expected["kind"] else None,
        name_ok if expected["kind"] in ("sale", "repayment") else None,
        checks[3][3] if expected["kind"] in ("sale", "repayment") else None,
        not ready if not expected["ready"] else None,
        false_ready,
    ), strict=True))
    return metrics, risks


def rate(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else NOT_MEASURED}


def aggregate(results):
    financial = {}
    for metric in FINANCIAL_METRICS:
        values = [case["financial"][metric] for case in results
                  if case["financial"] is not None and case["financial"][metric] is not None]
        financial[metric] = rate(sum(values), len(values))
    measured = [case["audio_accuracy"] for case in results if case["audio_accuracy"] is not None]
    audio = {metric: rate(sum(row[metric][0] for row in measured), sum(row[metric][1] for row in measured))
             for metric in AUDIO_METRICS}
    audio["decoded_duration_ms"] = rate(sum(case["duration_ms"] for case in results), len(results))
    return {"cases": len(results), "financial": financial, "audio": audio}


def score(case, result, elapsed_ns):
    checks, risks, audio = None, [], None
    if result is not None and result.status == TranscriptionStatus.OK:
        transcript = sample_text(result.text)
        checks, risks = financial_case(case, transcript)
        if not result.simulated:
            require(type(elapsed_ns) is int and elapsed_ns > 0, "INVALID_MODEL_LATENCY")
            reference = sample_text(case["reference"]).casefold()
            hypothesis = transcript.casefold()
            audio = {
                "wer": (edit_count(reference.split(), hypothesis.split()), len(reference.split())),
                "cer": (edit_count(reference, hypothesis), len(reference)),
                "model_latency_ms": (elapsed_ns / 1_000_000, 1),
                "throughput_audio_seconds_per_second": (case["duration_ms"] / 1000, elapsed_ns / 1_000_000_000),
            }
    return {
        "id": case["id"], "language": case["language"], "acoustic": case["acoustic"], "split": case["split"],
        "duration_ms": case["duration_ms"], "status": result.status if result else NOT_MEASURED,
        "model": result.model if result else NOT_MEASURED, "financial": checks, "audio_accuracy": audio,
        "findings": risks,
    }


def run(manifest, *, provider="dry-run"):
    require(provider in ("dry-run", "mock"), "PROVIDER_DISABLED")
    cases = read_manifest(manifest)
    results = []
    for case in cases:
        try:
            request = read_audio(manifest.parent, case)
        except BenchmarkError as error:
            raise BenchmarkError(f"{error} ({case['id']})") from None
        # No externally configured adapter, subprocess, network call or model downloads.
        result = MockTranscriber().transcribe(request) if provider == "mock" else None
        results.append(score(case, result, 0))
    groups = {(case["language"], case["acoustic"]) for case in results}
    return {
        "version": 1, "classification": "SIMULATED" if provider == "mock" else "VALIDATION_ONLY",
        "readiness": "INCONCLUSIVE", "summary": aggregate(results),
        "by_language_acoustic": [
            {"language": language, "acoustic": acoustic,
             **aggregate([case for case in results if (case["language"], case["acoustic"]) == (language, acoustic)])}
            for language, acoustic in sorted(groups)
        ],
        "cases": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--provider", default="dry-run", help="dry-run (default) or mock")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    args = parser.parse_args(argv)
    try:
        report = run(args.manifest, provider=args.provider)
    except BenchmarkError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("INPUT_UNAVAILABLE", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"{report['classification']} | {report['readiness']} | {report['summary']['cases']} cases")
        for dimension in ("audio", "financial"):
            for key, value in report["summary"][dimension].items():
                print(f"{key} {value['value']} ({value['numerator']}/{value['denominator']})")
        for case in report["cases"]:
            for item in case["findings"]:
                print(f"{case['id']} {item['severity']} {item['risk']} expected={item['expected']!r} observed={item['observed']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
