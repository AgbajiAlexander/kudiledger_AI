import json
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from app.conversation.durable import Checkpoint
from tests import test_conversation_ledger as fixtures
from app.conversation.durable import _file_digest
from tests.admission_crypto import openssl, sha
from tests.conversation_custody import (
    ACCEPTANCE, CONFLICT, CONTINUITY, GENESIS, PROPOSAL, STALE, UNAVAILABLE,
    Custodian, CustodyError, CustodyReader, Producer, Signed, Trust, Witness, database, signed,
)
from tests.conversation_handoff import Handoff
from tests.conversation_investigation_harness import UNRESOLVED, VERIFIED_COMMITTED
from tests.conversation_ledger_harness import PairedCheckpoint
from tests.replay_retention_harness import HistoryCheckpoint


def checkpoints(value):
    items = value["checkpoints"]
    return PairedCheckpoint(Checkpoint(**items["conversation"]), HistoryCheckpoint(**items["replay"]),
                            HistoryCheckpoint(**items["customer"]))


CHILD = fixtures.CHILD.split("def interrupt(", 1)[0] + """
from tests.conversation_custody import Custodian, CustodyReader, Producer, Trust, Signed, Witness
from tests.conversation_handoff import Handoff
paths = data["files"]
trust = Trust("synthetic-custodian", bytes.fromhex(data["producer_pub"]), bytes.fromhex(data["custodian_pub"]),
              store.source, replay.source_id, customers.source_id)
witness = Witness(paths["witness"], trust).latest
phase = data["phase"]
def stop(obj, name, after=True):
    execute = getattr(obj, name)
    def run(*args, **kwargs):
        if after:
            execute(*args, **kwargs)
        os._exit(57)
    setattr(obj, name, run)
def decode(value):
    return Signed(*(bytes.fromhex(item) for item in value))
if phase.startswith("proposal") or phase == "accept":
    if phase == "accept":
        custodian = Custodian(paths["custody_db"], trust, witness, paths["custodian_key"], lambda: now)
        stop(custodian, "accept")
        custodian.accept(decode(data["proposal"]), paths["snapshot"], paths["financial"])
    producer = Producer(paths["producer_db"], paths["producer_key"])
    if phase == "proposal-before":
        stop(producer, "_insert")
    elif phase == "proposal-after":
        stop(producer, "propose")
    producer.propose(decode(data["freeze"]), trust.custodian)
else:
    from tests.test_conversation_custody import checkpoints
    value = json.loads(bytes.fromhex(data["proposal"][0]))
    point = checkpoints(value)
    history_store = DurableConversation(paths["snapshot"], store.source, restored=point.conversation,
                                         live_authority=store, clock=lambda: now)
    history_replay = ReplayRetention(paths["financial"], replay.source_id, paths["archives"],
                                      restored_from=point.replay.backup_sha256, checkpoint=point.replay)
    history_customers = CustomerRequests(paths["financial"], customers.source_id, customers.schema_digest,
                                         CustomerRequests._identity(paths["financial"]), checkpoint=point.customer,
                                         restored_from=point.customer.backup_sha256)
    history = ConversationLedgerFixture(history_store, ledger, history_replay, history_customers,
                                         checkpoint=point, live=adapter)
    handoff = Handoff(investigation, CustodyReader(paths["custody_db"], trust, witness))
    if phase == "bundle":
        stop(handoff, "_record")
    elif phase == "delivery":
        stop(handoff, "deliver")
    elif phase == "ack":
        stop(handoff, "acknowledge")
        handoff.acknowledge(data["case"], data["token"], history, decode(data["approval"]),
                            data["handoff"], data["confirmation"])
    handoff.deliver(data["case"], data["token"], history, decode(data["approval"]))
"""


