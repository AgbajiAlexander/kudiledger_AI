"""Read-only planning for synthetic v2/v3 mapping catch-up."""

import hashlib
import json
from contextlib import closing
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.operations.migration_reconciliation import _open_snapshot, _row_digest, _schema
from app.operations.tenant_readiness import CHECKS, _known_schema


MAPPING_TABLES = ("organizations", "branches", "organization_memberships")


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def fingerprint(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def state(db):
    schema = _schema(db)
    immutable = {name: _row_digest(db, name).hex() for name, row in schema.items()
                 if row[0] == "table" and name not in MAPPING_TABLES}
    mappings = {table: sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                for table in MAPPING_TABLES}
    return digest([schema, immutable]), mappings


def _classification(db):
    businesses = dict(db.execute("SELECT id, name FROM businesses"))
    organizations = {row[0] for row in db.execute("SELECT id FROM organizations")}
    mapped = dict(db.execute("SELECT id, organization_id FROM branches"))
    issues = {name: db.execute(query).fetchone()[0] for name, query in CHECKS.items()}
    issues["foreign_key_violations"] = len(db.execute("PRAGMA foreign_key_check").fetchall())
    issues["integrity_errors"] = int(db.execute("PRAGMA integrity_check").fetchall() != [("ok",)])
    for table, key in (("memberships", "business_id"), ("organization_memberships", "organization_id")):
        issues[f"duplicate_{table}"] = db.execute(f"""SELECT count(*) FROM (
            SELECT 1 FROM {table} GROUP BY {key}, user_id HAVING count(*) > 1)""").fetchone()[0]
    blockers = sorted(name for name, count in issues.items() if count and name != "unmapped_businesses")
    entries = []
    for business_id in sorted(businesses):
        owners = [row[0] for row in db.execute(
            """SELECT m.user_id FROM memberships m JOIN users u ON u.id=m.user_id
               WHERE m.business_id=? AND m.role='OWNER' ORDER BY m.user_id""", (business_id,),
        )]
        entry = {"business_id": business_id, "effective_owner_user_ids": owners, "conflicts": []}
        if business_id in mapped:
            org = mapped[business_id]
            entry["staff_assignments"] = db.execute(
                "SELECT count(*) FROM branch_assignments WHERE branch_id=?", (business_id,),
            ).fetchone()[0]
            # A non-default branch correctly has no legacy OWNER. Verify the organization through its default.
            default = db.execute("SELECT id FROM branches WHERE organization_id=? AND is_default=1", (org,)).fetchall()
            if len(default) != 1:
                entry.update(classification="structurally_invalid", conflicts=["invalid_default_branch"])
            else:
                legacy = {row[0] for row in db.execute(
                    "SELECT user_id FROM memberships WHERE business_id=? AND role='OWNER'", (default[0][0],),
                )}
                current = {row[0] for row in db.execute(
                    "SELECT user_id FROM organization_memberships WHERE organization_id=? AND role='OWNER'", (org,),
                )}
                entry["effective_owner_user_ids"] = sorted(legacy & current)
                if not legacy or legacy != current or (business_id != default[0][0] and owners):
                    entry.update(classification="ambiguous", conflicts=["effective_owner_drift"])
                else:
                    entry.update(classification="already_mapped", organization_id=org, default_branch_id=default[0][0])
        else:
            org = str(uuid5(NAMESPACE_URL, f"kudiledger:legacy-organization:{business_id}"))
            if business_id in organizations or org in organizations or org in businesses:
                entry.update(classification="structurally_invalid", conflicts=["organization_identity_conflict"])
            elif len(owners) != 1:
                entry.update(classification="ambiguous", conflicts=["legacy_owner_not_unique"])
            else:
                entry.update(classification="eligible", organization_id=org, default_branch_id=business_id,
                             evidence="unique_legacy_owner_grant")
        entries.append(entry)
    return entries, blockers


def plan_snapshot(snapshot):
    source = fingerprint(snapshot)
    with closing(_open_snapshot(snapshot)) as db:
        schema = _schema(db)
        try:
            known = _known_schema(db) and {"businesses", "memberships", "users"} <= schema.keys()
        except PermissionError:
            known = False
        versions = [row[0] for row in db.execute(
            "SELECT version FROM kudiledger_schema_versions ORDER BY version"
        )] if known else []
        manifest = {"manifest_version": 1, "snapshot_sha256": source, "schema_versions": versions}
        if versions not in ([1, 2], [1, 2, 3]):
            entries = [{"business_id": row[0], "classification": "unsupported_schema"}
                       for row in db.execute("SELECT id FROM businesses ORDER BY id")] if "businesses" in schema else []
            manifest.update(entries=entries, changes=[], blockers=["unsupported_or_partial_schema"])
        else:
            entries, blockers = _classification(db)
            immutable, mappings = state(db)
            changes = [row for row in entries if row["classification"] == "eligible"]
            post = {table: list(rows) for table, rows in mappings.items()}
            for change in changes:
                business, org = change["business_id"], change["organization_id"]
                owner, = change["effective_owner_user_ids"]
                name = db.execute("SELECT name FROM businesses WHERE id=?", (business,)).fetchone()[0]
                post["organizations"].append((org, name))
                post["branches"].append((business, org, 1))
                post["organization_memberships"].append((org, owner, "OWNER"))
            manifest.update(entries=entries, changes=changes, blockers=blockers,
                            immutable_state=immutable, pre_mapping=digest(mappings),
                            post_mapping=digest({table: sorted(rows) for table, rows in post.items()}))
    if fingerprint(snapshot) != source:
        raise ValueError("Snapshot changed during planning")
    manifest["manifest_sha256"] = digest(manifest)
    return manifest
