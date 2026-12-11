"""Stand-in for the Better Auth service (``auth-service/``) in backend tests.

In production the browser reaches ``/api/auth/*`` on the auth service through
the frontend proxy, and the backend asks ``/internal/*`` who a session cookie
belongs to. Here both are answered in-process:

* ``install(app)`` mounts ``POST /api/auth/login`` and ``/api/auth/logout`` on
  the test app (the same-origin sign-in the proxy would forward), and
* ``FakeAuthService.call`` / ``forward`` replace ``backend.better_auth.call`` /
  ``forward_auth_api`` and answer like ``auth-service/src/server.js``.

Accounts are the ``app_users`` records the tests create with ``create_user``;
role and suspension are read from there, so a test that changes a role sees
it applied on the next request. The real service has its own tests
(``auth-service/test``) and a live end-to-end check (``scripts/e2e_better_auth.py``).
"""

import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response

from backend import better_auth, permissions

COOKIE = "intentbot.session_token"
CONSOLE_ROLES = ("admin", "manager")
ADMIN_ROLES = ("admin", "manager")


class _Sessions:
    """Signed-in devices. ``delete_many`` mirrors the old collection call tests use."""

    def __init__(self):
        self.by_token = {}

    def create(self, username):
        token = secrets.token_urlsafe(24)
        self.by_token[token] = {"username": username, "created_at": datetime.now(timezone.utc)}
        return token

    def delete_many(self, query=None):
        wanted = (query or {}).get("username")
        if isinstance(wanted, dict):
            names = set(wanted.get("$in") or [])
        elif wanted is None:
            names = None
        else:
            names = {wanted}
        for token in [t for t, s in self.by_token.items() if names is None or s["username"] in names]:
            del self.by_token[token]
        better_auth.clear_cache()

    def of(self, username):
        return [(t, s) for t, s in self.by_token.items() if s["username"] == username]


sessions = _Sessions()
_passwords = {}


def _users():
    from backend.auth import users

    return users


def create_user(username, password, display_name=None, role="user"):
    """Register an account the way an accepted invite would (role as stored by the auth service)."""

    username = username.strip().lower()
    _passwords[username] = password
    _users().insert_one({
        "username": username, "email": username, "display_name": display_name or username,
        "role": permissions.LEGACY_ROLES.get(role, role), "created_at": datetime.now(timezone.utc),
        "disabled": False,
    })
    return username


def _account(username):
    doc = _users().find_one({"username": username})
    if not doc or username not in _passwords:
        return None
    return {"id": f"id-{username}", "email": username, "name": doc.get("display_name") or username,
            "role": doc.get("role") or "user", "banned": bool(doc.get("disabled")), "email_verified": True,
            "created_at": doc["created_at"].isoformat() if doc.get("created_at") else None}


def _token(request):
    return request.cookies.get(COOKIE) if request is not None else None


def _error(status, code, message="Refused."):
    return status, {"error": {"code": code, "message": message}}


