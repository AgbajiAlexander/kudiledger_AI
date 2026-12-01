"""Portable verification. This module imports no KudiLedger application or database code."""

import hashlib
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from uuid import UUID

from tests.admission_crypto import canonical, sha
from tests.conversation_identity import (
    ZERO, RegistryView, VerificationError, checked_wire, parse, public_key, raw_hex, require,
)


PROPOSAL = b"KudiLedger synthetic coordinated pair v1\0"
ACCEPTANCE = b"KudiLedger synthetic custody acceptance v1\0"
FREEZE = b"KudiLedger synthetic custody observed pair v1\0"
DISCLOSURE = b"KudiLedger synthetic custody disclosure v1\0"


CONVERSATION_MARKS = frozenset({
    "revisions", "receipts", "reservations", "attempts", "outcomes", "transitions", "ledger_bindings",
    "ledger_post_starts", "ledger_results", "investigation_audit",
})
LEDGER_MARKS = frozenset({
    "sales", "repayments", "expenses", "debt_adjustments", "sale_reversals", "recovery_operator_audit",
    "synthetic_replay", "synthetic_replay_archive", "synthetic_customer_requests", "synthetic_conversation_links",
})


def uuid_field(value, error):
    require(type(value) is str and str(UUID(value)) == value, error)


def time_field(value):
    require(type(value) is str and len(value) <= 32 and datetime.fromisoformat(value).utcoffset() == timedelta(0),
            "PAIR_CONTINUITY_UNKNOWN")


def validate_snapshot(value, allowed_marks, allowed_histories):
    require(set(value) == {"sha256", "identities", "marks", "histories"}
            and set(value["marks"]) == allowed_marks and set(value["histories"]) == allowed_histories,
            "PAIR_CONTINUITY_UNKNOWN")
    raw_hex(value["sha256"], 32, "PAIR_CONTINUITY_UNKNOWN")
    for mark in value["marks"].values():
        require(type(mark) is list and len(mark) == 2 and type(mark[0]) is int and mark[0] >= 0,
                "PAIR_CONTINUITY_UNKNOWN")
        raw_hex(mark[1], 32, "PAIR_CONTINUITY_UNKNOWN")
    for commitment in value["histories"].values():
        raw_hex(commitment, 32, "PAIR_CONTINUITY_UNKNOWN")


@dataclass(frozen=True)
class Result:
    status: str
    integrity: str = "UNVERIFIED"
    authorization: str = "UNVERIFIED"
    continuity: str = "UNVERIFIED"
    freshness: str = "FRESHNESS_UNVERIFIABLE"
    financial_report: str | None = None
    financial_effect_verified: bool = False

    def document(self):
        return asdict(self)


def envelope_digest(item):
    # Slice 4 commits the canonical statement text and its hex signature.
    return sha([canonical(item["body"]).decode("ascii"), item["signature"]])


def validate_sources(source):
    require(set(source) == {"conversation", "ledger", "replay", "customer"}, "PAIR_CONTINUITY_UNKNOWN")
    for field in ("conversation", "replay", "customer"):
        uuid_field(source[field], "PAIR_CONTINUITY_UNKNOWN")
    require(source["ledger"] == sha([1, source["replay"], source["customer"]]), "PAIR_CONTINUITY_UNKNOWN")


