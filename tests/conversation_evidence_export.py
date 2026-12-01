"""Live synthetic adapters for managed custody proofs and redacted exports."""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from tests.admission_crypto import canonical, sha
from tests.conversation_custody import database, initialize
from tests.conversation_identity import ZERO, parse, require, service_sign
from tests.conversation_offline_evidence import checkpoint_claim, verify, verify_chain, verify_pair, witness_claim


@dataclass(frozen=True)
class Credential:
    kid: str
    private: str | Path

    def sign(self, view, operation, payload, expected):
        return service_sign(self.private, self.kid, view, operation, payload, expected)


def legacy_records(custody):
    """Read source-producer and custodian proofs while the accepted head is checked."""
    with custody.current() as current, database(custody.path) as db:
        rows = []
        for row in db.execute("SELECT * FROM custody ORDER BY sequence"):
            rows.append({
                "proposal": {"body": parse(row["proposal"]), "signature": row["producer_signature"].hex()},
                "receipt": {"body": parse(row["receipt"]), "signature": row["custodian_signature"].hex()},
            })
        return rows, current[0]


class ManagedWitness:
    """Independent signed freshness journal, initialized without any source or reviewer key."""

    def __init__(self, path, credential, registry, policy):
        self.path, self.credential, self.registry, self.policy = path, credential, registry, policy

    def initialize(self):
        initialize(self.path, """CREATE TABLE managed_checkpoint (
            sequence INTEGER PRIMARY KEY, checkpoint TEXT UNIQUE NOT NULL, item BLOB NOT NULL
        ) STRICT""", "managed_checkpoint", "sequence=NEW.sequence OR checkpoint=NEW.checkpoint")

    @staticmethod
    def _history(db, view, policy, expected):
        rows = db.execute("SELECT sequence,checkpoint,item FROM managed_checkpoint ORDER BY sequence").fetchall()
        chain = [parse(row["item"]) for row in rows]
        if not chain:
            require(expected == ZERO, "TRUST_CHAIN_INCOMPLETE")
            return chain, ZERO, ZERO
        previous, witnessed = verify_chain(chain, view, policy)
        require(all(row["sequence"] == index and row["checkpoint"] == item["witness"]["body"]["payload"]["checkpoint"]
                    for index, (row, item) in enumerate(zip(rows, chain, strict=True), 1)), "EVIDENCE_TAMPERED")
        require(witnessed == expected, "CHECKPOINT_STALE")
        return chain, previous, witnessed

    def observe(self, item):
        policy = parse(canonical(self.policy()))
        expected, expected_registry = policy["witness"], policy["registry"]
        with self.registry.snapshot(expected_registry) as (_, view), database(self.path, read=False) as db:
            chain, previous, witness = self._history(db, view, policy, expected)
            head = verify_pair(item, policy["legacy"], previous, len(chain) + 1, policy["sources"])
            claim = checkpoint_claim(item, head, previous)
            for field, operation in (("producer", "propose"), ("custodian", "accept")):
                require(view.verify(item[field], operation, boundary=view.sequence,
                                    identity=policy["services"][field]) == claim, "EVIDENCE_TAMPERED")
            signed_item = {**item, "witness": self.credential.sign(
                view, "witness", witness_claim(item, claim, witness), expected_registry,
            )}
            view.verify(signed_item["witness"], "witness", boundary=view.sequence,
                        identity=policy["services"]["witness"])
            require(self.policy() == policy, "TRUST_CHAIN_INCOMPLETE")
            db.execute("INSERT INTO managed_checkpoint VALUES (?,?,?)",
                       (len(chain) + 1, head, canonical(signed_item)))
            return sha(signed_item["witness"])

    def read(self, view, policy, expected):
        with database(self.path) as db:
            return self._history(db, view, policy, expected)[0]


class EvidenceExporter:
    """Persists deterministic redacted packages while the handoff's live checks are held."""

    def __init__(self, path, handoff, credential, registry, witness, policy):
        self.path, self.handoff, self.credential = path, handoff, credential
        self.registry, self.witness, self.policy = registry, witness, policy

    def initialize(self):
        initialize(self.path, "CREATE TABLE exports(id TEXT PRIMARY KEY, digest TEXT NOT NULL, package BLOB NOT NULL) STRICT",
                   "exports", "id=NEW.id")

    def export(self, case, token, history, approval, handoff, *, grant, ack):
        policy = parse(canonical(self.policy()))
        expected_registry = policy["registry"]
        with self.registry.snapshot(expected_registry) as (records, view):
            return self._export(case, token, history, approval, handoff, grant, ack, policy, records, view)

    def _export(self, case, token, history, approval, handoff, grant, ack, policy, records, view):
        expected_registry = policy["registry"]
        chain = self.witness.read(view, policy, policy["witness"])
        current, witnessed = verify_chain(chain, view, policy)
        require(policy["witness"] is not None and witnessed == policy["witness"], "CHECKPOINT_STALE")

        def seal(bundle, reviewer, scope_digest, audit_digest, acknowledgement_digest):
            require(bundle.checkpoint == current, "CHECKPOINT_STALE")
            require(bundle.original_id is None and policy["case"] == case and policy["reviewer"] == reviewer
                    and policy["grant"] == scope_digest, "DISCLOSURE_UNAUTHORIZED")
            delivery = {"id": bundle.handoff, "bundle": bundle.commitment, "audit": audit_digest,
                        "acknowledgement": acknowledgement_digest}
            identity = str(uuid5(NAMESPACE_URL, "kld:offline:v1:" + sha([delivery, witnessed, expected_registry])))
            document = {
                "version": 1, "id": identity, "registry": records, "chain": chain,
                "manifest": parse(bundle.manifest),
                "approval": {"body": parse(bundle.approval), "signature": bundle.approval_signature.hex()},
                "grant": grant, "handoff": delivery, "ack": ack,
            }
            document["export"] = self.credential.sign(view, "export", sha(document), expected_registry)
            raw, trust = canonical(document), canonical(policy)
            result = verify(raw, trust, hashlib.sha256(trust).hexdigest(), epochs=view.epochs)
            require(result.status == "VERIFIED", result.status)
            with database(self.path, read=False) as db:
                require(self.policy() == policy, "TRUST_CHAIN_INCOMPLETE")
                prior = db.execute("SELECT digest,package FROM exports WHERE id=?", (identity,)).fetchone()
                digest = hashlib.sha256(raw).hexdigest()
                if prior is None:
                    self._insert(db, identity, digest, raw)
                else:
                    require(tuple(prior) == (digest, raw), "EVIDENCE_TAMPERED")
            return raw

        return self.handoff.export_redacted(case, token, history, approval, handoff, seal)

    @staticmethod
    def _insert(db, identity, digest, raw):
        db.execute("INSERT INTO exports VALUES (?,?,?)", (identity, digest, raw))
