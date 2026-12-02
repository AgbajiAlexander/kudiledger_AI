"""Read-only acceptance of externally pinned recovery evidence inventories."""

from tests.admission_crypto import sha
from tests.conversation_admin_signoff import review
from tests.conversation_identity import ZERO, parse, raw_hex, require
from tests.conversation_cross_host_trust import uuid
from tests.conversation_trust_envelope import digest

HOSTS = ("source", "archive", "witness")
PROBES = (
    "source_archive_key", "source_retention_write", "archive_financial_credential",
    "archive_pin_write", "witness_source_key", "witness_root_approval",
    "approver_foreign_key", "registry_quorum_bypass", "reviewer_restoration_write",
    "unauthorized_evidence_overwrite",
)


def _hash(value):
    raw_hex(value, 32, "MANIFEST_INVALID")
    require(value != ZERO, "MANIFEST_INVALID")


def _inventory(entries, names):
    require(type(entries) is dict and set(entries) == set(names), "MANIFEST_INVALID")
    for value in entries.values():
        _hash(value)


def _validate_observations(observations, report):
    hosts = observations["hosts"]
    require(type(hosts) is dict and set(hosts) == set(HOSTS), "MANIFEST_INVALID")
    for identity in hosts.values():
        uuid(identity)
    require(len(set(hosts.values())) == len(HOSTS), "MANIFEST_INVALID")
    financial = observations["financial"]
    require(type(financial) is dict and set(financial) == {"before", "after"}
            and financial["before"] == financial["after"]
            and financial == report["financial_digest"], "FINANCIAL_BYTES_CHANGED")
    _hash(financial["before"])
    _inventory(observations["probes"], PROBES)
    _inventory(observations["stages"], map(str, range(1, 20)))
    require(observations["classification"] == report["boundaries"]["administrative_processes"]
            and observations["classification"] in {"SIMULATED", "NOT_VERIFIED"}, "MANIFEST_INVALID")


def build(exercise_raw, trust_raw, observations, signoff_head):
    """Assemble an inventory. Acceptance still requires independently delivered pins."""
    package = parse(exercise_raw)
    report, evidence = package["report"], package["evidence"]
    trust = parse(trust_raw)
    require(set(observations) == {"hosts", "financial", "probes", "stages", "classification"},
            "MANIFEST_INVALID")
    _validate_observations(observations, report)
    raw_hex(signoff_head, 32, "SIGNOFF_CONFLICT")
    return {**{key: report[key] for key in (
                "exercise", "commit", "domain", "protocols", "references")},
            **observations, "version": 1, "report": digest(exercise_raw), "roster": trust["roster"],
            "initial": report["initial_commitments"],
            "fingerprints": {"anchor": trust["anchor"], "retainer": digest(bytes.fromhex(trust["retainer"])),
                             "approvers": sha(evidence["anchor"]["approvers"])},
            "restoration": sha(evidence["restoration"]["body"]["approval"]),
            "transition": evidence["retention"][-1]["body"]["commitments"],
            "signoff_head": signoff_head,
            "limitations": ["ADMINISTRATIVE_PROVENANCE_REQUIRES_HUMAN_REVIEW",
                            "OFFLINE_FRESHNESS_AS_OF_INDEPENDENT_PINS"]}


def accept(raw, expected_digest, exercise_raw, trust_raw, trust_digest, records, signoff_head):
    """Validate bytes and references as of external pins. Human provenance is separately reviewed."""
    _hash(expected_digest)
    require(digest(raw) == expected_digest, "MANIFEST_PIN_MISMATCH")
    manifest = parse(raw)
    require(set(manifest) == {"version", "report", "exercise", "commit", "domain", "protocols", "hosts",
                              "fingerprints", "references", "initial", "restoration", "transition",
                              "financial", "probes", "stages", "roster", "signoff_head", "limitations",
                              "classification"}
            and type(manifest["version"]) is int and manifest["version"] == 1
            and manifest["classification"] in {"SIMULATED", "NOT_VERIFIED"}, "MANIFEST_INVALID")
    require(manifest["signoff_head"] == signoff_head, "SIGNOFF_CONFLICT")
    result = review(exercise_raw, trust_raw, trust_digest, records=records, signoff_head=signoff_head)
    observations = {key: manifest[key] for key in ("hosts", "financial", "probes", "stages", "classification")}
    require(manifest == build(exercise_raw, trust_raw, observations, signoff_head), "MANIFEST_CONFLICT")
    require(manifest["transition"]["epoch"] > manifest["initial"]["epoch"], "MANIFEST_CONFLICT")
    observation_head = sha({key: value for key, value in manifest.items() if key != "signoff_head"})
    require(all(entry["body"]["review_evidence"] == observation_head for entry in records), "SIGNOFF_CONFLICT")
    return {**result, "manifest": expected_digest, "observation_head": observation_head,
            "observations": manifest["classification"], "stage_b": "NOT_VERIFIED"}
