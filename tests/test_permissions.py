"""Role-based access control: the three roles (user, admin, manager), escalation attempts, overrides."""

import io
import re
from pathlib import Path

import pytest

from backend import admin, permissions
from backend.auth import users
from tests.authkit import create_user, sessions

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "correct-horse-battery"
PEOPLE = {
    "rbac_root": "manager",
    "rbac_root2": "manager",
    "rbac_admin": "admin",
    "rbac_admin2": "admin",
    "rbac_user": "user",
    "rbac_user2": "user",
}


@pytest.fixture()
def as_role(app_client, mongo):
    users.delete_many({"username": {"$in": list(PEOPLE)}})
    for name, role in PEOPLE.items():
        create_user(name, PASSWORD, name, role=role)

    def switch(name):
        app_client.cookies.clear()
        if name:
            app_client.cookies.set("intentbot.session_token", sessions.create(name))
        return app_client

    yield switch
    app_client.cookies.clear()
    from backend import data_catalog
    from backend.db import db
    from backend.schema_discovery import clear_schema_cache

    for doc in data_catalog.datasets.find({"uploaded_by": {"$in": list(PEOPLE)}}, {"name": 1}):
        data_catalog._remove_dataset(doc["name"])
    db["app_projects"].delete_many({"created_by": {"$in": list(PEOPLE)}})
    users.delete_many({"username": {"$in": list(PEOPLE)}})
    mongo["app_api_keys"].delete_many({"username": {"$in": list(PEOPLE)}})
    admin.audit_log.delete_many({})
    clear_schema_cache()


def _csv(name="rbac_card.csv"):
    return {"file": (name, io.BytesIO(b"region,amount\nNorth,10\nSouth,20\nEast,30\n"), "text/csv")}


# ---------------------------------------------------------------- the model itself

def test_roles_are_cumulative_and_known():
    assert permissions.ROLES == ("user", "admin", "manager")
    previous = frozenset()
    for role in permissions.ROLES:
        current = permissions.ROLE_PERMISSIONS[role]
        assert previous < current, role
        assert current <= permissions.ALL_PERMISSIONS
        previous = current
    assert permissions.ROLE_PERMISSIONS["manager"] == permissions.ALL_PERMISSIONS
    # A manager has full access; an admin has everything except managing admins, managers and roles.
    assert permissions.ROLE_PERMISSIONS["manager"] - permissions.ROLE_PERMISSIONS["admin"] == permissions.ROLE_ONLY


def test_old_role_names_map_to_the_new_ones_and_unknown_gets_least_access():
    assert permissions.normalize_role("viewer") == "user"
    assert permissions.normalize_role("analyst") == "user"
    assert permissions.normalize_role("data_manager") == "admin"
    assert permissions.normalize_role("super_admin") == "manager"
    assert permissions.normalize_role("owner") == "user"
    assert permissions.normalize_role(None) == "user"
    assert not permissions.has({"role": "owner"}, "users:read")


def test_unknown_permission_is_a_programming_error():
    with pytest.raises(ValueError):
        permissions.has({"role": "admin"}, "datasets:destroy")
    with pytest.raises(ValueError):
        permissions.require("nope:nope")


def test_overrides_cannot_escalate_to_manager():
    granted = permissions.effective("user", grants=["roles:manage", "permissions:manage", "users:read"])
    assert "users:read" in granted
    assert not granted & permissions.ROLE_ONLY
    assert "chat:create" not in permissions.effective("user", denies=["chat:create"])
    # A deny wins over a grant.
    assert "users:read" not in permissions.effective("user", grants=["users:read"], denies=["users:read"])


def test_auth_service_knows_the_same_roles():
    """The auth service stores the role; the backend decides what it allows. The names must match."""

    source = (ROOT / "auth-service" / "src" / "config.js").read_text(encoding="utf-8")
    declared = re.search(r"export const ROLES = \[([^\]]*)\]", source).group(1)
    assert tuple(re.findall(r'"([a-z_]+)"', declared)) == permissions.ROLES
    legacy = re.search(r"export const LEGACY_ROLES = \{([^}]*)\}", source).group(1)
    assert dict(re.findall(r'(\w+): "(\w+)"', legacy)) == permissions.LEGACY_ROLES
    auth_js = (ROOT / "auth-service" / "src" / "auth.js").read_text(encoding="utf-8")
    for role in permissions.ROLES:
        assert re.search(rf"\b{role}: ac\.newRole\(", auth_js), role


