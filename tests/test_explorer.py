"""Data explorer: full-row browsing, profile, safe edits with undo, exports, access."""

import io
import json

import pytest

from backend import admin, data_catalog, explorer
from backend.auth import users
from tests.authkit import create_user, sessions
from backend.db import db

ROWS = ["Company,Country,Employees,Revenue (USD),Contact Email"]
BIG = '"10,001+"'  # quoted: the comma is part of the value
ROWS += [f"Co {i},{'USA' if i % 3 == 0 else 'India'},{BIG if i % 5 == 0 else '51-200'},{i * 1000},"
         f"person{i}@example.com" for i in range(1, 121)]
CSV = ("\n".join(ROWS) + "\n").encode()
OTHER = {"username": "explorer_other", "password": "other-password-123"}


@pytest.fixture()
def owner(logged_in, user, app_client):
    users.delete_many({"username": OTHER["username"]})
    create_user(OTHER["username"], OTHER["password"], "Other")
    response = logged_in.post("/api/catalog/upload", files={"file": ("Sample CRM.csv", io.BytesIO(CSV), "text/csv")})
    assert response.status_code == 201, response.text
    yield logged_in
    for doc in data_catalog.datasets.find({}, {"name": 1}):
        db[doc["name"]].drop()
    data_catalog.datasets.delete_many({})
    explorer.edits.delete_many({})
    users.delete_many({"username": OTHER["username"]})
    sessions.delete_many({"username": OTHER["username"]})
    admin.audit_log.delete_many({})


def as_other(client):
    client.cookies.clear()
    assert client.post("/api/auth/login", json=OTHER).status_code == 200


def test_lists_readable_datasets(owner):
    body = owner.get("/api/explorer/datasets").json()
    names = {d["name"]: d for d in body["datasets"]}
    assert names["sample_crm"]["rows"] == 120
    assert names["sample_crm"]["can_edit"] is True
    assert names["span_companies"]["can_edit"] is False


def test_all_rows_are_reachable_with_paging(owner):
    first = owner.get("/api/explorer/sample_crm/rows", params={"size": 50}).json()
    assert first["total"] == 120 and first["pages"] == 3 and len(first["rows"]) == 50
    last = owner.get("/api/explorer/sample_crm/rows", params={"size": 50, "page": 3}).json()
    assert len(last["rows"]) == 20
    seen = {r["_rid"] for r in first["rows"]} | {r["_rid"] for r in last["rows"]}
    assert len(seen) == 70
    names = [c["name"] for c in first["columns"]]
    assert names[:4] == ["company", "country", "employees", "revenue_usd"]
    assert "employees_num" in names  # derived twin is listed and flagged
    assert next(c for c in first["columns"] if c["name"] == "employees_num")["derived"] is True


def test_search_filter_and_sort(owner):
    body = owner.get("/api/explorer/sample_crm/rows", params={"q": "co 11"}).json()
    assert {r["company"] for r in body["rows"]} == {"Co 11", "Co 110", "Co 111", "Co 112", "Co 113", "Co 114",
                                                    "Co 115", "Co 116", "Co 117", "Co 118", "Co 119"}
    filters = json.dumps([{"column": "country", "op": "eq", "value": "USA"},
                          {"column": "employees_num", "op": "gte", "value": "10001"}])
    body = owner.get("/api/explorer/sample_crm/rows",
                     params={"filters": filters, "sort": "revenue_usd", "dir": "desc"}).json()
    # Multiples of 15 up to 120: 15, 30, ..., 120.
    assert body["total"] == 8
    assert [r["revenue_usd"] for r in body["rows"]][:2] == [120000, 105000]


def test_bad_filters_and_sorts_are_rejected(owner):
    assert owner.get("/api/explorer/sample_crm/rows", params={"sort": "nope"}).status_code == 400
    bad = json.dumps([{"column": "country", "op": "$where", "value": "1"}])
    assert owner.get("/api/explorer/sample_crm/rows", params={"filters": bad}).status_code == 400
    assert owner.get("/api/explorer/sample_crm/rows", params={"filters": "{not json"}).status_code == 400


