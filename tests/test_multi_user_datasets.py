"""Multi-user datasets: analysts upload, uploads are private, owners manage them."""

import io

import pytest

from backend import admin, data_catalog, projects
from backend.auth import users
from tests.authkit import create_user, sessions
from backend.db import db

CSV = b"Region,Units\nNorth,10\nSouth,7\n"
OTHER = {"username": "other_analyst", "password": "other-password-123"}
BOSS = {"username": "multi_boss", "password": "boss-password-1234"}


def _file(name="Team Sales.csv"):
    return {"file": (name, io.BytesIO(CSV), "text/csv")}


@pytest.fixture()
def people(app_client, user):
    for who, role in ((OTHER, "user"), (BOSS, "admin")):
        users.delete_many({"username": who["username"]})
        create_user(who["username"], who["password"], who["username"], role=role)
    yield
    for doc in data_catalog.datasets.find({}, {"name": 1}):
        db[doc["name"]].drop()
    data_catalog.datasets.delete_many({})
    projects.projects.delete_many({"_id": "shared-team"})
    for who in (OTHER, BOSS):
        users.delete_many({"username": who["username"]})
        sessions.delete_many({"username": who["username"]})
    admin.audit_log.delete_many({})


def login(client, who):
    client.cookies.clear()
    assert client.post("/api/auth/login", json=who).status_code == 200


def visible(client):
    return {c["name"] for c in client.get("/api/catalog").json()["collections"]}


def test_analyst_upload_is_private_until_shared(app_client, user, people):
    login(app_client, user)
    created = app_client.post("/api/catalog/upload", files=_file())
    assert created.status_code == 201, created.text
    assert created.json()["visibility"] == "private"
    mine = visible(app_client)
    assert "team_sales" in mine
    item = next(c for c in app_client.get("/api/catalog").json()["collections"] if c["name"] == "team_sales")
    assert item["can_manage"] is True

    login(app_client, OTHER)
    assert "team_sales" not in visible(app_client)
    assert "team_sales" not in projects.allowed_collections({"username": OTHER["username"], "role": "user"})
    # Not even its existence leaks.
    assert app_client.delete("/api/catalog/team_sales").status_code == 404

    login(app_client, BOSS)
    assert "team_sales" in visible(app_client)

    login(app_client, user)
    assert app_client.patch("/api/catalog/team_sales", json={"visibility": "everyone"}).status_code == 200
    login(app_client, OTHER)
    assert "team_sales" in visible(app_client)
    # Shared means readable, not editable.
    assert app_client.delete("/api/catalog/team_sales").status_code == 403
    assert app_client.post("/api/catalog/upload", files=_file(), data={"mode": "replace"}).status_code == 403


def test_only_admins_assign_projects(app_client, user, people):
    login(app_client, BOSS)
    assert app_client.post("/api/projects", json={"id": "shared-team", "name": "Shared team"}).status_code in (200, 201)
    login(app_client, user)
    response = app_client.post("/api/catalog/upload", files=_file(), data={"project": "shared-team"})
    assert response.status_code == 403


def test_admin_uploads_are_private_by_default(app_client, user, people):
    # Hardening: private by default for every uploader; sharing is an explicit choice.
    login(app_client, BOSS)
    body = app_client.post("/api/catalog/upload", files=_file("Board Pack.csv")).json()
    assert body["visibility"] == "private"
    login(app_client, OTHER)
    assert "board_pack" not in visible(app_client)
    login(app_client, BOSS)
    assert app_client.patch("/api/catalog/board_pack", json={"visibility": "everyone"}).status_code == 200
    login(app_client, OTHER)
    assert "board_pack" in visible(app_client)


def test_upload_quota_for_analysts(app_client, user, people, monkeypatch):
    monkeypatch.setattr(data_catalog, "MAX_USER_DATASETS", 1)
    login(app_client, user)
    assert app_client.post("/api/catalog/upload", files=_file("First.csv")).status_code == 201
    response = app_client.post("/api/catalog/upload", files=_file("Second.csv"))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "quota"