# ---------------------------------------------------------------- what each role may do

EVERYONE = {"user", "admin", "manager"}
STAFF = {"admin", "manager"}
MATRIX = [
    # (method, path, body, roles that are allowed)
    ("get", "/api/threads/get", None, EVERYONE),
    ("get", "/api/catalog", None, EVERYONE),
    ("get", "/api/projects", None, EVERYONE),
    ("get", "/api/suggestions", None, EVERYONE),
    ("post", "/api/account/keys", {"name": "k"}, EVERYONE),
    ("post", "/api/projects", {"name": "Rbac project"}, STAFF),
    ("get", "/api/admin/users", None, STAFF),
    ("get", "/api/admin/overview", None, STAFF),
    ("get", "/api/admin/analytics", None, STAFF),
    ("get", "/api/admin/audit", None, STAFF),
    ("get", "/api/admin/roles", None, STAFF),
    ("get", "/api/feedback/summary", None, STAFF),
    ("get", "/api/admin/audit/export", None, STAFF),
    ("get", "/api/admin/analytics/export", None, STAFF),
    ("get", "/api/admin/agents", None, STAFF),
    ("get", "/api/admin/integrations", None, STAFF),
    ("get", "/api/health/details", None, STAFF),
    ("get", "/api/metrics", None, STAFF),
    ("post", "/api/admin/invites", {"name": "New", "role": "user"}, STAFF),
    ("post", "/api/admin/invites", {"name": "New", "role": "admin"}, {"manager"}),
    ("post", "/api/admin/invites", {"name": "New", "role": "manager"}, {"manager"}),
    ("put", "/api/admin/users/rbac_user2/permissions", {"grants": [], "denies": []}, {"manager"}),
]
ACCOUNT_OF = {"user": "rbac_user", "admin": "rbac_admin", "manager": "rbac_root"}


@pytest.mark.parametrize("method,path,body,allowed", MATRIX,
                         ids=[f"{m.upper()} {p} {'' if b is None else sorted(b.items())[-1][1]}" for m, p, b, _ in MATRIX])
def test_role_matrix(as_role, method, path, body, allowed):
    for role, account in ACCOUNT_OF.items():
        client = as_role(account)
        call = getattr(client, method)
        status = (call(path, json=body) if body is not None else call(path)).status_code
        if role in allowed:
            assert status < 400, f"{role} should be allowed {method.upper()} {path}, got {status}"
        else:
            assert status == 403, f"{role} should be refused {method.upper()} {path}, got {status}"


def test_prompt_library_is_gone(as_role):
    client = as_role("rbac_user")
    assert client.get("/api/saved-questions").status_code == 404
    assert client.post("/api/saved-questions", json={"question": "How many rows?"}).status_code in (404, 405)
    assert not any(p.startswith("saved_questions:") for p in permissions.ALL_PERMISSIONS)


def test_user_works_with_their_own_data_but_not_someone_elses(as_role):
    owner = as_role("rbac_user")
    uploaded = owner.post("/api/catalog/upload", files=_csv(), data={"visibility": "everyone"})
    assert uploaded.status_code == 201, uploaded.text
    name = uploaded.json()["name"]
    assert owner.get(f"/api/explorer/{name}/export").status_code == 200

    other = as_role("rbac_user2")
    assert name in {d["name"] for d in other.get("/api/explorer/datasets").json()["datasets"]}
    assert other.get(f"/api/explorer/{name}/rows").status_code == 200
    assert other.patch(f"/api/catalog/{name}", json={"label": "Mine now"}).status_code == 403
    assert other.delete(f"/api/catalog/{name}").status_code == 403


def test_a_denied_upload_permission_makes_a_read_only_user(as_role):
    owner = as_role("rbac_user")
    name = owner.post("/api/catalog/upload", files=_csv(), data={"visibility": "everyone"}).json()["name"]
    assert as_role("rbac_user2").get("/api/session").status_code == 200  # creates the mirror record
    users.update_one({"username": "rbac_user2"},
                     {"$set": {"perm_denies": ["datasets:create", "exports:create", "monitors:manage"]}})
    reader = as_role("rbac_user2")
    assert reader.get(f"/api/explorer/{name}/rows").status_code == 200
    assert reader.post("/api/catalog/preview", files=_csv("v.csv")).status_code == 403
    assert reader.post("/api/catalog/upload", files=_csv("v.csv")).status_code == 403
    assert reader.get(f"/api/explorer/{name}/export").status_code == 403
    assert reader.post("/api/monitors", json={"name": "m", "collection": name, "op": "count",
                                              "comparator": ">", "threshold": 1}).status_code == 403


