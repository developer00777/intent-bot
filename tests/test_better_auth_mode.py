"""The backend's bridge to the Better Auth service (``backend/better_auth.py``).

The auth service is the in-process stand-in from ``tests/authkit.py``, which
answers ``/internal/*`` the way ``auth-service/src/server.js`` does (the real
service has its own tests; the live end-to-end check is ``scripts/e2e_better_auth.py``).
"""

from dataclasses import replace

import pytest

from backend import better_auth
from backend.auth import users
from tests.authkit import create_user, sessions

PEOPLE = {
    "root@example.com": "manager",
    "admin@example.com": "admin",
    "admin2@example.com": "admin",
    "alice@example.com": "user",
    "bob@example.com": "user",
    "banned@example.com": "user",
}
PASSWORD = "correct-horse-battery"


@pytest.fixture()
def as_user(app_client, mongo):
    users.delete_many({"username": {"$in": list(PEOPLE)}})
    for email, role in PEOPLE.items():
        create_user(email, PASSWORD, email.split("@")[0].title(), role=role)
    users.update_one({"username": "banned@example.com"}, {"$set": {"disabled": True}})

    def switch(email):
        app_client.cookies.clear()
        if email:
            app_client.cookies.set("intentbot.session_token", sessions.create(email))
        return app_client

    yield switch
    app_client.cookies.clear()
    users.delete_many({"username": {"$in": list(PEOPLE)}})
    mongo["app_api_keys"].delete_many({"username": {"$in": list(PEOPLE)}})
    mongo["chat_threads"].delete_many({"username": {"$in": list(PEOPLE)}})


def test_session_resolves_and_mirrors_user(as_user, mongo):
    body = as_user("alice@example.com").get("/api/session").json()
    assert body["user"]["username"] == "alice@example.com"
    assert body["user"]["role"] == "user" and body["user"]["role_label"] == "User"
    mirror = mongo["app_users"].find_one({"username": "alice@example.com"})
    assert mirror["auth_id"] == "id-alice@example.com" and "password_hash" not in mirror


def test_no_cookie_unknown_cookie_and_banned_are_refused(as_user, app_client):
    assert as_user(None).get("/api/session").status_code == 401
    app_client.cookies.set("intentbot.session_token", "tok-nobody")
    assert app_client.get("/api/session").status_code == 401
    assert as_user("banned@example.com").get("/api/session").status_code == 401


def test_auth_service_down_is_503_not_500(as_user, auth_service):
    client = as_user("alice@example.com")
    auth_service.down = True
    response = client.get("/api/session")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "auth_unavailable"


def test_session_lookups_are_cached(as_user, auth_service, monkeypatch):
    monkeypatch.setattr(better_auth, "settings", replace(better_auth.settings, auth_session_cache_seconds=10))
    better_auth.clear_cache()
    client = as_user("alice@example.com")
    client.get("/api/session")
    client.get("/api/session")
    assert len([c for c in auth_service.calls if c[1] == "/internal/session"]) == 1
    # An administrator's change clears that person's cached session at once.
    better_auth.forget_user("alice@example.com")
    client.get("/api/session")
    assert len([c for c in auth_service.calls if c[1] == "/internal/session"]) == 2
    better_auth.clear_cache()


@pytest.mark.parametrize("old,new", [("viewer", "user"), ("analyst", "user"),
                                     ("data_manager", "admin"), ("super_admin", "manager")])
def test_roles_of_the_five_role_model_keep_working(as_user, mongo, old, new):
    """An account still stored with a five-role name gets the matching new role."""

    users.update_one({"username": "admin2@example.com"}, {"$set": {"role": old}})
    user = as_user("admin2@example.com").get("/api/session").json()["user"]
    assert user["role"] == new


def test_conversations_are_private_between_users(as_user):
    alice = as_user("alice@example.com")
    thread = alice.post("/api/threads/create", json={"title": "Alice only"}).json()
    assert alice.get(f"/api/threads/get/{thread['id']}").status_code == 200
    bob = as_user("bob@example.com")
    assert bob.get(f"/api/threads/get/{thread['id']}").status_code == 404
    assert all(t["id"] != thread["id"] for t in bob.get("/api/threads/get").json()["threads"])
    # Not even a manager reads someone else's conversation.
    assert as_user("root@example.com").get(f"/api/threads/get/{thread['id']}").status_code == 404


def test_roles_on_admin_endpoints(as_user):
    assert as_user("alice@example.com").get("/api/admin/overview").status_code == 403
    assert as_user("alice@example.com").get("/api/admin/users").status_code == 403
    staff = as_user("admin@example.com")
    for url in ("/api/admin/overview", "/api/admin/users", "/api/admin/audit", "/api/feedback/summary",
                "/api/admin/analytics", "/api/admin/roles", "/api/admin/invites", "/api/admin/audit/export"):
        assert staff.get(url).status_code == 200, url
    # Admins manage users, never another admin or a manager.
    assert staff.patch("/api/admin/users/alice@example.com", json={"role": "admin"}).status_code == 403
    assert staff.patch("/api/admin/users/admin2@example.com", json={"disabled": True}).status_code == 403
    assert staff.post("/api/admin/users/root@example.com/reset-link").status_code == 403
    assert staff.get("/api/admin/users/root@example.com/sessions").status_code == 403


