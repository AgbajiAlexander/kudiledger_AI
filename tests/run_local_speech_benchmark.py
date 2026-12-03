"""Explicitly gated local Whisper.cpp experiment. No application imports beyond the draft evaluator."""

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from app.conversation.transcription import TranscriptionRequest, TranscriptionResult, TranscriptionStatus, normalize_transcript
from tests.local_speech_readiness import local_path, verify_weights
from tests.local_speech_worker import LIMITS, RESPONSE_BYTES
from tests.offline_audio_benchmark import BenchmarkError, aggregate, identifier, rate, read_audio, read_manifest, require
from tests.offline_audio_benchmark import score, unique_fields


TOOLS = ("/usr/bin/prlimit", "/usr/bin/bwrap", "/usr/bin/python3")
APPROVAL_FIELDS = {"version", "approval", "model_id", "runtime_id", "python_version",
                   "model_sha256", "binary_sha256", "manifest_sha256"}
MAX_APPROVAL_BYTES = 4096
MAX_BINARY_BYTES = 64 * 1024**2
MAX_CASES = 30
WALL_SECONDS = 45
NETWORK_FAILURES = ("NETWORK_NAMESPACE_NOT_SEPARATE", "NETWORK_UNEXPECTED_INTERFACE")
WORKER_FAILURES = {
    *NETWORK_FAILURES,
    "ARTIFACT_MOUNT_WRITABLE", "ARTIFACT_PIN_MISMATCH", "INVALID_INPUT", "INVALID_MODEL_OUTPUT",
    "MODEL_PROCESS_FAILED", "NETWORK_ISOLATION_FAILED", "RESOURCE_LIMIT_OR_SIGNAL",
    "RESOURCE_LIMIT_UNVERIFIED", "RUNTIME_PIN_MISMATCH", "WORKER_PRIVILEGES_UNSAFE", "WORKER_RESOURCE_ERROR",
}


def sha256(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def read_approval(path, expected):
    require(sha256(expected), "APPROVAL_PIN_REQUIRED")
    with local_path(path).open("rb") as source:
        raw = source.read(MAX_APPROVAL_BYTES + 1)
    require(len(raw) <= MAX_APPROVAL_BYTES and hashlib.sha256(raw).hexdigest() == expected,
            "APPROVAL_PIN_MISMATCH")
    try:
        plan = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise BenchmarkError("INVALID_APPROVAL") from None
    require(type(plan) is dict and set(plan) == APPROVAL_FIELDS
            and type(plan["version"]) is int and plan["version"] == 1
            and all(identifier(plan[key]) for key in ("approval", "model_id", "runtime_id"))
            and all(sha256(plan[key]) for key in ("model_sha256", "binary_sha256", "manifest_sha256"))
            and type(plan["python_version"]) is str and re.fullmatch(r"3\.[0-9]+\.[0-9]+", plan["python_version"]),
            "INVALID_APPROVAL")
    return plan


def sandbox_command(python_version, binary=None, model=None, pins=None, language=None):
    prlimit, bubblewrap, python = TOOLS
    parent_network = os.readlink("/proc/self/ns/net")
    limits = [f"--{name}={value}:{value}" for name, value in LIMITS.items()]
    command = [
        prlimit, *limits, "--", bubblewrap, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
        "--cap-drop", "ALL", "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
        "--proc", "/proc", "--dev", "/dev", "--size", str(8 * 1024**2), "--tmpfs", "/tmp", "--chdir", "/tmp",
        "--ro-bind", "/usr/lib", "/usr/lib", "--ro-bind", python, python,
        "--ro-bind", str(Path(__file__).with_name("local_speech_worker.py")), "/worker.py",
    ]
    for library in ("/lib", "/lib64"):
        if Path(library).exists():
            command.extend(("--ro-bind", library, library))
    if binary is None:
        return [*command, "--", python, "-I", "-S", "-B", "/worker.py", "probe", parent_network, python_version]
    command.extend(("--ro-bind", str(binary), "/recognizer", "--ro-bind", str(model), "/weights.bin"))
    return [*command, "--", python, "-I", "-S", "-B", "/worker.py", "infer", parent_network, python_version,
            *pins, language]


def worker_response(command, audio=b""):
    # Anonymous RAM-backed output, bounded by the worker's kernel file limit.
    with os.fdopen(os.memfd_create("speech-result", os.MFD_CLOEXEC), "w+b") as output:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                              start_new_session=True, env={"PATH": "/usr/bin:/bin"}) as process:
            try:
                process.communicate(audio, timeout=WALL_SECONDS)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
                return {"status": "WORKER_TIMEOUT"}
            if process.returncode:
                limited = {signal.SIGXCPU, signal.SIGXFSZ, signal.SIGKILL}
                status = ("RESOURCE_LIMIT_OR_SIGNAL" if any(process.returncode in (-sig, 128 + sig)
                                                            for sig in limited) else "SANDBOX_WORKER_FAILED")
                return {"status": status}
        output.seek(0)
        raw = output.read(RESPONSE_BYTES + 1)
    if len(raw) > RESPONSE_BYTES:
        return {"status": "INVALID_MODEL_OUTPUT"}
    try:
        result = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return {"status": "INVALID_MODEL_OUTPUT"}
    return result if type(result) is dict else {"status": "INVALID_MODEL_OUTPUT"}


