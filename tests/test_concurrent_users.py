"""Several people using the app at the same moment never see each other's data.

Three people (a boss, a manager and a team lead) each upload a private dataset
with different numbers, then fire requests in parallel threads, interleaved.
Every response must contain only that person's own data and conversations.
The per-request dataset scope (a context variable) is checked the same way.
"""

import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import data_catalog, schema_discovery, threads
from backend.auth import users
from tests.authkit import create_user, sessions
from backend.db import business_collection_names, db, project_scope

PEOPLE = {
    "boss_k": ("boss-password-123", "Boss Plan.csv", "boss_plan", 1000),
    "manager_k": ("manager-password-12", "Manager Plan.csv", "manager_plan", 2000),
    "lead_k": ("lead-password-1234", "Lead Plan.csv", "lead_plan", 3000),
}


@pytest.fixture()
def three_people(app_client):
    import backend.main as main

    clients = {}
    for name, (password, filename, _, base) in PEOPLE.items():
        users.delete_many({"username": name})
        create_user(name, password, name.title(), role="user")
        client = TestClient(main.app)
        assert client.post("/api/auth/login", json={"username": name, "password": password}).status_code == 200
        csv = f"region,revenue\nNorth,{base}\nSouth,{base + 1}\n".encode()
        upload = client.post("/api/catalog/upload", files={"file": (filename, io.BytesIO(csv), "text/csv")})
        assert upload.status_code == 201, upload.text
        client.post("/api/threads/create", json={"messages": [{"id": "m1", "role": "user", "content": f"{name} thread"}]})
        clients[name] = client
    yield clients
    for name, (_, _, collection, _) in PEOPLE.items():
        db[collection].drop()
        data_catalog.datasets.delete_many({"name": collection})
        threads.threads.delete_many({"username": name})
        users.delete_many({"username": name})
        sessions.delete_many({"username": name})


def _check(name, client):
    _, _, collection, base = PEOPLE[name]
    others = {c for n, (_, _, c, _) in PEOPLE.items() if n != name}
    names = {d["name"] for d in client.get("/api/explorer/datasets").json()["datasets"]}
    assert collection in names and not names & others, (name, names)
    rows = client.get(f"/api/explorer/{collection}/rows").json()["rows"]
    assert sorted(r["revenue"] for r in rows) == [base, base + 1], (name, rows)
    for other in others:
        assert client.get(f"/api/explorer/{other}/rows").status_code in (403, 404)
    titles = {t["title"] for t in client.get("/api/threads/get").json()["threads"]}
    assert titles == {f"{name} thread"}, (name, titles)
    return name


def test_parallel_requests_stay_with_their_own_person(three_people):
    jobs = [name for _ in range(8) for name in PEOPLE]  # interleaved: boss, manager, lead, boss, ...
    with ThreadPoolExecutor(max_workers=9) as pool:
        done = list(pool.map(lambda n: _check(n, three_people[n]), jobs))
    assert len(done) == len(jobs)


def test_dataset_scope_is_per_request_under_concurrency(three_people):
    scopes = {name: {collection} for name, (_, _, collection, _) in PEOPLE.items()}

    def work(name):
        with project_scope(scopes[name]):
            for _ in range(20):
                assert set(business_collection_names()) <= scopes[name]
                assert set(schema_discovery.get_schema()) <= scopes[name]
        return True

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(work, [n for _ in range(6) for n in PEOPLE]))
