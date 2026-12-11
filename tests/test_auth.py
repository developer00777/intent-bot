"""Who may call the API at all: session cookie or personal API key, nothing else.

Sign-in itself (passwords, lockout, email codes, Google, MFA) is tested in
``auth-service/test``; here the auth service is the stand-in from ``tests/authkit.py``.
"""

import backend.main as main
from backend import auth


def test_protected_endpoints_require_login(app_client):
    for method, path in [
        ("get", "/api/session"),
        ("get", "/api/models"),
        ("get", "/api/metrics"),
        ("get", "/api/threads/get"),
        ("get", "/api/admin/users"),
        ("get", "/api/admin/analytics"),
        ("get", "/api/admin/audit"),
        ("post", "/api/chat"),
        ("post", "/ask"),
    ]:
        response = app_client.post(path, json={}) if method == "post" else app_client.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "unauthenticated"


def test_health_is_public(app_client):
    body = app_client.get("/api/health").json()
    assert body["status"] == "ok"
    # Secrets are never echoed, only whether they are configured.
    assert all(not isinstance(value, str) or "sk-" not in value for value in body.values())


def test_session_carries_role_and_permissions(logged_in):
    user = logged_in.get("/api/session").json()["user"]
    assert user["username"] == "tester" and user["role"] == "user" and user["role_label"] == "User"
    assert "datasets:create" in user["permissions"] and "users:read" not in user["permissions"]
    assert user["auth"] == "session"


def test_wrong_password_and_sign_out(app_client, user):
    assert app_client.post("/api/auth/login", json={**user, "password": "nope"}).status_code == 401
    assert app_client.get("/api/session").status_code == 401
    assert app_client.post("/api/auth/login", json=user).status_code == 200
    assert app_client.get("/api/session").status_code == 200
    app_client.post("/api/auth/logout")
    assert app_client.get("/api/session").status_code == 401


def test_cross_site_writes_are_blocked(logged_in):
    response = logged_in.post(
        "/api/threads/create", json={"messages": []}, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


def test_session_config_is_public(app_client):
    assert app_client.get("/api/session/config").json() == {"provider": "better_auth"}


def test_backend_has_no_sign_in_of_its_own():
    """One authentication implementation: the backend serves no login, sign-up or password route."""

    from tests import authkit

    stand_in = {route.path for route in authkit.router.routes}
    own = {route.path for route in main.app.routes if getattr(route, "path", "").startswith("/api/auth")}
    assert own <= stand_in
    for gone in ("router", "hash_password", "verify_password", "create_user", "sessions", "create_session"):
        assert not hasattr(auth, gone), gone
    assert "password_hash" not in auth.users.find_one({}, {"_id": 0}) if auth.users.find_one({}) else True


def test_mirror_stores_no_password(logged_in, mongo):
    logged_in.get("/api/session")
    record = mongo["app_users"].find_one({"username": "tester"})
    assert record and not any("pass" in key for key in record)
