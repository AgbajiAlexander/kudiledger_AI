"""Offline verifier for independently retained heads and supervised root epochs."""

from dataclasses import dataclass, replace
from uuid import UUID

from tests.admission_crypto import canonical, sha
from tests.conversation_identity import ZERO, VerificationError, checked_wire, parse, public_key, raw_hex, require
from tests.conversation_offline_evidence import Result, validate_sources, verify, verify_chain
from tests.conversation_identity import RegistryView
from tests.conversation_trust_envelope import digest, utc


OBSERVATION = b"KLD cross-host observation v1\0"
RETAINED = b"KLD cross-host retention v1\0"
APPROVAL = b"KLD cross-host root recovery approval v1\0"
ACTIVATION = b"KLD cross-host replacement possession v1\0"
DISABLE = b"KLD cross-host disable recovery approver v1\0"
QUORUM = "RECOVERY_QUORUM_UNAVAILABLE"
RECOVERY_REQUIRED = "TRUST_RECOVERY_REQUIRED"
STALE = "TRUST_HEAD_STALE"
UNAVAILABLE = "EXTERNAL_WITNESS_UNAVAILABLE"
TRANSITION = "ROOT_TRANSITION_UNVERIFIED"
AUDIT = "AUDIT_HEAD_CONFLICT"
VECTOR = {"registry", "registry_seq", "witness", "witness_seq", "custody", "audit", "audit_seq", "policy"}


@dataclass
class History:
    head: str
    sequence: int
    phase: str
    root: bytes
    epochs: tuple
    vector: dict | None
    incident: str | None = None
    transition: dict | None = None
    disabled: tuple = ()


def uuid(value):
    require(type(value) is str and str(UUID(value)) == value, RECOVERY_REQUIRED)


def validated_anchor(anchor):
    require(set(anchor) == {"version", "domain", "sources", "root", "recovery", "observer",
                            "archive", "approvers", "head"} and anchor["version"] == 1, RECOVERY_REQUIRED)
    uuid(anchor["domain"])
    validate_sources(anchor["sources"])
    keys = [public_key(anchor[field]) for field in ("root", "recovery", "observer", "archive")]
    require(type(anchor["approvers"]) is dict and len(anchor["approvers"]) == 3, TRANSITION)
    for identity, public in anchor["approvers"].items():
        uuid(identity)
        keys.append(public_key(public))
    require(len(set(keys)) == len(keys), TRANSITION)
    return keys


def root_claim(state, anchor, incident, replacement):
    return {
        "version": 1, "policy": "two-of-three-v1", "domain": anchor["domain"], "incident": incident,
        "old": digest(state.root), "replacement": replacement.hex(), "new": digest(replacement),
        "epoch": len(state.epochs) + 1, "activate_at": state.vector["registry_seq"] + 1,
        "registry": state.vector["registry"], "witness": state.vector["witness"],
        "custody": state.vector["custody"], "audit": state.vector["audit"], "external": state.head,
    }


def validate_vector(vector, previous):
    require(type(vector) is dict and set(vector) == VECTOR, RECOVERY_REQUIRED)
    for dimension in ("registry", "witness", "custody", "audit", "policy"):
        raw_hex(vector[dimension], 32, RECOVERY_REQUIRED)
    for dimension in ("registry", "witness", "audit"):
        number = vector[dimension + "_seq"]
        require(type(number) is int and number >= (0 if dimension == "audit" else 1), RECOVERY_REQUIRED)
        if previous:
            code = AUDIT if dimension == "audit" else STALE
            require(number >= previous[dimension + "_seq"], code)
            if number == previous[dimension + "_seq"]:
                require(vector[dimension] == previous[dimension], code)
    require(vector["registry"] != ZERO and vector["witness"] != ZERO and vector["custody"] != ZERO
            and (vector["audit_seq"] == 0) == (vector["audit"] == ZERO), RECOVERY_REQUIRED)
    if previous and vector["witness_seq"] == previous["witness_seq"]:
        require(vector["custody"] == previous["custody"], STALE)


def require_quorum(approvals, claim, anchor, disabled, domain):
    require(type(approvals) is list and 2 <= len(approvals) <= 3, QUORUM)
    identities = set()
    for approval in approvals:
        identity = approval["identity"]
        require(set(approval) == {"identity", "signature"} and identity in anchor["approvers"]
                and identity not in disabled and identity not in identities, QUORUM)
        checked_wire({"body": claim, "signature": approval["signature"]},
                     public_key(anchor["approvers"][identity]), domain)
        identities.add(identity)


def disable_claim(state, anchor, identity):
    return {"version": 1, "domain": anchor["domain"], "external": state.head,
            "identity": identity, "reason": "compromise"}


