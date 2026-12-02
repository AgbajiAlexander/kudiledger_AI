"""Verify an exact exercise evidence package and separately supplied human signoff."""

from tests.admission_crypto import sha
from tests.conversation_archive_restoration import AUDITED, RESTORE
from tests.conversation_cross_host_trust import QUORUM, STALE, TRANSITION, UNAVAILABLE, archive_states, validated_anchor, uuid
from tests.conversation_identity import ZERO, checked_wire, parse, public_key, raw_hex, require
from tests.conversation_independent_retention import RETAIN
from tests.conversation_trust_envelope import digest

SIGNOFF = b"KLD independent recovery governance signoff v1\0"
ROLES = ("operator", "independent_verifier", "security_reviewer", "product_owner")

EXPECTED_SCENARIOS = {
    "stale_backup": STALE,
    "corrupt_backup": UNAVAILABLE,
    "missing_independent_pin": UNAVAILABLE,
    "archive_unavailable": UNAVAILABLE,
    "authenticated_restoration": "RESTORED",
    "zero_approvers": QUORUM,
    "one_approver": QUORUM,
    "duplicate_approval": QUORUM,
    "incomplete_transition": TRANSITION,
    "two_approvers_and_root_activation": "TRUST_CONTINUITY_VERIFIED",
    "historical_offline_evidence": "HISTORICALLY_VERIFIED",
    "older_epoch_backup": STALE,
}


def verify_exercise(raw, trust_raw, trusted_digest):
    require(digest(trust_raw) == trusted_digest, "UNTRUSTED_SIGNER")
    trust = parse(trust_raw)
    require(set(trust) == {"version", "commit", "report", "anchor", "retainer", "retention_head", "roster", "mode"}
            and trust["version"] == 1 and trust["mode"] in {"synthetic", "human"}, "EVIDENCE_TAMPERED")
    require(digest(raw) == trust["report"], "EVIDENCE_TAMPERED")
    raw_hex(trust["commit"], 20)
    package = parse(raw)
    require(set(package) == {"report", "evidence"}, "EVIDENCE_TAMPERED")
    report, evidence = package["report"], package["evidence"]
    require(report["version"] == 1 and report["commit"] == trust["commit"]
            and report["financial_bytes_unchanged"] is True and report["worktree_dirty"] is False
            and report["boundaries"].get("administrative_processes") in {"SIMULATED", "NOT_VERIFIED"}
            and report["boundaries"] == {"signed_evidence": "VERIFIED_CRYPTOGRAPHIC",
                                        "administrative_processes": report["boundaries"]["administrative_processes"], "local_os": "NOT_VERIFIED",
                                        "cross_host": "NOT_VERIFIED"}, "EXERCISE_NOT_VERIFIED")
    uuid(report["exercise"])
    require(type(report["scenarios"]) is list and len(report["scenarios"]) == len(EXPECTED_SCENARIOS)
            and {item["scenario"] for item in report["scenarios"]} == set(EXPECTED_SCENARIOS)
            and all(item["expected"] == item["observed"] == EXPECTED_SCENARIOS[item["scenario"]]
                    and item["ledger_bytes_unchanged"] is True
                    and item["classification"] == "VERIFIED_CRYPTOGRAPHIC" for item in report["scenarios"]),
            "EXERCISE_NOT_VERIFIED")
    anchor = evidence["anchor"]
    require(sha(anchor) == trust["anchor"] and anchor["domain"] == report["domain"], "UNTRUSTED_SIGNER")
    archive_keys = validated_anchor(anchor)
    states = archive_states(evidence["archive"], anchor)
    by_head = {state.head: state for state in states}
    retainer = public_key(trust["retainer"])
    require(evidence["retainer_public"] == trust["retainer"] and retainer not in archive_keys, "UNTRUSTED_SIGNER")
    restore = checked_wire(evidence["restoration"], archive_keys[3], AUDITED)
    approval = checked_wire(restore["approval"], archive_keys[2], RESTORE)
    restored = by_head.get(approval["trusted"])
    require(restored is not None and restore["version"] == 1 and restore["sequence"] == 1
            and restore["previous"] == ZERO and restore["outcome"] == "VALIDATED"
            and restore["incident"] == approval["incident"] and approval["version"] == 1
            and approval["result"] == "VERIFIED" and approval["candidate"] == approval["trusted"]
            and approval["domain"] == anchor["domain"] and approval["sources"] == anchor["sources"]
            and approval["archive"] == digest(archive_keys[3]) and approval["epoch"] == len(restored.epochs)
            and all(approval[field] == restored.vector[field] for field in ("registry", "witness", "custody", "audit")),
            "AUDIT_HEAD_CONFLICT")
    restoration_head = sha(evidence["restoration"])
    previous, sequence, last_archive, retained_audit, retainer_identity = ZERO, 0, 0, ZERO, None
    require(type(evidence["retention"]) is list and 1 <= len(evidence["retention"]) <= 96, "TRUST_CHAIN_INCOMPLETE")
    for receipt in evidence["retention"]:
        body = checked_wire(receipt, retainer, RETAIN)
        vector = body["commitments"]
        state = by_head.get(vector["archive"])
        sequence += 1
        if retainer_identity is None:
            retainer_identity = body["retainer"]
            uuid(retainer_identity)
        require(state is not None and state.sequence >= last_archive and body["sequence"] == sequence
                and body["version"] == 1 and body["previous"] == previous
                and body["retainer"] == retainer_identity and body["signer"] == digest(retainer)
                and body["domain"] == anchor["domain"] and body["sources"] == anchor["sources"]
                and body["result"] == "EXTERNALLY_ACCEPTED", "TRUST_CHAIN_INCOMPLETE")
        audit = vector["restoration"]
        require(audit in {ZERO, restoration_head} and (retained_audit == ZERO or audit == retained_audit)
                and (audit == ZERO or state.sequence >= restored.sequence), "AUDIT_HEAD_CONFLICT")
        expected = {"archive": state.head, "archive_seq": state.sequence, "restoration": audit,
                    "epoch": len(state.epochs), "eligible": sorted(set(anchor["approvers"]) - set(state.disabled)),
                    "phase": state.phase, "incident": state.incident, **state.vector}
        require(vector == expected, "TRUST_HEAD_STALE")
        previous, last_archive, retained_audit = sha(receipt), state.sequence, audit
    require(previous == trust["retention_head"] and previous != ZERO and state.head == anchor["head"]
            and state.phase == "active" and retained_audit == restoration_head, "TRUST_HEAD_STALE")
    require(report["references"] == {"initial_retention": sha(evidence["retention"][0]),
                                      "restoration": restoration_head, "final_retention": previous,
                                      "final_archive": state.head}
            and report["initial_commitments"] == evidence["retention"][0]["body"]["commitments"],
            "EVIDENCE_TAMPERED")
    roster = trust["roster"]
    require(type(roster) is dict and (not roster or set(roster) == set(ROLES)), "UNTRUSTED_SIGNER")
    ids, keys = set(), set(archive_keys) | {retainer}
    for entry in roster.values():
        require(type(entry) is dict and set(entry) == {"identity", "public"}, "UNTRUSTED_SIGNER")
        uuid(entry["identity"])
        key = public_key(entry["public"])
        require(key not in keys and entry["identity"] not in ids, "UNTRUSTED_SIGNER")
        keys.add(key)
        ids.add(entry["identity"])
    return report, trust


