"""Central permission service (role-based access control).

Every protected operation in the backend asks this module one question:
``has(user, "resource:action")``. Nothing else decides what a role may do, so
the rules live in one place and the browser is never trusted with them (the
frontend receives the resulting list only to hide what the server would
refuse anyway).

Roles, lowest to highest. Each role includes everything the one before it has:

    user     asks questions, opens dashboards; uploads, edits and exports their own data
    admin    + runs the workspace: people (users only), projects, every dataset,
               the admin console, integrations and system status
    manager  + full control: manages admins and other managers, roles and
               per-person permission overrides

Role names are the ones stored by the Better Auth service (``auth-service/``),
which is the source of truth for *who has which role*. This module is the
source of truth for *what a role may do in the application*.

Adding a role later: add it to ``ROLE_RANK`` and ``_ROLE_GRANTS`` here and to
``ROLES`` / ``roles`` in ``auth-service/src`` (``tests/test_permissions.py``
fails when the two lists differ).

Per-person overrides: a manager can grant or deny single permissions for
one account (stored on the ``app_users`` record as ``perm_grants`` /
``perm_denies``). A deny always wins. Permissions in ``ROLE_ONLY`` can never be
granted this way, so an override cannot be used to escalate to manager.
"""

from fastapi import HTTPException, Request

# resource -> {action: what it allows}. The catalogue shown in Admin -> Roles.
CATALOGUE = {
    "chat": {
        "create": "Ask the chatbot questions (guarded, read-only queries)",
    },
    "conversations": {
        "create": "Start conversations",
        "read": "Open their own conversations",
        "update": "Rename their own conversations",
        "delete": "Delete their own conversations",
    },
    "artifacts": {
        "read": "Open their own saved charts, maps and queries",
        "update": "Rename their own artifacts",
        "delete": "Delete their own artifacts",
    },
    "datasets": {
        "read": "See and query datasets shared with them",
        "create": "Upload data cards (CSV, Excel, JSON)",
        "update": "Edit and replace their own datasets",
        "delete": "Delete their own datasets",
        "share": "Share their own datasets with everyone",
        "curate": "Edit, replace or remove datasets that are shared or in a project",
        "manage": "Full control of every dataset, private uploads included",
    },
    "projects": {
        "read": "See projects they are a member of",
        "create": "Create projects",
        "update": "Rename projects, switch them on or off, set members",
        "delete": "Delete projects",
        "manage": "Assign datasets to projects",
    },
    "analytics": {
        "read": "Dashboards, analytics lab, insights, geo and opportunities",
    },
    "exports": {
        "create": "Export data and reports",
    },
    "api_keys": {
        "manage": "Create and revoke personal API keys",
    },
    "monitors": {
        "manage": "Create, run and delete KPI monitors",
    },
    "feedback": {
        "create": "Rate answers",
        "read": "Read the workspace feedback summary",
    },
    "users": {
        "read": "See the list of people and their activity",
        "create": "Invite people",
        "update": "Change a person's role (below admin) and plan",
        "suspend": "Suspend and reactivate accounts",
        "reset": "Issue password links and reset multi-factor sign-in",
    },
    "invitations": {
        "read": "See invite links and their status",
        "create": "Create invite links",
        "delete": "Revoke invite links",
    },
    "sessions": {
        "manage": "Sign other people out of all their devices",
    },
    "roles": {
        "read": "See the role and permission matrix",
        "manage": "Assign the admin and manager roles; change admins and managers",
    },
    "permissions": {
        "manage": "Grant or deny single permissions for one person",
    },
    "admin_analytics": {
        "read": "Workspace usage, sign-in and processing analytics",
        "export": "Export workspace analytics",
    },
    "audit_logs": {
        "read": "Search the audit log",
        "export": "Export the audit log",
    },
    "integrations": {
        "read": "See integration status",
        "manage": "Use the agent connections playground",
    },
    "agents": {
        "read": "See the agent map",
    },
    "system": {
        "read": "Service health, configuration status and live metrics",
        "manage": "Change workspace-wide settings",
    },
    "usage": {
        "unlimited": "Not subject to plan limits",
    },
}

ALL_PERMISSIONS = frozenset(f"{resource}:{action}" for resource, actions in CATALOGUE.items() for action in actions)

ROLE_RANK = {"user": 10, "admin": 20, "manager": 30}
ROLES = tuple(sorted(ROLE_RANK, key=ROLE_RANK.get))
DEFAULT_ROLE = "user"
# Roles of the earlier five-role model. Stored values are migrated at start;
# this keeps a not-yet-migrated record working in the meantime.
LEGACY_ROLES = {"viewer": "user", "analyst": "user", "data_manager": "admin", "super_admin": "manager"}

ROLE_LABELS = {
    "user": "User",
    "admin": "Admin",
    "manager": "Manager",
}
ROLE_DESCRIPTIONS = {
    "user": "Asks questions and opens dashboards; uploads, edits and exports their own data.",
    "admin": "Runs the workspace: people, projects, every dataset, the admin console and integrations.",
    "manager": "Full access, including admins and managers, roles and permission overrides.",
}