def test_private_upload_stays_private_from_every_role(as_role):
    owner = as_role("rbac_user")
    name = owner.post("/api/catalog/upload", files=_csv("rbac_private.csv")).json()["name"]
    for account in ("rbac_user2", "rbac_admin", "rbac_root"):
        client = as_role(account)
        assert name not in {d["name"] for d in client.get("/api/explorer/datasets").json()["datasets"]}, account
        assert client.get(f"/api/explorer/{name}/rows").status_code == 404, account


def test_admin_curates_shared_datasets(as_role):
    owner = as_role("rbac_user")
    name = owner.post("/api/catalog/upload", files=_csv("rbac_shared.csv"), data={"visibility": "everyone"}).json()["name"]
    staff = as_role("rbac_admin")
    project = staff.post("/api/projects", json={"name": "Rbac curated"}).json()
    assert staff.post(f"/api/projects/{project['id']}/datasets/{name}").status_code == 200
    assert staff.patch(f"/api/catalog/{name}", json={"label": "Curated"}).status_code == 200
    assert as_role("rbac_user2").patch(f"/api/catalog/{name}", json={"label": "No"}).status_code == 403
    assert as_role("rbac_admin").delete(f"/api/projects/{project['id']}").status_code == 200


# ---------------------------------------------------------------- privilege escalation

def test_admin_cannot_create_or_touch_admins_or_managers(as_role, mongo):
    admin_client = as_role("rbac_admin")
    # Promote someone to admin / manager: refused, and recorded as refused.
    for role in ("admin", "manager"):
        assert admin_client.patch("/api/admin/users/rbac_user", json={"role": role}).status_code == 403
    assert users.find_one({"username": "rbac_user"})["role"] == "user"
    assert mongo["audit_log"].find_one({"action": "user.role_change", "outcome": "denied", "actor": "rbac_admin"})
    # Change, suspend, reset or sign out another admin or a manager: refused.
    for target in ("rbac_admin2", "rbac_root"):
        assert admin_client.patch(f"/api/admin/users/{target}", json={"role": "user"}).status_code == 403
        assert admin_client.patch(f"/api/admin/users/{target}", json={"disabled": True}).status_code == 403
        assert admin_client.post(f"/api/admin/users/{target}/reset-link").status_code == 403
        assert admin_client.post(f"/api/admin/users/{target}/sessions/revoke").status_code == 403
        assert admin_client.get(f"/api/admin/users/{target}/sessions").status_code == 403
        assert admin_client.patch(f"/api/admin/users/{target}", json={"plan": "team"}).status_code == 403
    assert users.find_one({"username": "rbac_root"})["role"] == "manager"
    listed = {u["username"]: u for u in admin_client.get("/api/admin/users").json()["users"]}
    assert listed["rbac_user"]["manageable"] and not listed["rbac_root"]["manageable"]
    assert not listed["rbac_admin"]["manageable"]  # themselves
    assert admin_client.get("/api/admin/users").json()["assignable_roles"] == ["user"]


def test_admin_manages_users(as_role):
    admin_client = as_role("rbac_admin")
    assert admin_client.patch("/api/admin/users/rbac_user", json={"plan": "team"}).status_code == 200
    assert admin_client.patch("/api/admin/users/rbac_user", json={"disabled": True}).status_code == 200
    assert admin_client.patch("/api/admin/users/rbac_user", json={"disabled": False}).status_code == 200


def test_nobody_changes_their_own_role_or_overrides(as_role):
    root = as_role("rbac_root")
    assert root.patch("/api/admin/users/rbac_root", json={"role": "admin"}).json()["detail"]["code"] == "self_change"
    assert root.put("/api/admin/users/rbac_root/permissions", json={"grants": [], "denies": []}).status_code == 400
    assert root.patch("/api/admin/users/rbac_root", json={"disabled": True}).status_code == 400


