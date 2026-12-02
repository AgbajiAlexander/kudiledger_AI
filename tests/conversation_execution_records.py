"""Verify the public records behind a Slice 11 manifest's observation digests."""

from tests.admission_crypto import sha
from tests.conversation_cross_host_trust import uuid
from tests.conversation_exercise_manifest import HOSTS, PROBES, _hash
from tests.conversation_identity import VerificationError, require
from tests.conversation_trust_envelope import digest

SIDECARS = ("wal", "shm", "journal")
OWNERS = ("source", "source", "archive", "archive", "witness", "witness",
          "approver", "registry", "reviewer", "unauthorized")


def _principal(value, code):
    require(type(value) is str, code)
    try:
        uuid(value)
    except (ValueError, VerificationError) as error:
        raise VerificationError(code) from error


def _records(manifest, bundle, group):
    records = bundle[group]
    expected = manifest[group]
    require(type(records) is dict and set(records) == set(expected), "OBSERVATION_MISSING")
    for name, record in records.items():
        require(type(record) is dict and record.get("id") == name
                and record.get("exercise") == manifest["exercise"], "OBSERVATION_CONFLICT")
        require(sha(record) == expected[name], "OBSERVATION_DIGEST_MISMATCH")
        _hash(record.get("audit"))
    return records


def verify_records(manifest, report, bundle):
    """Check coverage and consistency without treating asserted custody as observed isolation."""
    require(type(bundle) is dict and set(bundle) == {"version", "stages", "probes"} and type(bundle["version"]) is int
            and bundle["version"] == 1, "OBSERVATION_CONFLICT")
    stages = _records(manifest, bundle, "stages")
    probes = _records(manifest, bundle, "probes")
    for name, record in stages.items():
        extra = {"1": {"hosts"}, "17": {"before", "after"}}.get(name, set())
        require(set(record) == {"id", "exercise", "audit", "result"} | extra
                and record["result"] == "PASS", "STAGE_NOT_PASSED")
    for name, actor in zip(PROBES, OWNERS, strict=True):
        record = probes[name]
        require(set(record) == {"id", "exercise", "audit", "result", "role", "principal"}
                and record["result"] == "DENIED" and record["role"] == actor, "PROBE_NOT_DENIED")
        _principal(record["principal"], "PROBE_NOT_DENIED")

    hosts = stages["1"]["hosts"]
    anchor = report["evidence"]["anchor"]
    fingerprints = {"source": sha(anchor["sources"]), "archive": digest(bytes.fromhex(anchor["archive"])),
                    "witness": manifest["fingerprints"]["retainer"]}
    require(type(hosts) is dict and set(hosts) == set(HOSTS), "HOST_PREFLIGHT_FAILED")
    admins = set()
    for role in HOSTS:
        item = hosts[role]
        require(type(item) is dict and set(item) == {"host", "principal", "commit", "anchor", "fingerprint", "clean"}
                and item["host"] == manifest["hosts"][role] and item["commit"] == manifest["commit"]
                and item["anchor"] == manifest["fingerprints"]["anchor"]
                and item["fingerprint"] == fingerprints[role] and item["clean"] is True,
                "HOST_PREFLIGHT_FAILED")
        _principal(item["principal"], "HOST_PREFLIGHT_FAILED")
        admins.add(item["principal"])
    require(len(admins) == len(HOSTS), "HOST_PREFLIGHT_FAILED")
    for probe in probes.values():
        if probe["role"] in HOSTS:
            require(probe["principal"] == hosts[probe["role"]]["principal"], "OBSERVATION_CONFLICT")
        if probe["role"] == "approver":
            require(probe["principal"] in anchor["approvers"], "OBSERVATION_CONFLICT")

    integrity = stages["17"]
    for point in ("before", "after"):
        files = integrity[point]
        require(type(files) is dict and set(files) == {"ledger", *SIDECARS}
                and files["ledger"] == manifest["financial"][point], "FINANCIAL_BYTES_CHANGED")
        for sidecar in SIDECARS:
            if files[sidecar] is not None:
                _hash(files[sidecar])
    require(integrity["before"] == integrity["after"], "FINANCIAL_BYTES_CHANGED")
    return {"observation_records": "VERIFIED_AGAINST_MANIFEST", "stages": len(stages), "probes": len(probes)}