class TestConversationCustody(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.TestConversationLedger()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.review = self.fx.investigation()
        self.root = self.fx.root
        self.producer_key, producer_public = self.key("producer")
        self.custodian_key, custodian_public = self.key("custodian")
        self.trust = Trust("synthetic-custodian", producer_public, custodian_public, self.fx.store.source,
                           self.fx.replay.source_id, self.fx.customers.source_id)
        self.witness = Witness(self.root / "independent-latest.sqlite", self.trust)
        self.witness.initialize()
        self.producer = Producer(self.root / "producer.sqlite", self.producer_key)
        self.custodian = Custodian(self.root / "accepted.sqlite", self.trust, self.witness.latest,
                                  self.custodian_key, lambda: self.fx.now, live=self.fx.adapter)
        self.reader = CustodyReader(self.custodian.path, self.trust, self.witness.latest)
        self.producer.initialize()
        self.custodian.initialize()
        self.handoff = Handoff(self.review, self.reader)
        self.handoff.initialize()

    def key(self, name):
        location = self.root / (name + ".pem")
        self.assertEqual(openssl("genpkey", "-algorithm", "ED25519", "-out", location).returncode, 0)
        public = openssl("pkey", "-in", location, "-pubout", "-outform", "DER")
        self.assertEqual(public.returncode, 0)
        return location, public.stdout

    def paths(self, label):
        return self.root / (label + "-conversation.sqlite"), self.root / (label + "-ledger.sqlite")

    def capture(self, label, sequence=1):
        paths = self.paths(label)
        freeze = self.custodian.observe_pair(*paths, sequence, self.witness.latest())
        return self.producer.propose(freeze, self.trust.custodian), paths

    def publish(self, proposal, paths):
        receipt = self.custodian.accept(proposal, *paths)
        self.witness.advance(receipt)
        return receipt

    def history(self, proposal, paths):
        return self.fx.restored(*paths, checkpoints(proposal.verify(self.trust.producer, PROPOSAL)))

    def grant(self, phase="after-commit"):
        self.fx.interrupted_customer(self.fx.route, self.fx.token, phase)
        return self.fx.enroll_review(self.review, "yes")

    def approval(self, case):
        with self.fx.store._transaction(read=True) as db:
            row = db.execute("SELECT * FROM investigation_cases WHERE id=?", (case,)).fetchone()
        return self.custodian.approve(case, row["reviewer"], row["digest"], row["reveal"])

    def count(self, table):
        return self.fx.conversation_sql(f"SELECT count(*) FROM {table}")[0][0]

    def child(self, phase, paths, *, token=None, proposal=None, approval=None, freeze=None, **extras):
        data = dict(store=str(self.fx.store.path), ledger=str(self.fx.fx.path), archives=str(self.fx.archives),
                    conversation_source=self.fx.store.source, replay_source=self.fx.replay.source_id,
                    customer_source=self.fx.customers.source_id, schema=self.fx.customers.schema_digest,
                    identity=self.fx.customers.file_identity, route=asdict(self.fx.route),
                    token=token or self.fx.token, phase=phase, at=self.fx.now.isoformat(),
                    producer_pub=self.trust.producer.hex(), custodian_pub=self.trust.custodian.hex(), **extras)
        data["files"] = {name: str(path) for name, path in {
            "producer_db": self.producer.path, "custody_db": self.custodian.path, "witness": self.witness.path,
            "snapshot": paths[0], "financial": paths[1], "archives": self.fx.archives,
        }.items()}
        if phase.startswith("proposal"):
            data["files"]["producer_key"] = str(self.producer_key)
        if phase == "accept":
            data["files"]["custodian_key"] = str(self.custodian_key)
        for name, envelope in (("proposal", proposal), ("approval", approval), ("freeze", freeze)):
            if envelope:
                data[name] = [envelope.content.hex(), envelope.signature.hex()]
        run = subprocess.run([sys.executable, "-c", CHILD], input=json.dumps(data), text=True,
                             capture_output=True, timeout=55, check=False)
        self.assertEqual(run.returncode, 57, run.stderr)

    def test_monotonic_signed_custody_rejects_concurrent_stale_and_rollback(self):
        first, paths = self.capture("first")
        contender, alternatives = self.capture("concurrent")
        def accept(data):
            try:
                return self.custodian.accept(data[0], *data[1])
            except CustodyError as error:
                return str(error)
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(accept, [(first, paths), (contender, alternatives)]))
        self.assertEqual(sum(isinstance(item, Signed) for item in outcomes), 1)
        self.assertIn(UNAVAILABLE, outcomes)
        winner = next(i for i, item in enumerate(outcomes) if isinstance(item, Signed))
        accepted = outcomes[winner]
        self.witness.advance(accepted)
        loser = ((first, paths), (contender, alternatives))[1 - winner]
        with self.assertRaisesRegex(CustodyError, STALE):
            self.custodian.accept(loser[0], *loser[1])
        prior_file = self.root / "older-custody.sqlite"
        shutil.copyfile(self.custodian.path, prior_file)
        self.fx.confirm("sale", "Amina bought goods for {N}10.01. She paid {N}0 reference LATER")
        next_proposal, later = self.capture("later", 2)
        new_receipt = self.publish(next_proposal, later)
        self.assertEqual(len(self.reader.history()), 2)
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.witness.advance(accepted)
        self.assertEqual(new_receipt.verify(self.trust.custodian, ACCEPTANCE)["previous"], accepted.digest)
        with self.assertRaisesRegex(CustodyError, UNAVAILABLE):
            CustodyReader(prior_file, self.trust, self.witness.latest).history()
        with database(self.custodian.path, read=False) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("DELETE FROM custody")

    def test_proposal_tampering_wrong_identity_rewind_and_mixed_paths(self):
        self.fx.confirm("sale", "Amina bought goods for {N}10.01. She paid {N}0 reference BOUND")
        first, original = self.capture("live")
        receipt = self.publish(first, original)
        value = first.verify(self.trust.producer, PROPOSAL)
        for change in ({"version": 9}, {"created_at": "altered"}, {"sequence": 2, "previous": GENESIS}):
            forged = signed(self.producer_key, PROPOSAL, {**value, **change})
            with self.assertRaisesRegex(CustodyError, CONFLICT):
                self.custodian.accept(forged, *original)
        false_source = {**value["conversation"], "identities": {"conversation": "another"}}
        forged = signed(self.producer_key, PROPOSAL, {**value, "conversation": false_source})
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.custodian.accept(forged, *original)
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.custodian.accept(signed(self.custodian_key, PROPOSAL, value), *original)
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            CustodyReader(self.custodian.path, replace(self.trust, producer=self.trust.custodian), self.witness.latest)
        self.fx.confirm("pay", "Amina paid me {N}1.02 for her debt reference AFTER")
        second, updated = self.capture("new", 2)
        for mixed in ((original[0], updated[1]), (updated[0], original[1])):
            with self.assertRaisesRegex(CustodyError, CONFLICT):
                self.custodian.accept(second, *mixed)
        self.publish(second, updated)
        rewind = signed(self.producer_key, PROPOSAL, {**value, "id": str(uuid4()), "sequence": 3,
                                                     "previous": self.witness.latest()})
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.custodian.accept(rewind, *original)
        with self.reader.current() as latest, self.assertRaisesRegex(CustodyError, STALE):
            self.reader.pair(latest, self.history(first, original), original)
        self.assertNotEqual(receipt.digest, self.witness.latest())
        self.fx.conversation_sql("DROP TRIGGER ledger_bindings_no_update")
        self.fx.conversation_sql("UPDATE ledger_bindings SET bound_at='altered'")
        proposal, modified = self.capture("prefix", 3)
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.custodian.accept(proposal, *modified)

    def test_coordinated_capture_serializes_a_concurrent_financial_write(self):
        from tests.conversation_custody import backup_database
        reached, release, writing = Event(), Event(), Event()
        def pause(source, target):
            reached.set()
            if not release.wait(8):
                raise RuntimeError("Capture test did not release snapshot")
            return backup_database(source, target)
        def mutation():
            writing.set()
            return self.fx.confirm("sale", "Amina bought goods for {N}10.01. She paid {N}0 reference RACE")
        with patch("tests.conversation_custody.backup_database", side_effect=pause), ThreadPoolExecutor(2) as pool:
            capturing = pool.submit(self.capture, "atomic")
            try:
                self.assertTrue(reached.wait(8))
                posting = pool.submit(mutation)
                self.assertTrue(writing.wait(8))
                self.assertFalse(posting.done())
            finally:
                release.set()
            proposal, paths = capturing.result(12)
            self.assertEqual(posting.result(12).state, "FINANCIAL_COMMITTED_VERIFIED")
        self.publish(proposal, paths)
        value = proposal.verify(self.trust.producer, PROPOSAL)
        self.assertEqual(value["conversation"]["marks"]["reservations"][0], 0)
        self.assertEqual(self.fx.counts(), (1, 1, 0, 0, 1))

    def test_case_handoff_redaction_acknowledgement_and_revocation(self):
        case, token = self.grant()
        proposal, paths = self.capture("pair")
        self.publish(proposal, paths)
        approval = self.approval(case)
        history = self.history(proposal, paths)
        before = self.fx.counts()
        ledger_digest = _file_digest(self.fx.fx.path)
        def deliver():
            return self.handoff.deliver(case, token, history, approval)
        with ThreadPoolExecutor(2) as pool:
            first, second = list(pool.map(lambda _: deliver(), range(2)))
        self.assertEqual(first, second)
        self.assertEqual(first.classification, VERIFIED_COMMITTED)
        self.assertIsNone(first.original_id)
        self.assertNotIn(b"Example", first.manifest)
        self.assertEqual(first.commitment, sha(json.loads(first.manifest)))
        self.assertEqual(self.count("evidence_handoffs"), 1)
        with self.assertRaisesRegex(PermissionError, "HANDOFF_REVOKED"):
            self.handoff.retrieve(case, self.fx.token, history, approval, first.handoff)
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.handoff.deliver(case, token, history, Signed(approval.content + b" ", approval.signature))
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.handoff.acknowledge(case, token, history, approval, first.handoff, "acknowledge altered")
        for _ in range(2):
            self.assertEqual(self.handoff.acknowledge(case, token, history, approval, first.handoff,
                                                     "acknowledge " + first.commitment), first)
        self.assertEqual(self.count("investigation_audit"), 0)
        reveal, reveal_token = self.fx.enroll_review(self.review, "yes", reveal=True, reviewer="MANAGER")
        revealed = self.handoff.deliver(reveal, reveal_token, history, self.approval(reveal))
        self.assertEqual(revealed.original_id, self.fx.recover("yes").original_id)
        self.assertEqual(self.count("evidence_acknowledgements"), 1)
        self.review.revoke_case(case)
        with self.assertRaisesRegex(PermissionError, "HANDOFF_REVOKED"):
            self.handoff.retrieve(case, token, history, approval, first.handoff)
        self.assertEqual(self.fx.counts(), before)
        self.assertEqual(_file_digest(self.fx.fx.path), ledger_digest)

    def test_revocation_queued_and_tampered_handoff_audit(self):
        case, token = self.grant()
        proposal, paths = self.capture("pair")
        self.publish(proposal, paths)
        history = self.history(proposal, paths)
        approval = self.approval(case)
        bundle = self.handoff.deliver(case, token, history, approval)
        with self.assertRaises(sqlite3.IntegrityError):
            self.fx.conversation_sql("UPDATE evidence_handoffs SET bundle='tampered'")
        self.fx.conversation_sql("DROP TRIGGER evidence_handoffs_no_update")
        self.fx.conversation_sql("UPDATE evidence_handoffs SET bundle='tampered'")
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.handoff.retrieve(case, token, history, approval, bundle.handoff)
        queued = Event()
        acquire = self.fx.store._transaction

        @contextmanager
        def observe(**options):
            queued.set()
            with acquire(**options) as db:
                yield db

        with ThreadPoolExecutor() as pool:
            with acquire() as db, patch.object(self.fx.store, "_transaction", side_effect=observe):
                work = pool.submit(self.handoff.deliver, case, token, history, approval)
                self.assertTrue(queued.wait(8))
                db.execute("UPDATE investigation_cases SET revoked=1 WHERE id=?", (case,))
            with self.assertRaisesRegex(PermissionError, "HANDOFF_REVOKED"):
                work.result(8)
        self.assertEqual(self.count("evidence_handoffs"), 1)
        self.assertEqual(self.fx.counts(), (2, 0, 0, 0, 0))

    def test_unknown_survives_custody_and_latest_tampering_fails_closed(self):
        case, token = self.grant("reserved")
        proposal, paths = self.capture("unknown")
        receipt = self.publish(proposal, paths)
        history = self.history(proposal, paths)
        approval = self.approval(case)
        first = self.handoff.deliver(case, token, history, approval)
        self.assertEqual(first.classification, UNRESOLVED)
        hidden = paths[1].with_suffix(".hidden")
        paths[1].rename(hidden)
        with self.assertRaisesRegex(CustodyError, UNAVAILABLE):
            self.handoff.retrieve(case, token, history, approval, first.handoff)
        hidden.rename(paths[1])
        original = paths[1].read_bytes()
        paths[1].write_bytes(original + b"tampered")
        with self.assertRaisesRegex(CustodyError, CONFLICT):
            self.handoff.retrieve(case, token, history, approval, first.handoff)
        paths[1].write_bytes(original)
        finding = self.review.inspect(case, token)
        self.review.decide(case, token, finding.classification, "confirm " + finding.evidence)
        next_proposal, next_paths = self.capture("new", 2)
        self.publish(next_proposal, next_paths)
        self.assertNotEqual(receipt.digest, self.witness.latest())
        with self.assertRaisesRegex(CustodyError, STALE):
            self.handoff.retrieve(case, token, history, approval, first.handoff)
        second = self.handoff.deliver(case, token, self.history(next_proposal, next_paths), self.approval(case))
        self.assertNotEqual(second.commitment, first.commitment)
        self.assertEqual(self.count("investigation_audit"), 1)
        self.assertEqual(self.fx.counts(), (1, 0, 0, 0, 0))

    def test_process_boundaries_leave_idempotent_custody_and_handoff(self):
        case, token = self.grant()
        paths = self.paths("proposed")
        freeze = self.custodian.observe_pair(*paths, 1, GENESIS)
        self.child("proposal-before", paths, freeze=freeze)
        with database(self.producer.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM proposals").fetchone()[0], 0)
        self.child("proposal-after", paths, freeze=freeze)
        with database(self.producer.path) as db:
            row = db.execute("SELECT content,signature FROM proposals").fetchone()
            proposal = Signed(*row)
        self.child("accept", paths, proposal=proposal)
        with self.assertRaisesRegex(CustodyError, UNAVAILABLE):
            self.reader.history()
        self.publish(proposal, paths)
        approval = self.approval(case)
        history = self.history(proposal, paths)
        self.child("bundle", paths, token=token, proposal=proposal, approval=approval, case=case)
        self.assertEqual(self.count("evidence_handoffs"), 0)
        self.child("delivery", paths, token=token, proposal=proposal, approval=approval, case=case)
        bundle = self.handoff.deliver(case, token, history, approval)
        self.child("ack", paths, token=token, proposal=proposal, approval=approval, case=case,
                   handoff=bundle.handoff, confirmation="acknowledge " + bundle.commitment)
        self.assertEqual(self.handoff.acknowledge(case, token, history, approval, bundle.handoff,
                                                 "acknowledge " + bundle.commitment), bundle)
        self.assertEqual(self.count("evidence_handoffs"), 1)
        self.assertEqual(self.count("evidence_acknowledgements"), 1)
        self.assertEqual(self.fx.counts(), (2, 0, 0, 0, 0))