def verify_pair(item, base, previous, number, sources):
    proposal = item["proposal"]
    value = checked_wire(proposal, public_key(base["producer"]), PROPOSAL)
    require(set(value) == {"version", "id", "freeze_signature", "sequence", "previous", "created_at",
                           "capture", "conversation", "ledger", "checkpoints"}, "PAIR_CONTINUITY_UNKNOWN")
    uuid_field(value["id"], "PAIR_CONTINUITY_UNKNOWN")
    time_field(value["created_at"])
    observation = {name: field for name, field in value.items() if name not in {"id", "freeze_signature"}}
    checked_wire({"body": observation, "signature": value["freeze_signature"]},
                 public_key(base["custodian"]), FREEZE)
    receipt = item["receipt"]
    accepted = checked_wire(receipt, public_key(base["custodian"]), ACCEPTANCE)
    time_field(accepted["accepted_at"])
    require(value["version"] == 1 and value["sequence"] == number and value["previous"] == previous
            and value["capture"] == "paired-writer-freeze-v1", "PAIR_CONTINUITY_UNKNOWN")
    require(accepted == {"version": 1, "sequence": number, "previous": previous, "status": "accepted",
                         "checkpoint": envelope_digest(proposal), "custodian": base["identity"],
                         "accepted_at": accepted["accepted_at"], **sources}, "PAIR_CONTINUITY_UNKNOWN")
    conversation, ledger = value["conversation"], value["ledger"]
    validate_snapshot(conversation, CONVERSATION_MARKS, set())
    validate_snapshot(ledger, LEDGER_MARKS, {"replay", "customer"})
    checkpoints = value["checkpoints"]
    require(set(checkpoints) == {"conversation", "replay", "customer"} and conversation["identities"] == {"conversation": sources["conversation"]}
            and ledger["identities"] == {k: sources[k] for k in ("ledger", "replay", "customer")}
            and checkpoints["conversation"] == {"source": sources["conversation"], "sha256": conversation["sha256"]}
            and all(checkpoints[k] == {"source_id": sources[k], "backup_sha256": ledger["sha256"],
                                       "history_sha256": ledger["histories"][k]} for k in ("replay", "customer")),
            "PAIR_CONTINUITY_UNKNOWN")
    return envelope_digest(receipt)


def checkpoint_claim(item, head, previous):
    return {"proposal": envelope_digest(item["proposal"]), "checkpoint": head, "previous": previous}


def witness_claim(item, claim, previous):
    return {**claim, "producer": sha(item["producer"]), "custodian": sha(item["custodian"]),
            "previous_witness": previous}


def verify_chain(chain, view, policy):
    require(type(chain) is list and 0 < len(chain) <= 64, "TRUST_CHAIN_INCOMPLETE")
    sources = policy["sources"]
    validate_sources(sources)
    previous = previous_witness = ZERO
    boundary = 0
    for sequence, item in enumerate(chain, 1):
        require(set(item) == {"proposal", "receipt", "producer", "custodian", "witness"}, "EVIDENCE_TAMPERED")
        head = verify_pair(item, policy["legacy"], previous, sequence, sources)
        current = item["witness"]["body"]["sequence"]
        require(type(current) is int and boundary <= current <= view.sequence, "TRUST_CHAIN_INCOMPLETE")
        claim = checkpoint_claim(item, head, previous)
        for field, operation in (("producer", "propose"), ("custodian", "accept")):
            require(view.verify(item[field], operation, boundary=current, identity=policy["services"][field]) == claim,
                    "EVIDENCE_TAMPERED")
        witness = view.verify(item["witness"], "witness", boundary=current, identity=policy["services"]["witness"])
        require(witness == witness_claim(item, claim, previous_witness), "PAIR_CONTINUITY_UNKNOWN")
        previous, previous_witness, boundary = head, sha(item["witness"]), current
    return previous, previous_witness


