"""Synthetic signed evidence verification. Intentionally unavailable to the application."""

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from app.operations.mapping_catchup import fingerprint
from app.operations.tenant_readiness import verify_tenant_readiness
from tests import fence_restore_harness as restore
from tests.durable_admission_journal import TrustRejected, canonical, reconciliation_binding, sha


ROLES = frozenset({"artifact-publisher", "backup-custodian", "restore-operator",
                   "security-reviewer", "product-owner", "writer-admission"})
HEX_FIELDS = {"artifact_sha256", "build_provenance_sha256", "backup_sha256", "frozen_sha256",
              "fence_sha256", "readiness_sha256", "reconciliation_sha256", "custody_sha256"}
LABEL_FIELDS = {"purpose", "operation", "environment", "repository", "backup_id", "source_id",
                "target_id", "scope", "sqlite_runtime", "capture_event"}
DYNAMIC = {"case_id", "approval_id", "issued_at", "expires_at"}
CLAIMS = HEX_FIELDS | LABEL_FIELDS | DYNAMIC | {"version", "revision", "epoch", "versions", "capture_sequence"}
SIGNATURE_FIELDS = {"key_id", "authority", "role", "algorithm", "signature"}
SPKI_ED25519 = bytes.fromhex("302a300506032b6570032100")
MAX_LIFETIME = 300
MAX_CLOCK_SKEW = 15
SYNTHETIC_OPERATION = {
    "purpose": "synthetic-admission",
    "operation": "restore-and-admit",
    "scope": "restore-and-issue-one-mapped-writer",
}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise TrustRejected("duplicate_field")
    return result


def _exact_label(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9._:/-]{0,127}", value) is not None


def _hex(value, length=64):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _parse(wire):
    try:
        if type(wire) is not bytes or len(wire) > 32768:
            raise TrustRejected("invalid_encoding")
        envelope = json.loads(wire.decode("ascii"), object_pairs_hook=_unique)
        if wire != canonical(envelope):
            raise TrustRejected("noncanonical_encoding")
    except TrustRejected:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise TrustRejected("invalid_encoding") from None
    if type(envelope) is not dict or envelope.keys() != {"claims", "signatures"}:
        raise TrustRejected("unexpected_fields")
    claims, signatures = envelope["claims"], envelope["signatures"]
    if type(claims) is not dict or claims.keys() != CLAIMS:
        raise TrustRejected("unexpected_fields")
    if type(claims["version"]) is not int or claims["version"] != 1:
        raise TrustRejected("unsupported_version")
    if any(not _hex(claims[name]) for name in HEX_FIELDS) or not _hex(claims["revision"], 40):
        raise TrustRejected("invalid_digest")
    if any(not _exact_label(claims[name]) for name in LABEL_FIELDS):
        raise TrustRejected("invalid_label")
    for key in ("case_id", "approval_id"):
        try:
            if type(claims[key]) is not str or str(UUID(claims[key])) != claims[key]:
                raise ValueError()
        except (TypeError, ValueError):
            raise TrustRejected("invalid_identifier") from None
    if any(type(claims[k]) is not int or not 0 < claims[k] < 2**63
           for k in ("epoch", "capture_sequence", "issued_at", "expires_at")):
        raise TrustRejected("invalid_integer")
    versions = claims["versions"]
    if (type(versions) is not list or any(type(value) is not int for value in versions)
            or versions not in ([1], [1, 2], [1, 2, 3])):
        raise TrustRejected("unsupported_schema")
    if type(signatures) is not list or len(signatures) > len(ROLES):
        raise TrustRejected("invalid_signatures")
    for entry in signatures:
        if type(entry) is not dict or entry.keys() != SIGNATURE_FIELDS:
            raise TrustRejected("unexpected_fields")
        if entry["algorithm"] != "Ed25519":
            raise TrustRejected("unsupported_algorithm")
        if (not all(_exact_label(entry[name]) for name in ("key_id", "authority", "role"))
                or not _hex(entry["signature"], 128)):
            raise TrustRejected("invalid_signature_encoding")
    return claims, signatures


def signature_message(claims, metadata):
    return b"KudiLedger synthetic admission evidence v1\x00" + canonical({"claims": claims, **metadata})