def test_admin_invites_and_users_list(as_user, mongo):
    admin = as_user("admin@example.com")
    created = admin.post("/api/admin/invites", json={"name": "Tom", "role": "user"})
    assert created.status_code == 201 and created.json()["url"].startswith("http://localhost:3000/invite#")
    assert admin.post("/api/admin/invites", json={"name": "X", "role": "owner"}).status_code == 400
    body = admin.get("/api/admin/users").json()
    assert {u["username"] for u in body["users"]} >= {"alice@example.com", "admin2@example.com"}
    assert body["can_manage"] is True and body["assignable_roles"] == ["user"]
    assert [r["id"] for r in body["roles"]] == ["user", "admin", "manager"]
    assert mongo["audit_log"].find_one({"action": "invite.create", "target": "Tom"})
    only = admin.get("/api/admin/users", params={"role": "manager"}).json()["users"]
    assert [u["username"] for u in only] == ["root@example.com"]
    suspended = admin.get("/api/admin/users", params={"status": "suspended"}).json()["users"]
    assert [u["username"] for u in suspended] == ["banned@example.com"]


def test_admin_changes_role_and_guards(as_user, auth_service, mongo):
    admin = as_user("root@example.com")
    response = admin.patch("/api/admin/users/alice@example.com", json={"role": "admin"})
    assert response.status_code == 200 and response.json()["role"] == "admin"
    assert ("POST", "/internal/users/role", {"email": "alice@example.com", "role": "admin"}) in auth_service.calls
    assert mongo["audit_log"].find_one({"action": "user.role_change", "target": "alice@example.com",
                                        "details.to": "admin"})
    assert admin.patch("/api/admin/users/root@example.com", json={"role": "user"}).json()["detail"]["code"] == "self_change"
    assert admin.patch("/api/admin/users/alice@example.com", json={"display_name": "Other"}).status_code == 400
    assert admin.patch("/api/admin/users/nobody@example.com", json={"role": "user"}).status_code == 404
    # The role applies on the person's next request.
    assert as_user("alice@example.com").get("/api/admin/overview").status_code == 200


def test_disable_bans_and_revokes_api_keys(as_user, auth_service, mongo):
    alice = as_user("alice@example.com")
    key = alice.post("/api/account/keys", json={"name": "script"})
    assert key.status_code == 201
    secret = key.json()["key"]
    admin = as_user("admin@example.com")
    assert admin.patch("/api/admin/users/alice@example.com", json={"disabled": True}).status_code == 200
    assert ("POST", "/internal/users/ban", {"email": "alice@example.com"}) in auth_service.calls
    assert mongo["app_api_keys"].count_documents({"username": "alice@example.com", "revoked_at": None}) == 0
    assert mongo["audit_log"].find_one({"action": "user.suspend", "target": "alice@example.com"})
    # Suspended: neither the old session nor the old key works.
    client = as_user(None)
    assert client.get("/api/threads/get", headers={"Authorization": f"Bearer {secret}"}).status_code == 401
    assert admin.cookies.clear() is None
    admin = as_user("admin@example.com")
    assert admin.patch("/api/admin/users/alice@example.com", json={"disabled": False}).status_code == 200
    assert mongo["audit_log"].find_one({"action": "user.reactivate", "target": "alice@example.com"})


def test_reset_link_revokes_api_keys_and_is_audited(as_user, mongo):
    as_user("bob@example.com").post("/api/account/keys", json={"name": "k"})
    admin = as_user("admin@example.com")
    response = admin.post("/api/admin/users/bob@example.com/reset-link")
    assert response.status_code == 201 and "/reset-password#" in response.json()["url"]
    assert mongo["app_api_keys"].count_documents({"username": "bob@example.com", "revoked_at": None}) == 0
    assert mongo["audit_log"].find_one({"action": "user.password_link", "target": "bob@example.com"})


def test_api_key_of_user_works_without_cookie(as_user):
    alice = as_user("alice@example.com")
    secret = alice.post("/api/account/keys", json={"name": "cli"}).json()["key"]
    client = as_user(None)
    assert client.get("/api/threads/get", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    # An API key never reaches account or administration routes.
    assert client.get("/api/session", headers={"Authorization": f"Bearer {secret}"}).status_code == 401
    assert client.get("/api/account/keys", headers={"Authorization": f"Bearer {secret}"}).status_code == 401


def test_two_step_sign_in_is_gone(as_user):
    # The standard Better Auth email + password flow: no MFA reset endpoint.
    assert as_user("admin@example.com").post("/api/admin/users/alice@example.com/reset-mfa").status_code in (404, 405)
