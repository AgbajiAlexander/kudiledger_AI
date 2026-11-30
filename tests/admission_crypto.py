"""Disposable OpenSSL Ed25519 helpers shared by admission and checkpoint fixtures."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


SPKI_ED25519 = bytes.fromhex("302a300506032b6570032100")


class CryptoUnavailable(ValueError):
    pass


def canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def sha(document):
    return hashlib.sha256(canonical(document)).hexdigest()


def openssl(*args):
    binary = shutil.which("openssl")
    if binary is None and (git := shutil.which("git")):
        bundled = Path(git).resolve().parent.parent / "mingw64" / "bin" / "openssl.exe"
        if bundled.is_file():
            binary = str(bundled)
    if binary is None:
        raise CryptoUnavailable("openssl_unavailable")
    try:
        return subprocess.run([binary, *map(str, args)], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise CryptoUnavailable("openssl_unavailable") from None


def verify_signature(public_der, message, signature):
    with TemporaryDirectory(prefix="kld-ed25519-verify-") as folder:
        root = Path(folder)
        public, data, signed = (root / name for name in ("public.der", "message", "signature"))
        public.write_bytes(public_der)
        data.write_bytes(message)
        signed.write_bytes(signature)
        return openssl("pkeyutl", "-verify", "-pubin", "-inkey", public, "-keyform", "DER",
                       "-rawin", "-in", data, "-sigfile", signed).returncode == 0


def sign(private, message):
    with TemporaryDirectory(prefix="kld-synthetic-sign-") as folder:
        data = Path(folder) / "message"
        data.write_bytes(message)
        result = openssl("pkeyutl", "-sign", "-inkey", private, "-rawin", "-in", data)
        if result.returncode != 0 or len(result.stdout) != 64:
            raise CryptoUnavailable("synthetic_signing_failed")
        return result.stdout
