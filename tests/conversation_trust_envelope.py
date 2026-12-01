"""Independent trust distribution for the disposable conversation sandbox."""

import hashlib
from datetime import datetime, timedelta, timezone

from tests.admission_crypto import canonical, sha
from tests.conversation_identity import ZERO, checked_wire, parse, public_key, raw_hex, require, wire


DISTRIBUTION = b"KLD independently distributed trust v1\0"
FIELDS = {"version", "algorithm", "domain", "sequence", "previous", "root", "recovery", "custodian",
          "sources", "services", "registry", "witness", "policy", "created", "expires"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def utc(value):
    instant = datetime.fromisoformat(value)
    require(instant.utcoffset() == timedelta(0), "UNTRUSTED_ENVELOPE")
    return instant


def history(records, anchor):
    require(type(records) is list and 0 < len(records) <= 128, "TRUST_CHAIN_INCOMPLETE")
    public = public_key(anchor["distributor"])
    head, previous_time = ZERO, None
    for sequence, signed in enumerate(records, 1):
        statement = checked_wire(signed, public, DISTRIBUTION)
        require(set(statement) == FIELDS and type(statement["version"]) is int and statement["version"] == 1
                and statement["algorithm"] == "Ed25519", "UNTRUSTED_ENVELOPE")
        require(type(statement["sequence"]) is int and statement["sequence"] == sequence
                and statement["previous"] == head, "TRUST_CHAIN_INCOMPLETE")
        for field in ("domain", "sources", "services", "root", "recovery", "custodian"):
            require(statement[field] == anchor[field], "UNTRUSTED_ENVELOPE")
        for field in ("registry", "witness", "policy"):
            raw_hex(statement[field], 32, "UNTRUSTED_ENVELOPE")
        created, expires = utc(statement["created"]), utc(statement["expires"])
        require(created < expires <= created + timedelta(days=1)
                and (previous_time is None or created >= previous_time), "UNTRUSTED_ENVELOPE")
        head, previous_time = sha(signed), created
    return head, statement


def policy_binding(policy):
    return {"root": digest(public_key(policy["root"])), "recovery": digest(public_key(policy["recovery"])),
            "custodian": policy["services"]["custodian"], "sources": policy["sources"],
            "services": sha(policy["services"]),
            "registry": policy["registry"], "witness": policy["witness"], "policy": sha(policy)}


def authenticated_policy(policy_raw, chain_raw, anchor_raw, anchor_pin, *, now=None):
    """Check a current independently pinned envelope, never an anchor from the package."""
    require(digest(anchor_raw) == anchor_pin, "UNTRUSTED_ENVELOPE")
    anchor = parse(anchor_raw)
    require(set(anchor) == {"version", "domain", "distributor", "root", "recovery", "custodian", "sources", "services", "head"}
            and anchor["version"] == 1, "UNTRUSTED_ENVELOPE")
    chain, policy = parse(chain_raw), parse(policy_raw)
    require(set(chain) == {"envelopes"}, "TRUST_CHAIN_INCOMPLETE")
    head, statement = history(chain["envelopes"], anchor)
    require(anchor["head"] is not None, "FRESHNESS_UNVERIFIABLE")
    require(head == anchor["head"], "CHECKPOINT_STALE")
    for field, value in policy_binding(policy).items():
        require(statement[field] == value, "UNTRUSTED_ENVELOPE")
    clock = now or datetime.now(timezone.utc)
    require(utc(statement["created"]) <= clock < utc(statement["expires"]), "FRESHNESS_UNVERIFIABLE")
    return digest(policy_raw)


def issue(private, anchor, policy, sequence, previous, now, expires):
    body = {"version": 1, "algorithm": "Ed25519", "domain": anchor["domain"], "sequence": sequence,
            "previous": previous, **policy_binding(policy), "created": now.isoformat(), "expires": expires.isoformat()}
    for field in ("sources", "services", "root", "recovery", "custodian"):
        require(body[field] == anchor[field], "UNTRUSTED_ENVELOPE")
    return wire(private, DISTRIBUTION, body)