def advance(state, observation, anchor, root_keys):
    event = checked_wire(observation, public_key(anchor["observer"]), OBSERVATION)
    require(set(event) == {"version", "id", "domain", "sources", "authority", "sequence", "previous",
                           "kind", "created", "payload"} and event["version"] == 1
            and event["domain"] == anchor["domain"] and event["sources"] == anchor["sources"]
            and event["authority"] == digest(public_key(anchor["observer"])), RECOVERY_REQUIRED)
    uuid(event["id"])
    utc(event["created"])  # Canonical UTC metadata only. Signed sequence governs ordering.
    require(type(event["sequence"]) is int and event["sequence"] == state.sequence + 1
            and event["previous"] == state.head, STALE)
    kind, payload = event["kind"], event["payload"]
    if kind == "checkpoint":
        require(state.phase in {"active", "activated"} and set(payload) == {"root", "vector"}
                and payload["root"] == digest(state.root), TRANSITION)
        validate_vector(payload["vector"], state.vector)
        if state.phase == "activated":
            require(payload["vector"]["registry_seq"] >= state.epochs[-1][0], TRANSITION)
        return replace(state, phase="active", vector=payload["vector"], incident=None, transition=None)
    if kind == "declare":
        require(state.phase == "active" and state.vector is not None and
                set(payload) == {"incident", "affected", "reason", "vector"}
                and payload["affected"] == digest(state.root) and payload["reason"] in {"compromise", "lost_key"}
                and payload["vector"] == state.vector, TRANSITION)
        uuid(payload["incident"])
        return replace(state, phase="declared", incident=payload["incident"])
    if kind == "approve":
        require(state.phase == "declared" and set(payload) == {"claim", "approvals"}, TRANSITION)
        claim, approvals = payload["claim"], payload["approvals"]
        replacement = public_key(claim["replacement"])
        require(replacement not in root_keys and replacement != state.root and
                replacement not in {root for _, root in state.epochs}
                and claim == root_claim(state, anchor, state.incident, replacement), TRANSITION)
        require_quorum(approvals, claim, anchor, state.disabled, APPROVAL)
        return replace(state, phase="approved", transition=claim)
    if kind == "disable_approver":
        require(state.phase in {"active", "declared", "approved"} and state.vector is not None
                and set(payload) == {"claim", "approvals"}, TRANSITION)
        claim = payload["claim"]
        identity = claim["identity"]
        require(identity in anchor["approvers"] and identity not in state.disabled
                and claim == disable_claim(state, anchor, identity), TRANSITION)
        require_quorum(payload["approvals"], claim, anchor, (*state.disabled, identity), DISABLE)
        return replace(state, disabled=(*state.disabled, identity), transition=None,
                       phase="declared" if state.phase == "approved" else state.phase)
    if kind == "activate":
        require(state.phase == "approved" and set(payload) == {"claim", "proof"}
                and payload["claim"] == state.transition, TRANSITION)
        replacement = public_key(state.transition["replacement"])
        require(checked_wire(payload["proof"], replacement, ACTIVATION) ==
                {"claim": state.transition, "approved": state.head}, TRANSITION)
        return replace(state, phase="activated", root=replacement,
                       epochs=(*state.epochs, (state.transition["activate_at"], replacement)))
    raise VerificationError(TRANSITION)


def archive_states(records, anchor, *, pinned=True):
    keys = validated_anchor(anchor)
    require(type(records) is list and len(records) <= 96, UNAVAILABLE)
    current = History(ZERO, 0, "active", keys[0], (), None)
    states, ids = [], set()
    for record in records:
        require(set(record) == {"observation", "acceptance"}, RECOVERY_REQUIRED)
        observation = record["observation"]
        observed = observation["body"]
        utc(observed["created"])
        update = advance(current, observation, anchor, keys)
        accepted = checked_wire(record["acceptance"], keys[3], RETAINED)
        require(accepted == {"version": 1, "domain": anchor["domain"], "observation": sha(observation),
                             "sequence": observed["sequence"], "previous": current.head,
                             "archive": digest(keys[3]), "created": accepted["created"]}, RECOVERY_REQUIRED)
        utc(accepted["created"])
        require(observed["id"] not in ids, STALE)
        ids.add(observed["id"])
        current = replace(update, head=sha(record), sequence=observed["sequence"])
        states.append(current)
    if pinned:
        require(anchor["head"] is not None and anchor["head"] != ZERO and bool(states), UNAVAILABLE)
        require(current.head == anchor["head"], STALE)
    return states


def verify_portable(package_raw, policy_raw, archive_raw, anchor_raw, pin, *, historical=False):
    try:
        require(digest(anchor_raw) == pin, "UNTRUSTED_SIGNER")
        anchor, history, policy = parse(anchor_raw), parse(archive_raw), parse(policy_raw)
        require(set(history) == {"version", "records"} and history["version"] == 1, RECOVERY_REQUIRED)
        states = archive_states(history["records"], anchor)
        current = states[-1]
        require(policy["root"] == anchor["root"] and policy["recovery"] == anchor["recovery"]
                and policy["sources"] == anchor["sources"], "UNTRUSTED_SIGNER")
        if historical:
            eligible = [item for record, item in zip(history["records"], states, strict=True)
                        if record["observation"]["body"]["kind"] == "checkpoint" and item.vector["policy"] == sha(policy)]
            require(bool(eligible), STALE)
            selected = eligible[-1]
        else:
            require(current.phase == "active", TRANSITION)
            selected = current
        known = selected.vector
        require(known is not None and known["policy"] == sha(policy) and known["registry"] == policy["registry"]
                and known["witness"] == policy["witness"], STALE)
        result = verify(package_raw, policy_raw, digest(policy_raw), epochs=selected.epochs)
        if result.status != "VERIFIED":
            return result
        package = parse(package_raw)
        view = RegistryView(package["registry"], public_key(anchor["root"]), public_key(anchor["recovery"]),
                            known["registry"], epochs=selected.epochs)
        head, witness = verify_chain(package["chain"], view, policy)
        require(head == known["custody"] and witness == known["witness"] and view.sequence == known["registry_seq"]
                and len(package["chain"]) == known["witness_seq"], STALE)
        return replace(result, status="HISTORICALLY_VERIFIED" if historical else "TRUST_CONTINUITY_VERIFIED",
                       freshness="HISTORICAL" if historical else "EXTERNALLY_PINNED_AS_OF")
    except VerificationError as error:
        return Result(str(error))
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, RecursionError):
        return Result(RECOVERY_REQUIRED)
