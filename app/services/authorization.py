"""Live tenant policy. Staff capabilities have no operational API entry point yet."""

import hashlib
import time
from enum import Enum


class LegacyScope(Enum):
    COMPATIBILITY = "compatibility"
    MAPPED_ONLY = "mapped_only"


ROLE_PERMISSIONS = {
    "OWNER": frozenset({"discover", "read", "report", "export", "record", "correct", "manage"}),
    "MANAGER": frozenset({"discover", "read", "report", "record"}),
    "CASHIER": frozenset({"discover", "read", "record"}),
    "ACCOUNTANT": frozenset({"discover", "read", "report", "export"}),
}


def active_user(db, token):
    if not isinstance(token, str) or not token or len(token) > 256:
        raise PermissionError("Authentication required")
    row = db.execute(
        """SELECT s.user_id FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ? AND s.expires_at > ?""",
        (hashlib.sha256(token.encode("utf-8")).hexdigest(), int(time.time())),
    ).fetchone()
    if row is None:
        raise PermissionError("Authentication required")
    return row["user_id"]


def has_scope_schema(db):
    names = {row[0] for row in db.execute(
        """SELECT name FROM sqlite_schema WHERE type = 'table' AND name IN
           ('kudiledger_schema_versions', 'organizations', 'branches',
            'organization_memberships', 'branch_assignments')"""
    )}
    if not names:
        return False
    if len(names) != 5 or not db.execute(
        "SELECT 1 FROM kudiledger_schema_versions WHERE version = 1"
    ).fetchone():
        raise PermissionError("Tenant scope unavailable")
    return True


def recognized_scope_versions(db):
    """Return the exact supported tenant migration sequence, if present."""
    if not has_scope_schema(db):
        return ()
    versions = tuple(row[0] for row in db.execute("SELECT version FROM kudiledger_schema_versions ORDER BY version"))
    required = {
        (1,): set(),
        (1, 2): {"staff_invitations", "staff_invitation_branches", "staff_invitation_audit"},
        (1, 2, 3): {"staff_invitations", "staff_invitation_branches", "staff_invitation_audit", "staff_permission_audit"},
    }.get(versions)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    return versions if required is not None and required <= tables else ()


def legacy_owner(db, user_id, branch_id, *, scope):
    row = db.execute(
        "SELECT role, user_id FROM memberships WHERE user_id = ? AND business_id = ? AND role = 'OWNER'",
        (user_id, branch_id),
    ).fetchone()
    if row is None:
        raise PermissionError("Access denied for this business")
    if has_scope_schema(db):
        mapping = db.execute(
            "SELECT organization_id, is_default FROM branches WHERE id = ?", (branch_id,),
        ).fetchone()
        if mapping is not None:
            if not mapping["is_default"]:
                raise PermissionError("Access denied for this business")
            require_branch_permission(db, user_id, mapping["organization_id"], branch_id, "manage")
            return row
    if scope is LegacyScope.COMPATIBILITY:
        return row
    raise PermissionError("Access denied for this business")


def owned_organizations(db, user_id, organization_id=None):
    if not has_scope_schema(db):
        return []
    return db.execute(
        """SELECT o.id, o.name FROM organizations o
           JOIN organization_memberships m ON m.organization_id = o.id
           JOIN branches b ON b.organization_id = o.id AND b.is_default = 1
           JOIN memberships legacy ON legacy.business_id = b.id AND legacy.user_id = m.user_id
           WHERE m.user_id = ? AND m.role = 'OWNER' AND legacy.role = 'OWNER'
                 AND (? IS NULL OR o.id = ?)
           ORDER BY o.name, o.id""", (user_id, organization_id, organization_id),
    ).fetchall()


def organization_owner(db, user_id, organization_id):
    if not organization_id or not owned_organizations(db, user_id, organization_id):
        raise PermissionError("Access denied for this organization")


def branch_role(db, user_id, organization_id, branch_id):
    if not has_scope_schema(db):
        raise PermissionError("Access denied for this branch")
    row = db.execute(
        """SELECT CASE WHEN m.role = 'OWNER' AND EXISTS (
                            SELECT 1 FROM branches default_branch JOIN memberships legacy
                              ON legacy.business_id = default_branch.id
                            WHERE default_branch.organization_id = b.organization_id
                              AND default_branch.is_default = 1 AND legacy.user_id = m.user_id
                              AND legacy.role = 'OWNER'
                        ) THEN 'OWNER'
                        WHEN m.role = 'MEMBER' AND a.role IN ('MANAGER', 'CASHIER', 'ACCOUNTANT')
                             THEN a.role END AS role
           FROM branches b
           JOIN organizations o ON o.id = b.organization_id
           JOIN businesses ledger ON ledger.id = b.id
           JOIN organization_memberships m ON m.organization_id = b.organization_id AND m.user_id = ?
           LEFT JOIN branch_assignments a ON a.organization_id = b.organization_id
                 AND a.branch_id = b.id AND a.user_id = m.user_id
           WHERE b.organization_id = ? AND b.id = ?""",
        (user_id, organization_id, branch_id),
    ).fetchone()
    if row is None or row["role"] not in ROLE_PERMISSIONS:
        raise PermissionError("Access denied for this branch")
    return row["role"]


def require_branch_permission(db, user_id, organization_id, branch_id, permission):
    role = branch_role(db, user_id, organization_id, branch_id)
    if permission not in ROLE_PERMISSIONS[role]:
        raise PermissionError("Access denied for this branch")
    return role