class FakeAuthService:
    def __init__(self):
        self.calls = []
        self.down = False

    def me(self, request):
        session = sessions.by_token.get(_token(request))
        account = _account(session["username"]) if session else None
        return account if account and not account["banned"] else None

    def _target(self, json):
        return _account(str((json or {}).get("email") or "").lower())

    def call(self, method, path, request=None, json=None):
        self.calls.append((method, path, json))
        if self.down:
            raise better_auth._unavailable()
        me = self.me(request)
        if path == "/internal/session":
            if not me:
                return _error(401, "unauthenticated")
            return 200, {"user": me, "session": {"id": "s", "expires_at": "2099-01-01T00:00:00+00:00"}}
        if not me:
            return _error(401, "unauthenticated", "Sign in again.")
        role = permissions.normalize_role(me["role"])
        if role not in CONSOLE_ROLES:
            return _error(403, "forbidden", "Administrators only.")

        if path == "/internal/users" and method == "GET":
            accounts = [_account(name) for name in sorted(_passwords)]
            return 200, {"users": [dict(a, last_login_at=None, active_sessions=len(sessions.of(a["email"])))
                                   for a in accounts if a]}
        if path == "/internal/invites" and method == "GET":
            return 200, {"invites": []}
        if path == "/internal/events" and method == "POST":
            return 200, {"events": [], "total": 0, "page": 1, "page_size": 50, "pages": 1}
        if path == "/internal/events/summary" and method == "POST":
            return 200, {"success": 0, "failed": 0, "lockouts": 0, "signups": 0, "series": []}

        if role not in ADMIN_ROLES:
            return _error(403, "forbidden", "Administrators only.")
        if path == "/internal/invites" and method == "POST":
            if permissions.is_privileged(json["role"]) and role != "manager":
                return _error(403, "forbidden", "Only a manager can invite admins and managers.")
            return 201, {"id": "a" * 24, "name": json["name"], "role": json["role"], "emailed": False,
                         "expires_at": "2099-01-01T00:00:00+00:00", "url": "http://localhost:3000/invite#tok"}
        if path.startswith("/internal/invites/") and method == "DELETE":
            return 200, {"ok": True}

        if path.startswith("/internal/users/"):
            target = self._target(json)
            if not target:
                return _error(404, "not_found", "User not found.")
            action = path.rsplit("/", 1)[-1]
            if permissions.is_privileged(target["role"]) and role != "manager" and target["email"] != me["email"]:
                return _error(403, "forbidden", "Only a manager can change an admin or a manager.")
            if action == "role":
                if permissions.is_privileged(json["role"]) and role != "manager":
                    return _error(403, "forbidden", "Only a manager can assign that role.")
                _users().update_one({"username": target["email"]}, {"$set": {"role": json["role"]}})
                return 200, {"ok": True}
            if action in ("ban", "unban"):
                _users().update_one({"username": target["email"]}, {"$set": {"disabled": action == "ban"}})
                if action == "ban":
                    sessions.delete_many({"username": target["email"]})
                return 200, {"ok": True}
            if action == "revoke-sessions":
                sessions.delete_many({"username": target["email"]})
                return 200, {"ok": True}
            if action == "sessions":
                return 200, {"sessions": [{"id": token[:8], "created_at": s["created_at"].isoformat(),
                                           "expires_at": "2099-01-01T00:00:00+00:00", "ip": "127.0.0.1",
                                           "user_agent": "testclient"} for token, s in sessions.of(target["email"])]}
            if action == "reset-link":
                return 201, {"email": target["email"], "expires_at": "2099-01-01T00:00:00+00:00",
                             "url": "http://localhost:3000/reset-password#tok"}
        return _error(404, "not_found")

    def forward(self, method, path, request, json=None):
        """The person's own account actions (public Better Auth endpoints)."""

        self.calls.append((method, path, {k: v for k, v in (json or {}).items() if "assword" not in k}))
        me = self.me(request)
        if not me:
            return 401, {"message": "Unauthorized"}
        username = me["email"]
        if path == "/api/auth/update-user":
            return 200, {"status": True}
        if path == "/api/auth/change-password":
            if _passwords.get(username) != json.get("currentPassword") or len(json.get("newPassword") or "") < 10:
                return 400, {"code": "INVALID_PASSWORD", "message": "Invalid password"}
            _passwords[username] = json["newPassword"]
            keep = _token(request)
            for token, _ in sessions.of(username):
                if token != keep:
                    del sessions.by_token[token]
            return 200, {"token": None}
        if path == "/api/auth/revoke-other-sessions":
            keep = _token(request)
            for token, _ in sessions.of(username):
                if token != keep:
                    del sessions.by_token[token]
            return 200, {"status": True}
        return 404, {"message": "Not found"}


# ---------------- same-origin sign-in, as the frontend proxy would forward it ----------------

router = APIRouter(prefix="/api/auth")


@router.post("/login")
async def login(request: Request, response: Response):
    body = await request.json()
    username = str(body.get("username") or "").strip().lower()
    account = _account(username)
    if not account or account["banned"] or _passwords.get(username) != body.get("password"):
        response.status_code = 401
        return {"code": "INVALID_EMAIL_OR_PASSWORD", "message": "Invalid email or password"}
    response.set_cookie(COOKIE, sessions.create(username), httponly=True, samesite="lax", path="/")
    return {"user": {"email": username, "name": account["name"], "role": account["role"]}}


@router.post("/logout")
def logout(request: Request, response: Response):
    sessions.by_token.pop(request.cookies.get(COOKIE), None)
    better_auth.clear_cache()
    response.delete_cookie(COOKIE, path="/")
    return {"success": True}


_installed = False


def install(app):
    global _installed
    if not _installed:
        app.include_router(router)
        _installed = True


def reset():
    sessions.by_token.clear()
    better_auth.clear_cache()
