"""Disposable-test-only executor. There is no application or CLI apply path."""

import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app.operations.mapping_catchup import _classification, digest, plan_snapshot, state
from app.operations.pilot import backup_database, verify_database


@dataclass(frozen=True)
class TestApproval:
    manifest_sha256: str
    authority: str
    provenance: str
    decision: str


def _apply_mapping(db, entry):
    business, org = entry["business_id"], entry["organization_id"]
    owner, = entry["effective_owner_user_ids"]
    name = db.execute("SELECT name FROM businesses WHERE id=?", (business,)).fetchone()[0]
    db.execute("INSERT INTO organizations(id,name) VALUES (?,?)", (org, name))
    db.execute("INSERT INTO branches(id,organization_id,is_default) VALUES (?,?,1)", (business, org))
    db.execute("INSERT INTO organization_memberships(organization_id,user_id,role) VALUES (?,?,'OWNER')", (org, owner))


def _begin(db):
    db.execute("BEGIN IMMEDIATE")


class SyntheticCatchup:
    def __init__(self):
        self._directory = tempfile.TemporaryDirectory(prefix="kld-catchup-")
        self._root = Path(self._directory.name).resolve()

    @property
    def database(self):
        return self._root / "synthetic.sqlite"

    @property
    def backup(self):
        return self._root / "verified-source.sqlite"

    def close(self):
        self._directory.cleanup()

    def _check_disposable(self):
        for path in (self.database, self.backup):
            if path.exists() and (path.resolve() != path or path.stat().st_nlink != 1):
                raise ValueError("Disposable fixture files must be private standalone paths")

    def plan(self):
        self._check_disposable()
        backup_database(self.database, self.backup)
        return plan_snapshot(self.backup)

    def apply(self, manifest, approval):
        self._check_disposable()
        if plan_snapshot(self.backup) != manifest or verify_database(self.backup)["sha256"] != manifest["snapshot_sha256"]:
            raise ValueError("Manifest or verified backup mismatch")
        expected = TestApproval(manifest["manifest_sha256"], "SYNTHETIC TEST ONLY",
                                "disposable test harness", "approve")
        if type(approval) is not TestApproval or approval != expected:
            raise ValueError("Exact synthetic approval is required")
        if manifest["blockers"] or any(entry["classification"] not in ("eligible", "already_mapped")
                                       for entry in manifest["entries"]):
            raise ValueError("Mapping conflicts require investigation")

        with closing(sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            _begin(db)
            immutable, mappings = state(db)
            current = digest(mappings)
            if immutable != manifest["immutable_state"] or current not in (manifest["pre_mapping"], manifest["post_mapping"]):
                raise ValueError("Approved database state is stale or conflicting")
            entries, blockers = _classification(db)
            if blockers or any(entry["classification"] not in ("eligible", "already_mapped") for entry in entries):
                raise ValueError("Mapping conflicts require investigation")
            changes = manifest["changes"] if current != manifest["post_mapping"] else []
            for entry in changes:
                _apply_mapping(db, entry)
            after, mappings = state(db)
            entries, blockers = _classification(db)
            if (after != immutable or digest(mappings) != manifest["post_mapping"] or blockers
                    or any(entry["classification"] != "already_mapped" for entry in entries)):
                raise ValueError("Reconciliation failed; rollback required")
        return {"manifest_sha256": manifest["manifest_sha256"], "schema_versions": manifest["schema_versions"],
                "proposed": len(manifest["changes"]), "approved": len(manifest["changes"]), "rejected": 0,
                "applied": len(changes), "noop": not changes, "financial_and_other_rows_unchanged": True,
                "approval_authority": expected.authority, "approval_provenance": expected.provenance}