# What each role adds on top of the role below it.
_ROLE_GRANTS = {
    "user": {
        "chat:create",
        "conversations:create", "conversations:read", "conversations:update", "conversations:delete",
        "artifacts:read", "artifacts:update", "artifacts:delete",
        "datasets:read", "projects:read", "analytics:read", "feedback:create",
        "datasets:create", "datasets:update", "datasets:delete", "datasets:share",
        "exports:create", "api_keys:manage", "monitors:manage",
    },
    "admin": {
        "datasets:curate",
        "projects:create", "projects:update", "projects:delete", "projects:manage",
        "users:read", "invitations:read", "roles:read", "feedback:read",
        "admin_analytics:read", "audit_logs:read",
        "datasets:manage",
        "users:create", "users:update", "users:suspend", "users:reset",
        "invitations:create", "invitations:delete", "sessions:manage",
        "admin_analytics:export", "audit_logs:export",
        "integrations:read", "integrations:manage", "agents:read",
        "system:read", "usage:unlimited",
    },
    "manager": {
        "roles:manage", "permissions:manage", "system:manage",
    },
}

# Never available through a per-person override: only the role carries them.
ROLE_ONLY = frozenset({"roles:manage", "permissions:manage", "system:manage"})
# From this rank up an account is an administrator: only someone holding
# ``roles:manage`` may create, change, suspend or reset it.
PRIVILEGED_RANK = ROLE_RANK["admin"]


def _build():
    out, running = {}, set()
    for role in ROLES:
        running |= _ROLE_GRANTS[role]
        out[role] = frozenset(running)
    return out


ROLE_PERMISSIONS = _build()

_unknown = set().union(*_ROLE_GRANTS.values()) - ALL_PERMISSIONS
if _unknown:  # a typo here would silently grant nothing; fail at import instead
    raise RuntimeError(f"Unknown permissions in role grants: {sorted(_unknown)}")


def normalize_role(role):
    """A known role name. Unknown or missing values get the least access, not the default."""

    role = LEGACY_ROLES.get(role, role)
    return role if role in ROLE_RANK else "user"


def rank(role):
    return ROLE_RANK[normalize_role(role)]


def is_privileged(role):
    return rank(role) >= PRIVILEGED_RANK


def clean_overrides(values, grantable_only=False):
    """Known permission names only, sorted and unique."""

    out = {str(value) for value in (values or []) if str(value) in ALL_PERMISSIONS}
    if grantable_only:
        out -= ROLE_ONLY
    return sorted(out)


def effective(role, grants=(), denies=()):
    """The permissions of one account: its role, plus grants, minus denies."""

    allowed = set(ROLE_PERMISSIONS[normalize_role(role)])
    allowed |= set(clean_overrides(grants, grantable_only=True))
    allowed -= set(clean_overrides(denies))
    return frozenset(allowed)


def permissions_of(user):
    """The permission set of a resolved user (session or API key)."""

    if not user:
        return frozenset()
    cached = user.get("permissions")
    if cached is not None:
        return frozenset(cached)
    return effective(user.get("role"), user.get("perm_grants"), user.get("perm_denies"))


def has(user, permission):
    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")
    return permission in permissions_of(user)


def has_any(user, *permissions):
    return any(has(user, permission) for permission in permissions)


def forbidden(message="You don't have permission to do that."):
    return HTTPException(status_code=403, detail={"code": "forbidden", "message": message})


def check(user, permission, message=None):
    """Raise 403 unless ``user`` holds ``permission``. Returns the user."""

    if not has(user, permission):
        _log_denied(user, permission)
        raise forbidden(message or "You don't have permission to do that.")
    return user


def _log_denied(user, permission):
    try:  # local import: audit imports nothing from here, but keep this module dependency-free
        from backend import audit

        audit.record(user, "access.denied", resource_type="permission", target=permission,
                     outcome="denied", category="security")
    except Exception:  # noqa: BLE001 - logging must never turn a 403 into a 500
        pass


def require(permission, session_only=False, message=None):
    """FastAPI dependency: a signed-in user holding ``permission``.

    ``session_only=True`` refuses personal API keys (account, people and
    system administration can only be done from a browser session).
    """

    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")

    def dependency(request: Request):
        from backend import auth  # local import: auth imports this module

        user = auth.require_session_user(request) if session_only else auth.require_user(request)
        return check(user, permission, message)

    return dependency


# --------------------------------------------------
# Rules about changing other accounts
# --------------------------------------------------

def assignable_roles(actor):
    """Roles ``actor`` may give to someone else."""

    if not has(actor, "users:update"):
        return []
    if has(actor, "roles:manage"):
        return list(ROLES)
    return [role for role in ROLES if not is_privileged(role)]


def can_administer(actor, target_role):
    """May ``actor`` change, suspend or reset an account that has ``target_role``?

    Administrators are only managed by someone holding ``roles:manage``.
    """

    return not is_privileged(target_role) or has(actor, "roles:manage")


def check_role_change(actor, target_role, new_role):
    """403/400 unless ``actor`` may move an account from ``target_role`` to ``new_role``."""

    if new_role not in ROLE_RANK:
        raise HTTPException(status_code=400, detail={"code": "invalid_role", "message": "Unknown role."})
    check(actor, "users:update")
    if not can_administer(actor, target_role):
        raise forbidden("Only a manager can change an admin's or a manager's account.")
    if new_role not in assignable_roles(actor):
        raise forbidden("Only a manager can assign the admin and manager roles.")


def matrix():
    """Roles x permissions, for the admin console."""

    return {
        "roles": [{"id": role, "label": ROLE_LABELS[role], "description": ROLE_DESCRIPTIONS[role],
                   "rank": ROLE_RANK[role], "permissions": sorted(ROLE_PERMISSIONS[role])} for role in ROLES],
        "resources": [{"id": resource,
                       "actions": [{"id": action, "permission": f"{resource}:{action}", "description": text,
                                    "role_only": f"{resource}:{action}" in ROLE_ONLY}
                                   for action, text in actions.items()]}
                      for resource, actions in CATALOGUE.items()],
        "default_role": DEFAULT_ROLE,
    }
