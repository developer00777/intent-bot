"""Who is calling: the signed-in person, or the owner of a personal API key.

Sign-in, passwords, sessions, email verification and Google sign-in are
handled entirely by the Better Auth service
(``auth-service/``). This module never sees a password and stores none:

* Browser requests carry the Better Auth session cookie. ``backend.better_auth``
  asks the auth service who it belongs to and mirrors that account into
  ``app_users`` (email as ``username``) so plans, usage, API keys,
  conversations and datasets have a stable owner key.
* Scripts and other agents send ``Authorization: Bearer qc-...``, a personal
  API key created in Settings. Only the SHA-256 of a key is stored.

Every resolved user carries ``role`` and ``permissions`` (see
``backend.permissions``); routes ask for a permission, never for a role name.
"""

import hashlib
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import audit, better_auth, permissions
from backend.db import db

# Mirror of the Better Auth accounts: plan, usage owner key, permission overrides.
users = db["app_users"]
api_keys = db["app_api_keys"]

# Provider-neutral session endpoints used by the frontend. /api/auth/* itself
# is served by the auth service (the frontend proxies it there).
session_router = APIRouter(prefix="/api/session", tags=["auth"])

API_KEY_PREFIX = "qc-"


def ensure_indexes():
    users.create_index("username", unique=True)
    api_keys.create_index("key_hash", unique=True)
    api_keys.create_index([("username", 1), ("created_at", -1)])
    migrate_roles()


def migrate_roles():
    """Rename roles from the three-role model. Safe to run on every start."""

    moved = 0
    for old, new in permissions.LEGACY_ROLES.items():
        moved += users.update_many({"role": old}, {"$set": {"role": new}}).modified_count
    return moved


def record_event(action, actor, request=None, details=None, outcome="success"):
    """Security event about the actor's own account (API keys, password changes)."""

    name = actor.get("username") if isinstance(actor, dict) else actor
    audit.record(actor, action, target=name, details=details, outcome=outcome)


def revoke_api_keys(username):
    """Revoke every active API key of a user (after a password change, reset or suspension)."""

    result = api_keys.update_many({"username": username, "revoked_at": None},
                                  {"$set": {"revoked_at": datetime.now(timezone.utc)}})
    return result.modified_count


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


user_from_record = better_auth.build_user


def resolve_api_key(key):
    """Return the user for a personal API key (Settings -> API keys), or None."""

    if not key or not key.startswith(API_KEY_PREFIX):
        return None

    record = api_keys.find_one({"key_hash": _token_hash(key), "revoked_at": None})
    if not record:
        return None

    user = users.find_one({"username": record["username"], "disabled": {"$ne": True}})
    if not user:
        return None

    api_keys.update_one({"_id": record["_id"]}, {"$set": {"last_used_at": datetime.now(timezone.utc)}})
    return user_from_record(user, "api_key")


def _unauthenticated():
    return HTTPException(
        status_code=401,
        detail={"code": "unauthenticated", "message": "Your session has expired. Please sign in again."},
    )


def require_session_user(request: Request):
    """Browser session only: account changes cannot be made with an API key."""

    user = better_auth.resolve(request, users)
    if user is None:
        raise _unauthenticated()
    return user


def require_user(request: Request):
    """FastAPI dependency protecting every non-public endpoint.

    Accepts the session cookie, or ``Authorization: Bearer qc-...`` for
    scripts using a personal API key.
    """

    user = better_auth.resolve(request, users)
    if user is None:
        scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            user = resolve_api_key(credentials.strip())
    if user is None:
        raise _unauthenticated()
    return user


@session_router.get("/config")
def session_config():
    """Public: the sign-in system in use.

    Whether sign-up, Google or emailed links are offered is answered by the
    auth service itself (GET /api/auth/onboarding/providers).
    """

    return {"provider": "better_auth"}


@session_router.get("")
def current_session(user=Depends(require_session_user)):
    return {"user": user}
