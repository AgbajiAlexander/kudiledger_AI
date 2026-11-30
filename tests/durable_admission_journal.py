"""Disposable signed-admission decision journal and separate checkpoint fixture."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from app.operations.mapping_catchup import fingerprint
from app.operations.migration_reconciliation import _metrics, _open_snapshot
from app.operations.tenant_readiness import verify_tenant_readiness
from tests.admission_crypto import canonical, sha
from tests.checkpoint_custody import CustodyAuthority, CustodyRejected, request_auth


VERSION = 1
GENESIS = "0" * 64
EDGES = {
    None: {"PREPARED"},
    "PREPARED": {"CONSUMED"},
    "CONSUMED": {"RESTORING"},
    "RESTORING": {"PUBLISHED", "FAILED", "OUTCOME_UNKNOWN"},
    "PUBLISHED": {"ADMITTED", "FAILED", "OUTCOME_UNKNOWN"},
}
BINDINGS = ("operation", "scope", "target_id", "backup_sha256", "frozen_sha256", "artifact_sha256",
            "fence_sha256", "revision", "epoch", "versions", "readiness_sha256", "reconciliation_sha256")
JOURNAL_SCHEMA = """
PRAGMA user_version=1;
CREATE TABLE identity (id TEXT PRIMARY KEY NOT NULL) STRICT;
CREATE TABLE cases (
    case_id TEXT PRIMARY KEY NOT NULL,
    approval_id TEXT NOT NULL UNIQUE,
    operation_id TEXT NOT NULL UNIQUE,
    evidence TEXT NOT NULL CHECK(json_valid(evidence))
) STRICT;
CREATE TABLE events (
    sequence INTEGER PRIMARY KEY CHECK(sequence > 0),
    case_id TEXT NOT NULL REFERENCES cases(case_id),
    state TEXT NOT NULL CHECK(state IN
        ('PREPARED','CONSUMED','RESTORING','PUBLISHED','ADMITTED','FAILED','OUTCOME_UNKNOWN')),
    recorded_at INTEGER NOT NULL CHECK(recorded_at > 0),
    outcome TEXT,
    publication TEXT CHECK(publication IS NULL OR length(publication)=64),
    previous TEXT NOT NULL CHECK(length(previous)=64),
    digest TEXT NOT NULL UNIQUE CHECK(length(digest)=64),
    UNIQUE(case_id,state)
) STRICT;
"""


class TrustRejected(ValueError):
    pass


@contextmanager
def _connect(path, *, readonly=False):
    mode = "ro" if readonly else "rw"
    with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True, timeout=5)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA recursive_triggers=ON")
        yield db


def _hex(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _event_digest(journal_id, evidence, event):
    return sha([VERSION, journal_id, evidence, event])


def _validate_history(journal_id, cases, events, *, pending=None):
    seen, previous = {}, GENESIS
    for sequence, item in enumerate(events, 1):
        number, case_id, state, recorded_at, outcome, publication, prior, digest = item
        if number != sequence or prior != previous or case_id not in cases:
            raise TrustRejected("journal_chain_invalid")
        if digest != _event_digest(journal_id, cases[case_id], item[:-1]):
            raise TrustRejected("journal_chain_invalid")
        last_state, last_publication, last_time = seen.get(case_id, (None, None, 0))
        if state not in EDGES.get(last_state, ()) or recorded_at < last_time:
            raise TrustRejected("illegal_transition")
        if state == "PUBLISHED":
            if not _hex(publication):
                raise TrustRejected("publication_proof_required")
        elif publication != last_publication:
            raise TrustRejected("publication_proof_mismatch")
        expected_outcomes = {"FAILED": {"restore_failed" if last_state == "RESTORING" else "admission_failed"},
                             "OUTCOME_UNKNOWN": {"interrupted"}}
        if outcome not in expected_outcomes.get(state, {None}):
            raise TrustRejected("invalid_outcome")
        seen[case_id] = state, publication, recorded_at
        previous = digest
    if seen.keys() != cases.keys() - {pending}:
        raise TrustRejected("journal_chain_invalid")
    return [journal_id, VERSION, len(events), previous], seen


class DecisionRegistry:
    """Two durable test files. The checkpoint represents independently trusted custody."""

    @classmethod
    def _initialize(cls, root):
        root = root.resolve(strict=True)
        journal_id = str(uuid4())
        custody = CustodyAuthority._initialize(root, journal_id)
        result = cls(root, journal_id, custody)
        with result.journal.open("xb"):
            pass
        with _connect(result.journal) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript(JOURNAL_SCHEMA)
            db.execute("INSERT INTO identity VALUES (?)", (journal_id,))
            for table in ("identity", "cases", "events"):
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER {table}_no_{verb} BEFORE {verb} ON {table}
                                   BEGIN SELECT RAISE(ABORT, 'Append only'); END""")
        return result

    def __init__(self, root, journal_id, custody):
        self.root = Path(root).resolve(strict=True)
        self.journal = self.root / "decisions.sqlite"
        self.custody = custody
        self.anchor = custody.database
        self.journal_id = journal_id

    def _paths(self):
        for path in (self.journal, self.anchor):
            if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_nlink != 1:
                raise TrustRejected("checkpoint_or_journal_unavailable")

    def _history(self, db, *, pending=None):
        if (db.execute("PRAGMA user_version").fetchone() != (VERSION,)
                or db.execute("SELECT id FROM identity").fetchall() != [(self.journal_id,)]):
            raise TrustRejected("journal_identity_mismatch")
        cases = {case_id: [case_id, approval, operation, json.loads(evidence)]
                 for case_id, approval, operation, evidence in db.execute(
                     "SELECT case_id, approval_id, operation_id, evidence FROM cases")}
        events = [list(row) for row in db.execute("SELECT * FROM events ORDER BY sequence")]
        head, states = _validate_history(self.journal_id, cases, events, pending=pending)
        return cases, events, head, states

    def _trusted_head(self):
        try:
            _, witness, _ = self.custody.history()
        except CustodyRejected as error:
            raise TrustRejected("checkpoint_mismatch") from error
        return [self.custody.trust.journal_id, VERSION, *witness[:2]]

    @contextmanager
    def _change(self):
        try:
            self._paths()
            with _connect(self.journal) as db:
                db.execute("BEGIN IMMEDIATE")
                *_, head, _ = self._history(db)
                if head != self._trusted_head():
                    raise TrustRejected("checkpoint_mismatch")
                yield db
                cases, events, new_head, _ = self._history(db)
                suffix = events[head[2]:]
                case = cases[suffix[0][1]]
                mac = request_auth(self.root, head, new_head, case, suffix)
                self.custody.advance(head, new_head, case, suffix, request_mac=mac)
                # The authority commits before this local transaction. Any gap stays frozen.
        except CustodyRejected as error:
            raise TrustRejected(str(error)) from None
        except (OSError, sqlite3.Error, ValueError) as error:
            if isinstance(error, TrustRejected):
                raise
            raise TrustRejected("decision_storage_unavailable") from None

    def _append(self, db, case_id, state, now, *, outcome=None, publication=None):
        cases, _, head, history = self._history(db, pending=case_id if state == "PREPARED" else None)
        if case_id not in cases:
            raise TrustRejected("unknown_case")
        old, prior_publication, _ = history.get(case_id, (None, None, 0))
        if state not in EDGES.get(old, ()):
            raise TrustRejected("illegal_transition")
        if publication is None:
            publication = prior_publication
        row = [head[2] + 1, case_id, state, now, outcome, publication, head[3]]
        db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                   (*row, _event_digest(self.journal_id, cases[case_id], row)))

    def _reserve_verified(self, claims, wire_digest, approver_digest, now, *, operation_id=None):
        """Private storage boundary. SignedAdmission performs the cryptographic verification."""
        case_id, approval_id = claims["case_id"], claims["approval_id"]
        operation_id = operation_id or str(uuid4())
        evidence = {field: claims[field] for field in BINDINGS}
        evidence.update(evidence_sha256=wire_digest, approval_set_sha256=approver_digest)
        with self._change() as db:
            if db.execute("SELECT 1 FROM cases WHERE case_id=? OR approval_id=? OR operation_id=?",
                          (case_id, approval_id, operation_id)).fetchone():
                raise TrustRejected("replayed_decision")
            db.execute("INSERT INTO cases VALUES (?,?,?,?)",
                       (case_id, approval_id, operation_id, canonical(evidence).decode("ascii")))
            self._append(db, case_id, "PREPARED", now)
            self._append(db, case_id, "CONSUMED", now)
        return operation_id

    def _transition(self, case_id, state, now, **evidence):
        with self._change() as db:
            self._append(db, case_id, state, now, **evidence)

    def export(self):
        """Read-only export of opaque references and commitments, anchored independently."""
        try:
            self._paths()
            with _connect(self.journal, readonly=True) as db:
                db.execute("BEGIN")
                cases, events, head, _ = self._history(db)
                if head != self._trusted_head():
                    raise TrustRejected("checkpoint_mismatch")
            return {"journal_id": self.journal_id, "version": VERSION, "event_range": [1 if events else 0, len(events)],
                    "checkpoint": head, "verification": "verified", "cases": cases, "events": events}
        except (OSError, sqlite3.Error, ValueError) as error:
            if isinstance(error, TrustRejected):
                raise
            raise TrustRejected("decision_storage_unavailable") from None

    def inspect(self, case_id, lab, manifest):
        """Classify observations only; this method cannot issue an adapter or mutate data."""
        report = self.export()
        case = report["cases"].get(case_id)
        if case is None:
            return "no_operation_started"
        evidence = case[3]
        history = [row for row in report["events"] if row[1] == case_id]
        _, _, state, _, _, publication, _, _ = history[-1]
        try:
            lab._owned(lab.backup, "backup.sqlite")
            lab._owned(lab.frozen, "frozen.sqlite")
            lab._owned(lab.destination, "restored.sqlite")
            if (fingerprint(lab.backup) != evidence["backup_sha256"]
                    or fingerprint(lab.frozen) != evidence["frozen_sha256"]
                    or manifest.sha256 != evidence["fence_sha256"]
                    or sha(verify_tenant_readiness(lab.backup)) != evidence["readiness_sha256"]
                    or sha(reconciliation_binding(evidence, lab)) != evidence["reconciliation_sha256"]):
                return "conflicting_evidence"
            present = lab.destination.exists()
            matches = present and publication is not None and fingerprint(lab.destination) == publication
        except (OSError, ValueError, sqlite3.Error):
            return "conflicting_evidence"
        if publication is not None and not matches:
            return "conflicting_evidence"
        if publication is None and present:
            return "publication_possible_investigate" if state in {"RESTORING", "OUTCOME_UNKNOWN"} else "conflicting_evidence"
        if state == "RESTORING" and any(lab.root.glob(".kudiledger-*.sqlite")):
            return "staged_database_investigate"
        return {"PREPARED": "no_operation_started", "CONSUMED": "consumed_not_started",
                "RESTORING": "interrupted_restore", "PUBLISHED": "published_without_admission",
                "ADMITTED": "historically_admitted", "FAILED": "confirmed_failed",
                "OUTCOME_UNKNOWN": "unknown_investigate"}[state]


def verify_export(report, trusted_checkpoint):
    """Recompute an exported history against a checkpoint received through separate custody."""
    head, _ = _validate_history(trusted_checkpoint[0], report["cases"], report["events"])
    if (head != trusted_checkpoint or report["checkpoint"] != head or report["journal_id"] != head[0]
            or report["version"] != VERSION or report["event_range"] != [1 if head[2] else 0, head[2]]):
        raise TrustRejected("checkpoint_mismatch")
    return True


def reconciliation_binding(claims, lab):
    """Bind the preflight projections. Slice 3 verifies the evidence independently."""
    with closing(_open_snapshot(lab.backup)) as backup, closing(_open_snapshot(lab.frozen)) as frozen:
        return {"procedure": "frozen-whole-row-and-recovery-v1", "backup_sha256": claims["backup_sha256"],
                "frozen_sha256": claims["frozen_sha256"], "backup_metrics": _metrics(backup),
                "frozen_metrics": _metrics(frozen)}