def review(raw, trust_raw, trusted_digest, *, records=(), signoff_head=None):
    report, trust = verify_exercise(raw, trust_raw, trusted_digest)
    require(type(records) in {tuple, list} and len(records) <= len(ROLES), "SIGNOFF_CONFLICT")
    require(not records or signoff_head not in {None, ZERO}, "SIGNOFF_CONFLICT")
    previous, approvals = ZERO, {}
    for role, entry in zip(ROLES, records):
        require(role in trust["roster"] and "REJECTED" not in approvals.values(), "SIGNOFF_CONFLICT")
        principal = trust["roster"][role]
        body = checked_wire(entry, public_key(principal["public"]), SIGNOFF)
        require(body == {"version": 1, "role": role, "identity": principal["identity"], "previous": previous,
                         "exercise": report["exercise"], "commit": trust["commit"], "report": trust["report"],
                         "review_evidence": body["review_evidence"], "decision": body["decision"]}
                and body["decision"] in {"APPROVED", "REJECTED"}, "SIGNOFF_CONFLICT")
        raw_hex(body["review_evidence"], 32, "SIGNOFF_CONFLICT")
        require(body["review_evidence"] != ZERO, "SIGNOFF_CONFLICT")
        approvals[role] = body["decision"]
        previous = sha(entry)
    require(previous == (signoff_head or ZERO), "SIGNOFF_CONFLICT")
    genuine = trust["mode"] == "human"
    return {"version": 1, "exercise": report["exercise"], "commit": trust["commit"], "report": trust["report"],
            "evidence": "VERIFIED_CRYPTOGRAPHIC", "freshness": "INDEPENDENT_PIN_AS_OF",
            "cross_host": "NOT_VERIFIED", "signoff_head": previous,
            "signoff": {role: approvals.get(role, "PENDING") if genuine else "PENDING" for role in ROLES},
            "deployment": "NO_GO"}
