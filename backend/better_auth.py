"""Bridge to the Better Auth service (``auth-service/``), the only sign-in system.

How a request is authenticated:

1. The browser sends the Better Auth session cookie (``intentbot.session_token``,
   ``__Secure-`` prefixed over HTTPS). The frontend proxies ``/api/auth/*`` to the
   auth service and every other ``/api/*`` path here, on the same origin.
2. This module forwards only that cookie to ``GET /internal/session`` on the
   auth service, authenticated with ``AUTH_INTERNAL_SECRET``.
3. A valid answer is cached for ``AUTH_SESSION_CACHE_SECONDS`` (default 10 s),
   keyed by the SHA-256 of the cookie. Admin actions that change a user clear
   that user's cache entries at once.
4. The user is mirrored into ``app_users`` (email as ``username``) so plans,
   usage, API keys, conversations and datasets keep working unchanged. Better
   Auth stays the source of truth for identity, role and the disabled (banned)
   state; the mirror never holds a password.
"""

import hashlib
import logging
import threading
import time
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException

from backend import permissions
from backend.config import settings

logger = logging.getLogger(__name__)

COOKIE_NAMES = ("__Secure-intentbot.session_token", "intentbot.session_token")
_cache = {}
_cache_lock = threading.Lock()
_client = httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0))


def session_cookie_header(request):
    """The Better Auth cookies of this request as a Cookie header, or ''."""

    parts = [f"{name}={request.cookies[name]}" for name in COOKIE_NAMES if request.cookies.get(name)]
    return "; ".join(parts)


def has_session_cookie(request):
    return bool(session_cookie_header(request))


def _unavailable():
    return HTTPException(
        status_code=503,
        detail={"code": "auth_unavailable", "message": "Sign-in service is unavailable. Try again shortly."},
    )


def _headers(cookie_header):
    if not settings.auth_internal_secret:
        logger.error("AUTH_INTERNAL_SECRET is not set; cannot reach the auth service")
        raise _unavailable()
    headers = {"x-internal-secret": settings.auth_internal_secret}
    if cookie_header:
        headers["cookie"] = cookie_header
    return headers


def call(method, path, request=None, json=None):
    """Call an /internal endpoint of the auth service as the signed-in user.

    Returns (status_code, body). Raises 503 when the service is unreachable.
    """

    cookie = session_cookie_header(request) if request is not None else ""
    try:
        response = _client.request(method, f"{settings.auth_service_url}{path}", headers=_headers(cookie), json=json)
    except httpx.HTTPError as error:
        logger.warning("auth service unreachable: %s", error)
        raise _unavailable() from None
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body


def forward_auth_api(method, path, request, json=None):
    """Call a public Better Auth endpoint (/api/auth/...) with the user's cookie.

    Used for the user's own account actions (password change, name, sessions)
    so the backend can also revoke its API keys afterwards.
    """

    headers = {"cookie": session_cookie_header(request), "origin": settings.frontend_url,
               "content-type": "application/json"}
    try:
        response = _client.request(method, f"{settings.auth_service_url}{path}", headers=headers, json=json)
    except httpx.HTTPError as error:
        logger.warning("auth service unreachable: %s", error)
        raise _unavailable() from None
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body


def raise_for(status, body, default="Request refused."):
    """Turn an auth-service error answer into an HTTPException."""

    error = (body or {}).get("error") or {}
    code = error.get("code") or (body or {}).get("code") or "auth_error"
    message = error.get("message") or (body or {}).get("message") or default
    raise HTTPException(status_code=status if 400 <= status < 600 else 502,
                        detail={"code": str(code).lower(), "message": message})


def _key(cookie_header):
    return hashlib.sha256(cookie_header.encode("utf-8")).hexdigest()


def forget_user(username):
    """Drop cached sessions of one user (after a role change, ban or sign-out)."""

    with _cache_lock:
        for key in [k for k, (_, user) in _cache.items() if user["username"] == username]:
            _cache.pop(key, None)


def clear_cache():
    with _cache_lock:
        _cache.clear()


def _mirror(user, users_collection):
    """Keep app_users in step with Better Auth. Returns the mirror document."""

    now = datetime.now(timezone.utc)
    email = user["email"].strip().lower()
    role = permissions.normalize_role(user.get("role"))
    users_collection.update_one(
        {"username": email},
        {
            "$set": {
                "email": email,
                "auth_id": user.get("id"),
                "display_name": user.get("name") or email,
                "role": role,
                "disabled": bool(user.get("banned")),
                "last_seen": now,
                "email_verified": bool(user.get("email_verified")),
            },
            "$setOnInsert": {"username": email, "created_at": now},
        },
        upsert=True,
    )
    return users_collection.find_one({"username": email}, {"password_hash": 0}) or {}


def build_user(record, auth_kind, **extra):
    """The user dict every route receives, built from an ``app_users`` record.

    ``permissions`` is the account's effective set: its role, plus the
    per-person grants a manager added, minus the denies.
    """

    role = permissions.normalize_role(record.get("role"))
    grants = permissions.clean_overrides(record.get("perm_grants"), grantable_only=True)
    denies = permissions.clean_overrides(record.get("perm_denies"))
    return {
        "username": record["username"],
        "email": record.get("email") or record["username"],
        "display_name": record.get("display_name") or record["username"],
        "role": role,
        "role_label": permissions.ROLE_LABELS[role],
        "plan": record.get("plan") or settings.default_plan,
        "permissions": sorted(permissions.effective(role, grants, denies)),
        "auth": auth_kind,
        **extra,
    }


def resolve(request, users_collection):
    """The signed-in user for this request, or None."""

    cookie = session_cookie_header(request)
    if not cookie:
        return None
    key = _key(cookie)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return dict(cached[1])

    status, body = call("GET", "/internal/session", request)
    if status == 401:
        return None
    if status != 200 or not body.get("user", {}).get("email"):
        logger.warning("auth service answered %s for a session lookup", status)
        raise _unavailable()
    if body["user"].get("banned"):
        return None

    record = _mirror(body["user"], users_collection)
    user = build_user(record, "session", session_expires_at=body.get("session", {}).get("expires_at"),
                      email_verified=bool(body["user"].get("email_verified")))
    ttl = settings.auth_session_cache_seconds
    if ttl > 0:
        with _cache_lock:
            if len(_cache) > 5000:  # bound memory; entries are only seconds old anyway
                _cache.clear()
            _cache[key] = (now + ttl, user)
    return dict(user)
