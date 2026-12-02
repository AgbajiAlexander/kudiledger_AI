"""Synthetic record coverage, including independently repinned invalid observations."""

import copy
import unittest
from uuid import uuid4

from tests.admission_crypto import sha
from tests.conversation_execution_records import OWNERS, verify_records
from tests.conversation_exercise_manifest import HOSTS, PROBES
from tests.conversation_identity import VerificationError
from tests.conversation_trust_envelope import digest


class TestExecutionRecords(unittest.TestCase):
    def setUp(self):
        identifier = str(uuid4())
        hosts = {role: str(uuid4()) for role in HOSTS}
        principals = {role: str(uuid4()) for role in set(OWNERS)}
        anchor = {"sources": {"fixture": "source"}, "archive": "ab" * 32,
                  "approvers": {principals["approver"]: "public"}}
        self.report = {"evidence": {"anchor": anchor}}
        self.manifest = {"exercise": identifier, "hosts": hosts, "commit": "ab" * 20,
                         "fingerprints": {"anchor": "12" * 32, "retainer": "13" * 32},
                         "financial": dict.fromkeys(("before", "after"), "34" * 32)}
        fingerprints = dict(source=sha(anchor["sources"]), archive=digest(bytes.fromhex(anchor["archive"])),
                            witness=self.manifest["fingerprints"]["retainer"])
        stages = {str(i): dict(id=str(i), exercise=identifier, audit="56" * 32, result="PASS")
                  for i in range(1, 20)}
        stages["1"]["hosts"] = {
            role: dict(host=hosts[role], principal=principals[role], commit=self.manifest["commit"],
                       anchor=self.manifest["fingerprints"]["anchor"], fingerprint=fingerprints[role], clean=True)
            for role in HOSTS
        }
        ledger = dict(ledger="34" * 32, wal="78" * 32, shm=None, journal=None)
        stages["17"].update(before=ledger, after=ledger.copy())
        probes = {name: dict(id=name, exercise=identifier, role=role, principal=principals[role],
                            audit="77" * 32, result="DENIED")
                  for name, role in zip(PROBES, OWNERS, strict=True)}
        self.bundle = dict(version=1, stages=stages, probes=probes)
        for group in ("stages", "probes"):
            self.manifest[group] = {key: sha(value) for key, value in self.bundle[group].items()}

    def assert_rejected(self, group, record, code, *, repin=True):
        if repin and record in self.bundle[group]:
            self.manifest[group][record] = sha(self.bundle[group][record])
        with self.assertRaisesRegex(VerificationError, code):
            verify_records(self.manifest, self.report, self.bundle)

    def test_all_records_match(self):
        self.assertEqual(verify_records(self.manifest, self.report, self.bundle),
                         {"observation_records": "VERIFIED_AGAINST_MANIFEST", "stages": 19, "probes": 10})

    def test_missing_stage_and_probe(self):
        record = self.bundle["stages"].pop("19")
        self.assert_rejected("stages", "19", "OBSERVATION_MISSING")
        self.bundle["stages"]["19"] = record
        self.bundle["probes"].pop(PROBES[0])
        self.assert_rejected("probes", PROBES[0], "OBSERVATION_MISSING")

    def test_tampering_and_replay(self):
        self.bundle["stages"]["3"]["audit"] = "90" * 32
        self.assert_rejected("stages", "3", "OBSERVATION_DIGEST_MISMATCH", repin=False)
        self.bundle["stages"]["3"] = copy.deepcopy(self.bundle["stages"]["2"])
        self.assert_rejected("stages", "3", "OBSERVATION_CONFLICT")

    def test_conflicting_host_identity_and_stale_anchor(self):
        hosts = self.bundle["stages"]["1"]["hosts"]
        hosts["archive"]["anchor"] = "90" * 32
        self.assert_rejected("stages", "1", "HOST_PREFLIGHT_FAILED")
        hosts["archive"]["anchor"] = hosts["source"]["anchor"]
        hosts["archive"]["principal"] = hosts["source"]["principal"]
        self.assert_rejected("stages", "1", "HOST_PREFLIGHT_FAILED")

    def test_failed_denial_and_wrong_principal(self):
        probe = self.bundle["probes"][PROBES[0]]
        probe["result"] = "ALLOWED"
        self.assert_rejected("probes", PROBES[0], "PROBE_NOT_DENIED")
        probe["result"] = "DENIED"
        probe["principal"] = str(uuid4())
        self.assert_rejected("probes", PROBES[0], "OBSERVATION_CONFLICT")

    def test_financial_sidecar_disappearance_and_ledger_change(self):
        integrity = self.bundle["stages"]["17"]
        integrity["after"]["wal"] = None
        self.assert_rejected("stages", "17", "FINANCIAL_BYTES_CHANGED")
        integrity["after"]["wal"] = integrity["before"]["wal"]
        integrity["after"]["ledger"] = "90" * 32
        self.assert_rejected("stages", "17", "FINANCIAL_BYTES_CHANGED")

    def test_interrupted_stage_cannot_be_passed(self):
        self.bundle["stages"]["15"]["result"] = "ACKNOWLEDGEMENT_PENDING"
        self.assert_rejected("stages", "15", "STAGE_NOT_PASSED")

    def test_repinned_malformed_execution_records(self):
        for group, name, field, malformed, code in (
            ("stages", "2", "audit", (None, [], 12, "bad"), "MANIFEST_INVALID"),
            ("probes", PROBES[0], "audit", (None, {}, False), "MANIFEST_INVALID"),
            ("stages", "1", "hosts", (None, [], "source"), "HOST_PREFLIGHT_FAILED"),
            ("stages", "17", "before", (None, [], "ledger", {"ledger": "34" * 32}), "FINANCIAL_BYTES_CHANGED"),
            ("stages", "17", "after", (None, [], 12), "FINANCIAL_BYTES_CHANGED"),
        ):
            record = self.bundle[group][name]
            original = record.pop(field)
            with self.subTest(group=group, name=name, field=field, missing=True):
                self.assert_rejected(group, name, "STAGE_NOT_PASSED" if name in {"1", "17"} else code)
            for value in malformed:
                with self.subTest(group=group, name=name, field=field, value=value):
                    record[field] = value
                    self.assert_rejected(group, name, code)
            record[field] = original
            self.manifest[group][name] = sha(record)

    def test_repinned_nested_types_and_invalid_principals(self):
        stage = self.bundle["stages"]["1"]
        old = stage["hosts"]["source"]
        for invalid in (None, [], 19, list(old), {**old, "principal": []}, {**old, "principal": "bad"}):
            with self.subTest(host=invalid):
                stage["hosts"]["source"] = invalid
                self.assert_rejected("stages", "1", "HOST_PREFLIGHT_FAILED")
        stage["hosts"]["source"] = old
        self.manifest["stages"]["1"] = sha(stage)
        probe = self.bundle["probes"][PROBES[0]]
        original = probe["principal"]
        for invalid in ([], 17, "bad"):
            with self.subTest(principal=invalid):
                probe["principal"] = invalid
                self.assert_rejected("probes", PROBES[0], "PROBE_NOT_DENIED")
        probe["principal"] = original
        self.manifest["probes"][PROBES[0]] = sha(probe)
        self.bundle["stages"]["17"]["after"]["wal"] = {}
        self.assert_rejected("stages", "17", "MANIFEST_INVALID")

    def test_unexpected_bundle_types(self):
        for value in (None, 1, [], ["version", "stages", "probes"], {"version": True}):
            with self.subTest(value=value), self.assertRaisesRegex(VerificationError, "OBSERVATION_CONFLICT"):
                verify_records(self.manifest, self.report, value)
