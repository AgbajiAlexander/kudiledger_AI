"""Standalone Linux sandbox worker. It never imports the application."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ADDRESS_SPACE = 4 * 1024**3
CPU_SECONDS = 30
FILE_BYTES = 1024**2
AUDIO_BYTES = 512 * 1024
RESPONSE_BYTES = 4096
LIMITS = {"as": ADDRESS_SPACE, "cpu": CPU_SECONDS, "fsize": FILE_BYTES, "core": 0}


class WorkerError(ValueError):
    pass


def isolation(parent_network, python_version):
    import resource

    if sys.version.split()[0] != python_version:
        raise WorkerError("RUNTIME_PIN_MISMATCH")
    if os.readlink("/proc/self/ns/net") == parent_network:
        raise WorkerError("NETWORK_NAMESPACE_NOT_SEPARATE")
    lines = Path("/proc/net/dev").read_text(encoding="ascii").splitlines()
    if (len(lines) < 3 or [part.strip() for part in lines[0].split("|")] != ["Inter-", "Receive", "Transmit"]
            or [" ".join(part.split()) for part in lines[1].split("|")] != [
                "face", "bytes packets errs drop fifo frame compressed multicast",
                "bytes packets errs drop fifo colls carrier compressed",
            ]):
        raise WorkerError("NETWORK_ISOLATION_FAILED")
    interfaces = []
    for line in lines[2:]:
        name, separator, counters = line.rpartition(":")
        fields = counters.split()
        if not separator or not name.strip() or len(fields) != 16 or not all(field.isdecimal() for field in fields):
            raise WorkerError("NETWORK_ISOLATION_FAILED")
        interfaces.append(name.strip())
    if any(name != "lo" for name in interfaces):
        raise WorkerError("NETWORK_UNEXPECTED_INTERFACE")
    if interfaces != ["lo"]:
        raise WorkerError("NETWORK_ISOLATION_FAILED")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    if status["NoNewPrivs"].strip() != "1" or int(status["CapEff"], 16):
        raise WorkerError("WORKER_PRIVILEGES_UNSAFE")
    for name, limit in LIMITS.items():
        if resource.getrlimit(getattr(resource, "RLIMIT_" + name.upper())) != (limit, limit):
            raise WorkerError("RESOURCE_LIMIT_UNVERIFIED")


def verify_artifact(path, pin):
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise WorkerError("ARTIFACT_MOUNT_WRITABLE")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != pin:
            raise WorkerError("ARTIFACT_PIN_MISMATCH")


def infer(binary_pin, model_pin, language):
    import resource

    binary, model = Path("/recognizer"), Path("/weights.bin")
    verify_artifact(binary, binary_pin)
    verify_artifact(model, model_pin)
    audio = sys.stdin.buffer.read(AUDIO_BYTES + 1)
    if not 0 < len(audio) <= AUDIO_BYTES:
        raise WorkerError("INVALID_INPUT")
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        source = Path(folder) / "input.wav"
        source.write_bytes(audio)
        output = Path(folder) / "transcript"
        # The approved CPU build must support this fixed file-transcription interface.
        result = subprocess.run(
            [str(binary), "-m", str(model), "-f", str(source), "-l", language, "-t", "2",
             "-ng", "-np", "-nt", "-otxt", "-of", str(output)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if result.returncode:
            if result.returncode < 0:
                raise WorkerError("RESOURCE_LIMIT_OR_SIGNAL")
            raise WorkerError("MODEL_PROCESS_FAILED")
        with output.with_suffix(".txt").open("rb") as transcript:
            raw = transcript.read(RESPONSE_BYTES + 1)
        if len(raw) > RESPONSE_BYTES:
            raise WorkerError("INVALID_MODEL_OUTPUT")
        return {"status": "OK", "text": raw.decode("utf-8"),
                "peak_rss_bytes": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024}


def main():
    mode, parent_network, python_version, *args = sys.argv[1:]
    try:
        isolation(parent_network, python_version)
        result = {"status": "ISOLATED", "network": "PRIVATE_LOOPBACK_ONLY", "limits": LIMITS}
        if mode == "infer":
            result = infer(*args)
    except WorkerError as error:
        result = {"status": str(error)}
    except UnicodeError:
        result = {"status": "INVALID_MODEL_OUTPUT"}
    except (OSError, MemoryError):
        result = {"status": "WORKER_RESOURCE_ERROR"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
