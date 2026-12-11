"""Admin console API."""

import pytest

from backend import admin
from backend.auth import users
from tests.authkit import create_user, sessions

ADMIN = {"username": "boss", "password": "admin-password-123"}


@pytest.fixture()
def admin_client(app_client, user):
    users.delete_many({"username": {"$in": ["boss", "newbie", "boss2"]}})
    admin.audit_log.delete_many({})
    create_user(ADMIN["username"], ADMIN["password"], "The Boss", role="admin")
    assert app_client.post("/api/auth/login", json=ADMIN).status_code == 200
    yield app_client
    users.delete_many({"username": {"$in": ["boss", "newbie", "boss2"]}})
    sessions.delete_many({"username": {"$in": ["boss", "newbie", "boss2"]}})
    admin.audit_log.delete_many({})


def test_users_can_neither_view_nor_manage_users(logged_in):
    # The user list, audit log and workspace overview are administrator data.
    for url in ("/api/admin/overview", "/api/admin/users", "/api/admin/audit", "/api/admin/analytics",
                "/api/admin/roles", "/api/admin/invites", "/api/admin/auth-events"):
        assert logged_in.get(url).status_code == 403, url
    assert logged_in.patch("/api/admin/users/tester", json={"role": "admin"}).status_code == 403
    assert logged_in.post("/api/admin/users/tester/sessions/revoke").status_code == 403
    assert logged_in.put("/api/admin/users/tester/permissions", json={"grants": ["users:read"]}).status_code == 403
    assert logged_in.post("/api/admin/invites", json={"name": "X", "role": "user"}).status_code == 403


def test_overview_shape(admin_client):
    body = admin_client.get("/api/admin/overview").json()
    assert body["kpis"]["users"] >= 2
    assert body["kpis"]["admins"] >= 1
    assert len(body["days"]) == 14
    assert {plan["id"] for plan in body["plans"]} == {"free", "pro", "team"}
    assert body["system"]["mongodb"] is True


def test_list_users_has_no_secrets(admin_client):
    body = admin_client.get("/api/admin/users").json()
    names = {u["username"]: u for u in body["users"]}
    assert {"boss", "tester"} <= set(names)
    assert "password_hash" not in names["tester"]
    assert names["boss"]["signed_in"] is True
    assert body["me"] == "boss"
    assert admin_client.get("/api/admin/users", params={"q": "TEST"}).json()["users"][0]["username"] == "tester"


def test_update_and_audit(admin_client):
    # Accounts are created from invite links; passwords are never set by an administrator.
    assert admin_client.post("/api/admin/users", json={"username": "newbie", "password": "long-enough-pw"}).status_code == 405
    assert admin_client.post("/api/admin/users/tester/password", json={"new_password": "long-enough-pw"}).status_code in (404, 405)

    # An admin may not hand out the admin role; a manager may.
    assert admin_client.patch("/api/admin/users/tester", json={"role": "admin"}).status_code == 403
    users.update_one({"username": "boss"}, {"$set": {"role": "manager"}})
    updated = admin_client.patch("/api/admin/users/tester", json={"role": "admin", "plan": "team"}).json()
    assert updated["role"] == "admin" and updated["plan"] == "team"
    assert users.find_one({"username": "tester"})["role"] == "admin"

    body = admin_client.get("/api/admin/audit").json()
    actions = [event["action"] for event in body["events"]]
    assert actions[:2] == ["user.plan_change", "user.role_change"]
    event = body["events"][1]
    assert event["actor"] == "boss" and event["actor_role"] == "manager" and event["target"] == "tester"
    assert event["details"] == {"from": "user", "to": "admin"} and event["outcome"] == "success"
    assert event["category"] == "users" and event["ip"]
    admin_client.patch("/api/admin/users/tester", json={"role": "user", "plan": "free"})
    users.update_one({"username": "boss"}, {"$set": {"role": "admin"}})


def test_disable_signs_the_user_out(admin_client, user):
    from fastapi.testclient import TestClient

    import backend.main as main

    with TestClient(main.app) as other:
        assert other.post("/api/auth/login", json=user).status_code == 200
        assert other.get("/api/session").status_code == 200
        assert admin_client.patch("/api/admin/users/tester", json={"disabled": True}).json()["disabled"] is True
        assert other.get("/api/session").status_code == 401
        assert other.post("/api/auth/login", json=user).status_code == 401
    admin_client.patch("/api/admin/users/tester", json={"disabled": False})


def test_admin_cannot_lock_themselves_out(admin_client):
    users.update_many({"role": {"$in": ["admin", "manager"]}, "username": {"$ne": "boss"}},
                      {"$set": {"role": "user"}})
    assert admin_client.patch("/api/admin/users/boss", json={"disabled": True}).status_code == 400
    assert admin_client.patch("/api/admin/users/boss", json={"role": "user"}).status_code == 400


def test_admin_sees_sessions_and_activity(admin_client, user):
    from fastapi.testclient import TestClient

    import backend.main as main

    with TestClient(main.app) as other:
        assert other.post("/api/auth/login", json=user).status_code == 200
        listed = admin_client.get("/api/admin/users/tester/sessions").json()["sessions"]
        assert len(listed) == 1 and set(listed[0]) >= {"id", "created_at", "ip", "user_agent"}
        assert admin_client.post("/api/admin/users/tester/sessions/revoke").status_code == 200
        assert other.get("/api/session").status_code == 401
    events = admin_client.get("/api/admin/users/tester/activity").json()["events"]
    assert events[0]["action"] == "user.sessions_revoke" and events[0]["target"] == "tester"
    assert admin_client.get("/api/admin/users/nobody/activity").status_code == 404