def verify(raw, trust, pin, *, epochs=()):
    progress = {}
    try:
        require(hashlib.sha256(trust).hexdigest() == pin, "UNTRUSTED_SIGNER")
        policy = parse(trust)
        require(set(policy) == {"version", "root", "recovery", "registry", "legacy", "services", "sources",
                                "case", "reviewer", "grant", "witness"} and policy["version"] == 1,
                "TRUST_CHAIN_INCOMPLETE")
        require(set(policy["services"]) == {"producer", "custodian", "witness", "case"}
                and len(set(policy["services"].values()) | {policy["reviewer"]}) == 5, "UNTRUSTED_SIGNER")
        root, recovery = public_key(policy["root"]), public_key(policy["recovery"])
        require(root != recovery, "UNTRUSTED_SIGNER")
        package = parse(raw)
        require(set(package) == {"version", "id", "registry", "chain", "manifest", "approval", "grant",
                                 "handoff", "ack", "export"} and package["version"] == 1
                and str(UUID(package["id"])) == package["id"], "EVIDENCE_TAMPERED")
        view = RegistryView(package["registry"], root, recovery, policy["registry"], epochs=epochs)
        checkpoint, witness = verify_chain(package["chain"], view, policy)
        progress["continuity"] = "ATTESTED_PAIR"
        if policy["witness"] is not None and policy["witness"] != witness:
            progress["freshness"] = "CHECKPOINT_STALE"
            raise VerificationError("CHECKPOINT_STALE")
        progress["freshness"] = "LATEST_WITNESSED" if policy["witness"] else "FRESHNESS_UNVERIFIABLE"
        boundary = view.sequence
        manifest = package["manifest"]
        require(set(manifest) == {"version", "case", "checkpoint", "approval", "receipt", "scope", "reservation",
                                  "draft", "attempt", "classification", "evidence", "original_id"}
                and manifest["version"] == 1, "EVIDENCE_TAMPERED")
        for field in ("approval", "receipt", "scope", "reservation", "draft", "attempt", "evidence"):
            raw_hex(manifest[field], 32)
        require(manifest["classification"] in {"VERIFIED_COMMITTED", "VERIFIED_REJECTED", "UNRESOLVED",
                                               "EVIDENCE_CONFLICT", "RESTORE_CONTINUITY_UNKNOWN"},
                "EVIDENCE_TAMPERED")
        scope = {"case": policy["case"], "reviewer": policy["reviewer"], "grant": policy["grant"],
                 "checkpoint": checkpoint, "reveal": False}
        require(manifest["original_id"] is None and manifest["case"] == scope["case"]
                and manifest["scope"] == scope["grant"], "DISCLOSURE_UNAUTHORIZED")
        require(manifest["checkpoint"] == checkpoint and manifest["receipt"] == checkpoint, "PAIR_CONTINUITY_UNKNOWN")
        require(manifest["approval"] == envelope_digest(package["approval"]), "EVIDENCE_TAMPERED")
        approval = checked_wire(package["approval"], public_key(policy["legacy"]["custodian"]), DISCLOSURE)
        require(approval == {"version": 1, "custodian": policy["legacy"]["identity"], **scope},
                "DISCLOSURE_UNAUTHORIZED")
        require(view.verify(package["grant"], "grant", boundary=boundary,
                            identity=policy["services"]["case"]) == scope, "DISCLOSURE_UNAUTHORIZED")
        handoff = package["handoff"]
        require(set(handoff) == {"id", "bundle", "audit", "acknowledgement"}
                and str(UUID(handoff["id"])) == handoff["id"] and handoff["bundle"] == sha(manifest),
                "EVIDENCE_TAMPERED")
        raw_hex(handoff["audit"], 32)
        raw_hex(handoff["acknowledgement"], 32)
        require(view.verify(package["ack"], "acknowledge", boundary=boundary,
                            identity=scope["reviewer"]) == {**scope, **handoff}, "DISCLOSURE_UNAUTHORIZED")
        document = {name: value for name, value in package.items() if name != "export"}
        require(view.verify(package["export"], "export", boundary=boundary,
                            identity=policy["services"]["case"]) == sha(document), "EVIDENCE_TAMPERED")
        progress.update(integrity="VERIFIED",
                        authorization="VERIFIED" if policy["witness"] else "HISTORICAL_AUTHORIZATION_UNWITNESSED",
                        financial_report=manifest["classification"])
        return Result("VERIFIED" if policy["witness"] else "FRESHNESS_UNVERIFIABLE", **progress)
    except VerificationError as error:
        return Result(str(error), **progress)
    except (KeyError, TypeError, ValueError, RecursionError, IndexError, AttributeError):
        return Result("EVIDENCE_TAMPERED", **progress)
