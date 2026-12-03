"""Inventory a local speech-evaluation environment without loading or running a model."""

import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path

from tests.offline_audio_benchmark import BenchmarkError, identifier, require, run
from tests.run_transcription_evaluation import NOT_MEASURED


DEFAULT_MANIFEST = Path(__file__).with_name("offline_audio_manifest.json")
MAX_WEIGHT_BYTES = 4 * 1024**3
CHUNK_BYTES = 1024**2


def installed_memory():
    if sys.platform == "win32":
        # The Windows call returns installed physical memory in KiB.
        kib = ctypes.c_ulonglong()
        return kib.value * 1024 if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(
            ctypes.byref(kib)
        ) else NOT_MEASURED
    try:
        values = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return NOT_MEASURED
    return values[0] * values[1] if min(values) > 0 else NOT_MEASURED


def processor_label():
    if sys.platform == "win32":
        return os.environ.get("PROCESSOR_IDENTIFIER") or NOT_MEASURED
    if sys.platform.startswith("linux"):
        try:
            with Path("/proc/cpuinfo").open(encoding="utf-8", errors="replace") as stream:
                for line in stream.read(16 * 1024).splitlines():
                    key, separator, value = line.partition(":")
                    if separator and key.strip() == "model name" and value.strip():
                        return value.strip()
        except OSError:
            return NOT_MEASURED
    return NOT_MEASURED


def inventory(directory):
    return {
        "scope": "CURRENT_EXECUTION_HOST",
        "python": platform.python_version(),
        "os": platform.system(),
        "os_release": platform.release(),
        "architecture": platform.machine(),
        "processor": processor_label(),
        "logical_processors": os.cpu_count() or NOT_MEASURED,
        "installed_ram_bytes": installed_memory(),
        "disk_free_bytes": shutil.disk_usage(directory).free,
        "executables_on_path": {tool: shutil.which(tool) is not None
                                for tool in ("ffmpeg", "ffprobe", "nvidia-smi")},
        "discoverable_modules": {name: importlib.util.find_spec(name) is not None
                                 for name in ("whisper", "faster_whisper", "torch")},
        "gpu_and_memory": NOT_MEASURED,
    }


def local_path(path):
    path = path.absolute()
    if sys.platform == "win32":
        # Reject UNC/device paths and mapped network drives before opening input.
        require(re.fullmatch(r"[A-Za-z]:\\", path.anchor) is not None, "LOCAL_PATH_REQUIRED")
        require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3), "LOCAL_PATH_REQUIRED")
    for item in (*reversed(path.parents), path):
        require(not item.is_symlink() and not item.is_junction(), "LOCAL_PATH_REQUIRED")
    return path


def verify_weights(path, model_id, expected_sha):
    """Hash an explicitly provided local file. A matching hash does not establish approval."""
    if path is model_id is expected_sha is None:
        return {"status": "NOT_SUPPLIED"}
    require(path is not None and identifier(model_id) and type(expected_sha) is str
            and re.fullmatch(r"[0-9a-f]{64}", expected_sha), "INVALID_MODEL_PIN")
    path = local_path(path)
    require(path.is_file(), "MODEL_UNAVAILABLE")
    require(0 < path.stat().st_size <= MAX_WEIGHT_BYTES, "MODEL_SIZE_LIMIT")
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK_BYTES), b""):
            length += len(block)
            require(length <= MAX_WEIGHT_BYTES, "MODEL_SIZE_LIMIT")
            digest.update(block)
    require(length > 0 and digest.hexdigest() == expected_sha, "MODEL_HASH_MISMATCH")
    return {"status": "HASH_VERIFIED", "id": model_id, "sha256": expected_sha, "bytes": length}


def assess(manifest, model_file=None, model_id=None, model_sha256=None):
    """Readiness evidence only. No adapter activation path exists in this command."""
    model = verify_weights(model_file, model_id, model_sha256)
    manifest = local_path(manifest)
    corpus = run(manifest)["summary"]
    host = inventory(manifest.parent)
    blockers = ["APPROVAL_NOT_VERIFIED", "OFFLINE_EXECUTION_DISABLED"]
    if not corpus["cases"]:
        blockers.append("NO_VALIDATED_CORPUS_CASES")
    if model["status"] != "HASH_VERIFIED":
        blockers.append("PINNED_WEIGHTS_NOT_SUPPLIED")
    if not any(host["discoverable_modules"][name] for name in ("whisper", "faster_whisper")):
        blockers.append("WHISPER_RUNTIME_NOT_DISCOVERED")
    return {
        "version": 1,
        "readiness": "INCONCLUSIVE",
        "host": host,
        "corpus": {"validated_cases": corpus["cases"], "approval": "NOT_VERIFIED",
                   "decoded_duration_ms": corpus["audio"]["decoded_duration_ms"]},
        "model": model,
        "adapter": "DISABLED",
        "blockers": blockers,
        "recognition": dict.fromkeys(("wer", "cer", "exact_amount", "transaction_type", "customer_name",
                                      "customer_resolution", "ambiguity_rejection", "false_confirmable",
                                      "latency_ms", "throughput", "memory_bytes", "failure_rate"), NOT_MEASURED),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--model-file", type=Path)
    parser.add_argument("--model-id")
    parser.add_argument("--model-sha256")
    args = parser.parse_args(argv)
    try:
        report = assess(args.manifest, args.model_file, args.model_id, args.model_sha256)
    except BenchmarkError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("LOCAL_INPUT_UNAVAILABLE", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