def test_profile_reports_types_fill_and_stats(owner):
    body = owner.get("/api/explorer/sample_crm/profile").json()
    cols = {c["name"]: c for c in body["columns"]}
    assert body["rows"] == 120 and body["sampled"] is False
    assert cols["country"]["distinct"] == 2
    assert cols["country"]["top"][0] == {"value": "India", "count": 80}
    assert cols["revenue_usd"]["stats"]["min"] == 1000 and cols["revenue_usd"]["stats"]["max"] == 120000
    assert cols["contact_email"]["pii"] is True


def test_edit_cell_validates_type_and_undoes(owner):
    page = owner.get("/api/explorer/sample_crm/rows", params={"size": 1}).json()
    rid = page["rows"][0]["_rid"]
    assert owner.patch(f"/api/explorer/sample_crm/rows/{rid}",
                       json={"column": "revenue_usd", "value": "lots"}).status_code == 422
    assert owner.patch(f"/api/explorer/sample_crm/rows/{rid}",
                       json={"column": "employees_num", "value": 5}).status_code == 422
    edited = owner.patch(f"/api/explorer/sample_crm/rows/{rid}", json={"column": "employees", "value": "1,000+"})
    assert edited.status_code == 200, edited.text
    row = edited.json()["row"]
    assert row["employees"] == "1,000+" and row["employees_num"] == 1000  # twin refreshed
    history = owner.get("/api/explorer/sample_crm/history").json()["edits"]
    assert history[0]["old"] == "51-200" and history[0]["new"] == "1,000+"
    undone = owner.post("/api/explorer/sample_crm/undo").json()
    assert undone["row"]["employees"] == "51-200" and undone["row"]["employees_num"] == 51
    assert owner.post("/api/explorer/sample_crm/undo").status_code == 404


def test_builtin_datasets_are_read_only(owner):
    rid = owner.get("/api/explorer/span_companies/rows", params={"size": 1}).json()["rows"][0]["_rid"]
    response = owner.patch(f"/api/explorer/span_companies/rows/{rid}", json={"column": "country", "value": "X"})
    assert response.status_code == 403


def test_private_data_is_invisible_to_others_and_pii_masked_when_shared(owner, app_client):
    as_other(app_client)
    assert app_client.get("/api/explorer/sample_crm/rows").status_code == 404
    assert app_client.get("/api/explorer/sample_crm/export").status_code == 404
    # The owner shares it: readable, PII masked, not editable.
    app_client.cookies.clear()
    assert app_client.post("/api/auth/login", json={"username": "tester", "password": "correct-horse-battery"}).status_code == 200
    assert app_client.patch("/api/catalog/sample_crm", json={"visibility": "everyone"}).status_code == 200
    as_other(app_client)
    body = app_client.get("/api/explorer/sample_crm/rows", params={"size": 5}).json()
    assert body["can_edit"] is False and body["masked"] is True
    assert all("***@" in str(r.get("contact_email")) for r in body["rows"])
    rid = body["rows"][0]["_rid"]
    assert app_client.patch(f"/api/explorer/sample_crm/rows/{rid}",
                            json={"column": "country", "value": "X"}).status_code == 403


def test_export_csv_and_xlsx_respect_filters_and_neutralise_formulas(owner):
    rid = owner.get("/api/explorer/sample_crm/rows", params={"size": 1}).json()["rows"][0]["_rid"]
    owner.patch(f"/api/explorer/sample_crm/rows/{rid}", json={"column": "company", "value": "=HYPERLINK(\"x\")"})
    filters = json.dumps([{"column": "country", "op": "eq", "value": "USA"}])
    csv_body = owner.get("/api/explorer/sample_crm/export", params={"filters": filters, "columns": "company,country"})
    assert csv_body.status_code == 200
    lines = csv_body.content.decode("utf-8-sig").strip().splitlines()
    assert lines[0] == "company,country" and len(lines) == 41
    full = owner.get("/api/explorer/sample_crm/export").content.decode("utf-8-sig")
    assert "'=HYPERLINK" in full
    xlsx = owner.get("/api/explorer/sample_crm/export", params={"format": "xlsx"})
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"


def test_edit_history_is_not_queryable_by_the_chatbot(owner):
    from backend.db import business_collection_names

    assert "app_dataset_edits" not in business_collection_names(scoped=False)