def verify_isolation(python_version):
    result = worker_response(sandbox_command(python_version))
    expected = {"status": "ISOLATED", "network": "PRIVATE_LOOPBACK_ONLY", "limits": LIMITS}
    if result != expected:
        status = result.get("status")
        if status in ("RUNTIME_PIN_MISMATCH", "RESOURCE_LIMIT_UNVERIFIED", "WORKER_PRIVILEGES_UNSAFE",
                      "WORKER_TIMEOUT", "RESOURCE_LIMIT_OR_SIGNAL", *NETWORK_FAILURES):
            raise BenchmarkError(status)
        raise BenchmarkError("NETWORK_ISOLATION_UNVERIFIED")
    return expected


class LocalSpeechAdapter:
    """Opt-in provider contract backed by the verified, per-case Linux sandbox."""

    def __init__(self, plan, binary, model):
        self.plan, self.binary, self.model = plan, binary, model

    def recognize(self, request):
        if (type(request) is not TranscriptionRequest or request.media_type != "audio/wav"
                or request.language not in ("en-NG", "pcm-NG")
                or type(request.audio) is not bytes or not 0 < len(request.audio) <= 512 * 1024
                or type(request.duration_ms) is not int or not 0 < request.duration_ms <= 30000):
            return TranscriptionResult(TranscriptionStatus.INVALID_INPUT, self.plan["model_id"], False), "INVALID_INPUT", None
        # Treat Pidgin as a corpus label, not a claim of native model language support.
        language = "en" if request.language == "en-NG" else "auto"
        command = sandbox_command(self.plan["python_version"], self.binary, self.model,
                                  (self.plan["binary_sha256"], self.plan["model_sha256"]), language)
        result = worker_response(command, request.audio)
        status = result.get("status")
        text, peak = None, None
        if status == "OK":
            try:
                require(set(result) == {"status", "text", "peak_rss_bytes"}
                        and type(result["peak_rss_bytes"]) is int and result["peak_rss_bytes"] > 0,
                        "INVALID_MODEL_OUTPUT")
                # whisper-cli may emit one line per segment. Normalize only those delimiters.
                require(type(result["text"]) is str, "INVALID_MODEL_OUTPUT")
                text = normalize_transcript(" ".join(result["text"].split("\n")))
                peak = result["peak_rss_bytes"]
            except ValueError:
                status = "INVALID_MODEL_OUTPUT"
        elif status not in ("WORKER_TIMEOUT", "SANDBOX_WORKER_FAILED", *WORKER_FAILURES):
            status = "INVALID_MODEL_OUTPUT"
        contract = TranscriptionResult(
            TranscriptionStatus.OK if status == "OK" else TranscriptionStatus.TRANSCRIPTION_FAILED,
            self.plan["model_id"], simulated=False, language=request.language, duration_ms=request.duration_ms,
            audio_bytes=len(request.audio), text=text,
        )
        return contract, status, peak

    def transcribe(self, request):
        return self.recognize(request)[0]