def test_manager_manages_admins_and_managers(as_role, mongo):
    root = as_role("rbac_root")
    assert root.patch("/api/admin/users/rbac_user", json={"role": "admin"}).status_code == 200
    assert root.patch("/api/admin/users/rbac_user", json={"role": "user"}).status_code == 200
    assert root.patch("/api/admin/users/rbac_admin2", json={"disabled": True}).status_code == 200
    assert root.patch("/api/admin/users/rbac_admin2", json={"disabled": False}).status_code == 200
    assert root.get("/api/admin/users").json()["assignable_roles"] == list(permissions.ROLES)


def test_last_manager_cannot_be_removed(as_role):
    root = as_role("rbac_root")
    assert root.patch("/api/admin/users/rbac_root2", json={"role": "admin"}).status_code == 200
    staff = as_role("rbac_admin")  # an admin cannot touch the remaining manager anyway
    assert staff.patch("/api/admin/users/rbac_root", json={"disabled": True}).status_code == 403
    # Promote back, then the other manager removes the first while they are the only two.
    root = as_role("rbac_root")
    assert root.patch("/api/admin/users/rbac_root2", json={"role": "manager"}).status_code == 200
    other = as_role("rbac_root2")
    assert other.patch("/api/admin/users/rbac_root", json={"role": "admin"}).status_code == 200
    # Now rbac_root2 is the last manager: nobody is left who could demote them, and they cannot do it themselves.
    assert other.patch("/api/admin/users/rbac_root2", json={"role": "admin"}).status_code == 400


def test_forged_role_in_request_is_ignored(as_role):
    client = as_role("rbac_user")
    headers = {"X-Role": "manager", "X-User-Role": "manager"}
    assert client.get("/api/admin/users", headers=headers).status_code == 403
    assert client.get("/api/admin/users", params={"role": "manager"}).status_code == 403
    client.cookies.set("role", "manager")
    assert client.get("/api/admin/users").status_code == 403
    assert client.patch("/api/account/profile", json={"display_name": "V", "role": "manager"}).status_code == 200
    assert users.find_one({"username": "rbac_user"})["role"] == "user"


# ---------------------------------------------------------------- per-person overrides

def test_permission_overrides(as_role, mongo):
    person = as_role("rbac_user2")
    assert person.get("/api/session").status_code == 200  # first sign-in creates the mirror record
    assert person.get("/api/admin/audit").status_code == 403

    root = as_role("rbac_root")
    refused = root.put("/api/admin/users/rbac_user2/permissions", json={"grants": ["roles:manage"], "denies": []})
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "role_only"
    assert root.put("/api/admin/users/rbac_user2/permissions",
                    json={"grants": ["made:up"], "denies": []}).status_code == 400
    done = root.put("/api/admin/users/rbac_user2/permissions",
                    json={"grants": ["audit_logs:read"], "denies": ["chat:create"]})
    assert done.status_code == 200
    assert "audit_logs:read" in done.json()["permissions"] and "chat:create" not in done.json()["permissions"]
    event = mongo["audit_log"].find_one({"action": "permission.override", "target": "rbac_user2"})
    assert event["actor"] == "rbac_root" and event["details"]["grants"] == ["audit_logs:read"]

    person = as_role("rbac_user2")
    assert person.get("/api/admin/audit").status_code == 200
    assert person.post("/ask", json={"question": "How many companies?"}).status_code == 403
    assert person.get("/api/admin/users").status_code == 403  # only what was granted

    root = as_role("rbac_root")
    assert root.put("/api/admin/users/rbac_user2/permissions", json={"grants": [], "denies": []}).status_code == 200
    assert as_role("rbac_user2").get("/api/admin/audit").status_code == 403


def test_refused_actions_are_audited(as_role, mongo):
    as_role("rbac_user").get("/api/admin/users")
    event = mongo["audit_log"].find_one({"action": "access.denied", "actor": "rbac_user"})
    assert event["outcome"] == "denied" and event["target"] == "users:read" and event["category"] == "security"


def test_roles_matrix_endpoint(as_role):
    body = as_role("rbac_admin").get("/api/admin/roles").json()
    assert [r["id"] for r in body["roles"]] == list(permissions.ROLES)
    assert [r["label"] for r in body["roles"]] == ["User", "Admin", "Manager"]
    assert body["assignable_roles"] == ["user"] and body["can_override"] is False
    listed = {a["permission"] for r in body["resources"] for a in r["actions"]}
    assert listed == permissions.ALL_PERMISSIONS