def openssl(*args):
    binary = shutil.which("openssl")
    if binary is None and (git := shutil.which("git")):
        bundled = Path(git).resolve().parent.parent / "mingw64" / "bin" / "openssl.exe"
        if bundled.is_file():
            binary = str(bundled)
    if binary is None:
        raise TrustRejected("openssl_unavailable")
    try:
        return subprocess.run([binary, *map(str, args)], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise TrustRejected("openssl_unavailable") from None


@dataclass(frozen=True)
class TrustedKey:
    authority: str
    role: str
    public_der: bytes
    revoked: bool = False


def _verify_signature(key, message, signature):
    with TemporaryDirectory(prefix="kld-ed25519-verify-") as folder:
        root = Path(folder)
        public, data, signed = (root / name for name in ("public.der", "message", "signature"))
        public.write_bytes(key.public_der)
        data.write_bytes(message)
        signed.write_bytes(signature)
        return openssl("pkeyutl", "-verify", "-pubin", "-inkey", public, "-keyform", "DER",
                       "-rawin", "-in", data, "-sigfile", signed).returncode == 0


class SignedAdmission:
    def __init__(self, trust, expected_policy, registry, *, target_path):
        if any(expected_policy.get(name) != value for name, value in SYNTHETIC_OPERATION.items()):
            raise TrustRejected("unsupported_operation")
        self.trust = dict(trust)
        self.expected = canonical(expected_policy)
        self.registry = registry
        self.target_path = target_path
        for key_id, key in self.trust.items():
            if (type(key) is not TrustedKey or not _exact_label(key_id)
                    or not _exact_label(key.authority) or key.role not in ROLES
                    or type(key.revoked) is not bool or type(key.public_der) is not bytes
                    or not key.public_der.startswith(SPKI_ED25519)
                    or len(key.public_der) != len(SPKI_ED25519) + 32):
                raise TrustRejected("invalid_trusted_key")
        if (len({key.public_der for key in self.trust.values()}) != len(self.trust)
                or len({key.authority for key in self.trust.values()}) != len(self.trust)):
            raise TrustRejected("duplicate_trusted_authority")

    def verify(self, wire, *, now):
        claims, signatures = _parse(wire)
        if (type(now) is not int or claims["issued_at"] > now + MAX_CLOCK_SKEW
                or claims["expires_at"] <= now or not 0 < claims["expires_at"] - claims["issued_at"] <= MAX_LIFETIME):
            raise TrustRejected("approval_outside_time_policy")
        if canonical({k: v for k, v in claims.items() if k not in DYNAMIC}) != self.expected:
            raise TrustRejected("admission_policy_mismatch")
        roles = set()
        for entry in signatures:
            key = self.trust.get(entry["key_id"])
            if key is None or key.revoked:
                raise TrustRejected("untrusted_signing_key")
            if (key.role != entry["role"] or key.authority != entry["authority"] or key.role in roles):
                raise TrustRejected("wrong_or_duplicate_role")
            metadata = {k: v for k, v in entry.items() if k != "signature"}
            if not _verify_signature(key, signature_message(claims, metadata), bytes.fromhex(entry["signature"])):
                raise TrustRejected("invalid_signature")
            roles.add(key.role)
        if roles != ROLES:
            raise TrustRejected("required_approvals_missing")
        return claims

    def restore_and_admit(self, wire, *, now, lab, manifest, artifact, target_id):
        if type(lab) is not restore.FenceRestoreRehearsal or lab.destination != self.target_path:
            raise TrustRejected("unowned_fixture")
        claims = self.verify(wire, now=now)
        lab._owned(lab.backup, "backup.sqlite")
        lab._owned(lab.frozen, "frozen.sqlite")
        lab._owned(lab.destination, "restored.sqlite")
        if (type(artifact) is not bytes or hashlib.sha256(artifact).hexdigest() != claims["artifact_sha256"]
                or target_id != claims["target_id"] or manifest.sha256 != claims["fence_sha256"]
                or manifest.epoch != claims["epoch"] or list(manifest.versions) != claims["versions"]
                or manifest.runtime != claims["sqlite_runtime"]):
            raise TrustRejected("runtime_binding_mismatch")
        if fingerprint(lab.backup) != claims["backup_sha256"] or fingerprint(lab.frozen) != claims["frozen_sha256"]:
            raise TrustRejected("snapshot_binding_mismatch")
        if sha(verify_tenant_readiness(lab.backup)) != claims["readiness_sha256"]:
            raise TrustRejected("readiness_binding_mismatch")
        if sha(reconciliation_binding(claims, lab)) != claims["reconciliation_sha256"]:
            raise TrustRejected("reconciliation_binding_mismatch")
        signatures = _parse(wire)[1]
        trust_set = sorted((item["key_id"], item["role"], item["authority"],
                            hashlib.sha256(self.trust[item["key_id"]].public_der).hexdigest())
                           for item in signatures)
        self.registry._reserve_verified(claims, hashlib.sha256(wire).hexdigest(), sha(trust_set), now)
        case_id = claims["case_id"]
        self.registry._transition(case_id, "RESTORING", now)
        approval = restore.TestAdmission(
            restore.admission_hash(claims["backup_sha256"], claims["frozen_sha256"], manifest),
            restore.APPROVED_REVISION, restore.TEST_AUTHORITY, "approve",
        )
        restore_completed = False
        try:
            result = lab.restore(claims["backup_sha256"], claims["frozen_sha256"], manifest, approval)
            restore_completed = True
            published = lab._publication_digest()
        except restore.RestoreRejected:
            if restore_completed or lab.destination.exists():
                self.registry._transition(case_id, "OUTCOME_UNKNOWN", now, outcome="interrupted")
            else:
                self.registry._transition(case_id, "FAILED", now, outcome="restore_failed")
            raise
        except Exception:
            self.registry._transition(case_id, "OUTCOME_UNKNOWN", now, outcome="interrupted")
            raise
        self.registry._transition(case_id, "PUBLISHED", now, publication=published)
        try:
            writer = lab.issue_writer()
        except restore.RestoreRejected:
            self.registry._transition(case_id, "FAILED", now, outcome="admission_failed")
            raise
        self.registry._transition(case_id, "ADMITTED", now, publication=published)
        return result, writer