def validate_binary(binary, pin):
    path = local_path(binary)
    require(path.is_file() and os.access(path, os.X_OK), "RECOGNIZER_UNAVAILABLE")
    with path.open("rb") as source:
        raw = source.read(MAX_BINARY_BYTES + 1)
    require(0 < len(raw) <= MAX_BINARY_BYTES and hashlib.sha256(raw).hexdigest() == pin, "RECOGNIZER_PIN_MISMATCH")
    return path


def summarize(rows):
    result = aggregate(rows)
    result["failure_rate"] = rate(sum(row["worker_status"] != "OK" for row in rows), len(rows))
    peaks = [row["peak_rss_bytes"] for row in rows if row["peak_rss_bytes"] is not None]
    result["peak_rss_bytes"] = {"maximum": max(peaks) if peaks else "NOT_MEASURED", "samples": len(peaks)}
    return result


def require_linux():
    require(sys.platform == "linux" and os.geteuid() != 0 and all(os.access(path, os.X_OK) for path in TOOLS),
            "ISOLATED_LINUX_RUNTIME_UNAVAILABLE")


def evaluate_approved(manifest, approval, approval_pin, binary, model):
    require_linux()
    plan = read_approval(approval, approval_pin)
    binary = validate_binary(binary, plan["binary_sha256"])
    model = local_path(model)
    verify_weights(model, plan["model_id"], plan["model_sha256"])

    # Check kernel controls before reading any audio payload.
    isolation = verify_isolation(plan["python_version"])
    manifest = local_path(manifest)
    cases = read_manifest(manifest, expected_sha256=plan["manifest_sha256"])
    require(0 < len(cases) <= MAX_CASES, "INSUFFICIENT_OR_OVERSIZED_CORPUS")
    validated = [(case, read_audio(manifest.parent, case)) for case in cases]
    adapter = LocalSpeechAdapter(plan, binary, model)
    rows = []
    for case, request in validated:
        started = time.perf_counter_ns()
        result, status, peak = adapter.recognize(request)
        row = score(case, result, time.perf_counter_ns() - started)
        rows.append({**row, "worker_status": status, "peak_rss_bytes": peak})
    groups = sorted({(row["language"], row["acoustic"]) for row in rows})
    return {
        "version": 1, "classification": "GENUINE_OFFLINE_ATTEMPT", "readiness": "INCONCLUSIVE",
        "approval": plan["approval"], "runtime_id": plan["runtime_id"], "model": plan["model_id"],
        "isolation": isolation, "summary": summarize(rows), "cases": rows,
        "by_language_acoustic": [
            {"language": lang, "acoustic": acoustic,
             **summarize([row for row in rows if (row["language"], row["acoustic"]) == (lang, acoustic)])}
            for lang, acoustic in groups
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, nargs="?")
    parser.add_argument("--probe-python", metavar="VERSION", help="Check the Linux sandbox without assets")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--approval-sha256")
    parser.add_argument("--recognizer", type=Path)
    parser.add_argument("--weights", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.probe_python is not None:
            require(not any((args.manifest, args.execute, args.approval, args.approval_sha256, args.recognizer,
                             args.weights)), "PROBE_ACCEPTS_NO_ASSETS")
            require(re.fullmatch(r"3\.[0-9]+\.[0-9]+", args.probe_python), "INVALID_RUNTIME_VERSION")
            require_linux()
            report = verify_isolation(args.probe_python)
        elif args.execute:
            require(all((args.manifest, args.approval, args.approval_sha256, args.recognizer, args.weights)), "APPROVED_RESOURCES_REQUIRED")
            report = evaluate_approved(args.manifest, args.approval, args.approval_sha256, args.recognizer, args.weights)
        else:
            require(not any((args.approval, args.approval_sha256, args.recognizer, args.weights)), "ADAPTER_DISABLED")
            require(args.manifest is not None, "MANIFEST_REQUIRED")
            cases = read_manifest(local_path(args.manifest))
            report = {"classification": "VALIDATION_ONLY", "manifest_cases": len(cases),
                      "readiness": "INCONCLUSIVE", "summary": summarize([])}
            report["adapter"] = "DISABLED"
    except BenchmarkError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("LOCAL_INPUT_OR_RUNTIME_UNAVAILABLE", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
