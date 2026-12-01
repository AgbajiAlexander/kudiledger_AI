"""Synthetic validation of pinned exercise evidence and governance records."""

import copy
import unittest
from uuid import uuid4

from tests.admission_crypto import canonical, sha
from tests.conversation_admin_signoff import ROLES, SIGNOFF, review
from tests.conversation_identity import ZERO, VerificationError, wire
from tests.conversation_recovery_exercise import exercise
from tests.conversation_trust_envelope import digest
from tests import test_conversation_cross_host_recovery


class TestAdministratorSignoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = exercise()
        cls.package["report"]["worktree_dirty"] = False  # Synthetic clean-checkout metadata.
        cls.fixture = test_conversation_cross_host_recovery.TestCrossHostRootRecovery()
        cls.addClassCleanup(cls.fixture.doCleanups)
        cls.fixture.setUp()

    def setUp(self):
        self.package = copy.deepcopy(type(self).package)
        report = self.package["report"]
        evidence = self.package["evidence"]
        self.trust = dict(version=1, commit=report["commit"], report=digest(canonical(self.package)),
                          anchor=sha(evidence["anchor"]), retainer=evidence["retainer_public"],
                          retention_head=report["references"]["final_retention"], roster={}, mode="synthetic")

    def evaluate(self, records=(), head=None):
        trust = canonical(self.trust)
        return review(canonical(self.package), trust, digest(trust), records=records, signoff_head=head)

    def signed_records(self, decisions, mode="synthetic"):
        self.trust["mode"] = mode
        result, previous = [], ZERO
        for role, decision in zip(ROLES, decisions):
            key, public = self.fixture.fx.fx.key(str(uuid4()))
            identity = str(uuid4())
            self.trust["roster"][role] = {"identity": identity, "public": public.hex()}
            if decision is None:
                continue
            claim = dict(version=1, role=role, identity=identity, previous=previous,
                         exercise=self.package["report"]["exercise"], commit=self.trust["commit"],
                         report=self.trust["report"], review_evidence="ab" * 32, decision=decision)
            result.append(wire(key, SIGNOFF, claim))
            previous = sha(result[-1])
        return result, previous

    def test_real_exercise_evidence_with_no_human_records_is_pending(self):
        value = self.evaluate()
        self.assertEqual(value["signoff"], dict.fromkeys(ROLES, "PENDING"))
        self.assertEqual(value["cross_host"], "NOT_VERIFIED")
        self.assertEqual(value["deployment"], "NO_GO")

    def test_synthetic_records_never_issue_human_signoff(self):
        records, head = self.signed_records(["APPROVED"] * 4)
        self.assertEqual(self.evaluate(records, head)["signoff"], dict.fromkeys(ROLES, "PENDING"))

    def test_incomplete_signed_fixture_leaves_later_roles_pending(self):
        records, head = self.signed_records(["APPROVED", None, None, None], "human")
        self.assertEqual(self.evaluate(records, head)["signoff"],
                         dict(zip(ROLES, ("APPROVED", "PENDING", "PENDING", "PENDING"))))

    def test_rejection_blocks_subsequent_records(self):
        records, head = self.signed_records(["APPROVED", "REJECTED", "APPROVED", None], "human")
        with self.assertRaises(VerificationError):
            self.evaluate(records, head)
        self.assertEqual(self.evaluate(records[:2], sha(records[1]))["signoff"]["independent_verifier"],
                         "REJECTED")

    def test_missing_predecessor_and_stale_signoff_pin_rejected(self):
        records, head = self.signed_records(["APPROVED"] * 4)
        for invalid_records, pin in ((records[1:], head), (records[:-1], head), (records, None)):
            with self.subTest(pin=pin), self.assertRaises(VerificationError):
                self.evaluate(invalid_records, pin)

    def test_conflicting_roster_and_untrusted_anchor_rejected(self):
        records, head = self.signed_records(["APPROVED"] * 4)
        self.trust["roster"][ROLES[1]] = self.trust["roster"][ROLES[0]]
        with self.assertRaises(VerificationError):
            self.evaluate(records, head)
        self.trust["anchor"] = ZERO
        with self.assertRaises(VerificationError):
            self.evaluate()

    def test_report_cannot_assert_independent_administration_even_if_repinned(self):
        self.package["report"]["boundaries"]["cross_host"] = "VERIFIED_CROSS_HOST"
        self.trust["report"] = digest(canonical(self.package))
        with self.assertRaises(VerificationError):
            self.evaluate()

    def test_retention_truncation_rejected_even_if_report_repinned(self):
        self.package["evidence"]["retention"].pop()
        self.trust["report"] = digest(canonical(self.package))
        with self.assertRaises(VerificationError):
            self.evaluate()
