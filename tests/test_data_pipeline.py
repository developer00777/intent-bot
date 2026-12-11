"""Data card processing: originals kept unchanged, format from the bytes, staged jobs, retry, compare."""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend import admin, data_catalog, data_pipeline, projects
from backend.auth import users
from backend.db import db, invalidate_project_cache
from backend.schema_discovery import clear_schema_cache
from tests.authkit import create_user, sessions

OWNER = {"username": "carduploader", "password": "owner-password-123"}
OTHER = {"username": "cardneighbour", "password": "other-password-123"}
VIEWER = {"username": "cardviewer", "password": "viewer-password-123"}
READ_ONLY_DENIES = ["datasets:create", "datasets:update", "datasets:delete", "datasets:share",
                    "exports:create", "monitors:manage"]
CSV = "Company Name,Country,Revenue\nAcme,USA,$1.2M\nBeta,INDIA,300K\nGamma,CANADA,\n".encode()


@pytest.fixture()
def clients(mongo):
    import backend.main as main

    for account in (OWNER, OTHER, VIEWER):
        users.delete_many({"username": account["username"]})
        create_user(account["username"], account["password"], account["username"].title(), role="user")
    # A read-only user: a manager denied them uploading and exporting.
    users.update_one({"username": VIEWER["username"]}, {"$set": {"perm_denies": READ_ONLY_DENIES}})
    made = {}
    with TestClient(main.app) as owner, TestClient(main.app) as other, TestClient(main.app) as viewer:
        for client, account in ((owner, OWNER), (other, OTHER), (viewer, VIEWER)):
            assert client.post("/api/auth/login", json=account).status_code == 200
        made.update(owner=owner, other=other, viewer=viewer)
        yield made
    for doc in data_catalog.datasets.find({}, {"name": 1}):
        db[doc["name"]].drop()
    data_catalog.datasets.delete_many({})
    data_catalog.versions.delete_many({})
    data_pipeline.import_jobs.delete_many({})
    db[f"{data_pipeline.FILES_BUCKET}.files"].delete_many({})
    db[f"{data_pipeline.FILES_BUCKET}.chunks"].delete_many({})
    projects.catalog_meta.delete_many({})
    for account in (OWNER, OTHER, VIEWER):
        users.delete_many({"username": account["username"]})
        sessions.delete_many({"username": account["username"]})
    admin.audit_log.delete_many({})
    invalidate_project_cache()
    clear_schema_cache()


def upload(client, filename, content, **form):
    data = {"mode": "create", **{k: str(v) for k, v in form.items()}}
    return client.post("/api/catalog/upload", files={"file": (filename, io.BytesIO(content), "application/octet-stream")},
                       data=data)


def xlsx_bytes():
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["Company", "Seats"])
    sheet.append(["Acme", 10])
    sheet.append(["Beta", 25])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- format detection

@pytest.mark.parametrize("filename,content,fmt", [
    ("cards.csv", CSV, "csv"),
    ("cards.tsv", b"a\tb\n1\t2\n", "tsv"),
    ("cards.txt", b"a|b\n1|2\n", "txt"),
    ("cards.json", b'[{"a": 1}]', "json"),
    ("cards.jsonl", b'{"a": 1}\n{"a": 2}\n', "ndjson"),
])
def test_detect_format_accepts_real_tables(filename, content, fmt):
    assert data_pipeline.detect_format(filename, content)["format"] == fmt


def test_detect_format_reads_workbooks_from_their_bytes():
    assert data_pipeline.detect_format("cards.xlsx", xlsx_bytes())["format"] == "xlsx"


@pytest.mark.parametrize("filename,content,code,words", [
    ("scan.csv", b"%PDF-1.7\n...", "unsupported", "OCR"),
    ("photo.csv", b"\x89PNG\r\n\x1a\n\x00\x00", "unsupported", "image"),
    ("photo.xlsx", b"\xff\xd8\xff\xe0\x00\x10JFIF", "unsupported", "image"),
    ("legacy.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, "unsupported", ".xls"),
    ("blob.csv", b"abc\x00\x01\x02def", "unsupported", "binary"),
    ("cards.csv", None, "format_mismatch", "Rename it to .xlsx"),
    ("cards.xlsx", b"a,b\n1,2\n", "format_mismatch", "plain text"),
    ("report.pdf", b"%PDF-1.4", "unsupported", "OCR"),
])
def test_detect_format_refuses_what_is_not_a_table(filename, content, code, words):
    content = xlsx_bytes() if content is None else content
    with pytest.raises(Exception) as caught:
        data_pipeline.detect_format(filename, content)
    detail = caught.value.detail
    assert detail["code"] == code
    assert words in detail["message"]


def test_a_zip_that_is_not_a_workbook_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("notes.txt", "hello")
    with pytest.raises(Exception) as caught:
        data_pipeline.detect_format("cards.xlsx", out.getvalue())
    assert "ZIP archive" in caught.value.detail["message"]


def test_utf16_text_exports_are_read():
    text = "Company\tSeats\nAcme\t10\nBeta\t25\n"
    content = b"\xff\xfe" + text.encode("utf-16-le")
    assert data_pipeline.detect_format("cards.txt", content)["format"] == "txt"
    parsed = data_catalog.parse_upload("cards.txt", content)
    assert [c["name"] for c in parsed["columns"]][:2] == ["company", "seats"]
    assert parsed["documents"][0]["company"] == "Acme"


# ---------------------------------------------------------------- originals and jobs

def test_upload_keeps_the_original_and_records_every_stage(clients):
    response = upload(clients["owner"], "Cards.csv", CSV, name="cards")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["format"] == "csv"

    job = data_pipeline.import_jobs.find_one({"_id": body["job_id"]})
    assert job["status"] == "completed"
    assert [s["name"] for s in job["stages"]] == list(data_pipeline.STAGES)
    assert all(s["ms"] >= 0 for s in job["stages"])
    assert job["duration_ms"] >= 0 and job["format"] == "csv" and job["dataset"] == "cards"

    # The original is byte-for-byte what was uploaded; the standardized data is separate.
    original = clients["owner"].get("/api/catalog/cards/original")
    assert original.status_code == 200
    assert original.content == CSV
    assert "attachment" in original.headers["content-disposition"]
    assert db["cards"].find_one({"company_name": "Acme"})["country"] == "USA"

    meta = data_catalog.datasets.find_one({"name": "cards"})
    assert meta["format"] == "csv" and meta["original_file_id"] is not None
    assert data_catalog.versions.find_one({"name": "cards"})["file_id"] == meta["original_file_id"]


def test_replacing_keeps_earlier_originals_and_identical_files_are_stored_once(clients):
    assert upload(clients["owner"], "cards.csv", CSV, name="cards").status_code == 201
    newer = CSV + b"Delta,UK,5M\n"
    assert upload(clients["owner"], "cards.csv", newer, name="cards", mode="replace").status_code == 201
    assert clients["owner"].get("/api/catalog/cards/original").content == newer
    assert clients["owner"].get("/api/catalog/cards/original?version=1").content == CSV
    history = clients["owner"].get("/api/catalog/cards/versions").json()["versions"]
    assert [v["has_original"] for v in history] == [True, True]
    assert all("file_id" not in v for v in history)  # internal storage ids are never exposed

    assert upload(clients["owner"], "copy.csv", CSV, name="cards_copy", allow_duplicate="true").status_code == 201
    stored = db[f"{data_pipeline.FILES_BUCKET}.files"].count_documents({})
    assert stored == 2  # CSV once (shared by two datasets), newer once


def test_a_failed_import_says_where_it_stopped_and_can_be_retried(clients, monkeypatch):
    real = data_catalog._standardize
    calls = {"n": 0}

    def flaky(table):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk hiccup")
        return real(table)

    monkeypatch.setattr(data_catalog, "_standardize", flaky)
    owner = clients["owner"]
    with pytest.raises(RuntimeError):
        upload(owner, "cards.csv", CSV, name="cards")
    assert "cards" not in db.list_collection_names()  # nothing half-written

    jobs = owner.get("/api/catalog/jobs").json()["jobs"]
    failed = jobs[0]
    assert failed["status"] == "failed"
    assert failed["error"]["stage"] == "standardizing"
    assert failed["error"]["code"] == "internal_error"
    assert "disk hiccup" not in failed["error"]["message"]  # internals are not shown
    assert failed["retryable"] and failed["has_original"]

    # Someone else cannot see or retry it.
    assert all(job["id"] != failed["id"] for job in clients["other"].get("/api/catalog/jobs").json()["jobs"])
    assert clients["other"].post(f"/api/catalog/jobs/{failed['id']}/retry").status_code == 404

    retried = owner.post(f"/api/catalog/jobs/{failed['id']}/retry")
    assert retried.status_code == 201, retried.text
    assert retried.json()["rows_imported"] == 3
    assert db["cards"].count_documents({}) == 3

    after = {job["id"]: job for job in owner.get("/api/catalog/jobs").json()["jobs"]}
    assert after[failed["id"]]["retryable"] is False
    newest = after[retried.json()["job_id"]]
    assert newest["status"] == "completed" and newest["attempt"] == 2 and newest["retry_of"] == failed["id"]
    assert owner.post(f"/api/catalog/jobs/{failed['id']}/retry").status_code == 409
    assert owner.post(f"/api/catalog/jobs/{newest['id']}/retry").status_code == 409  # not failed

    actions = {doc["action"] for doc in admin.audit_log.find({})}
    assert {"dataset.import_failed", "dataset.import_retry", "dataset.upload"} <= actions


def test_validation_failures_are_recorded_against_the_validating_stage(clients):
    response = upload(clients["owner"], "cards.csv", b"%PDF-1.7 not a table", name="cards")
    assert response.status_code == 400
    assert "OCR" in response.json()["detail"]["message"]
    job = clients["owner"].get("/api/catalog/jobs?status=failed").json()["jobs"][0]
    assert job["error"]["stage"] == "validating" and job["error"]["code"] == "unsupported"


def test_viewers_cannot_upload_and_nothing_is_stored(clients):
    assert upload(clients["viewer"], "cards.csv", CSV, name="cards").status_code == 403
    assert data_pipeline.import_jobs.count_documents({}) == 0
    assert db[f"{data_pipeline.FILES_BUCKET}.files"].count_documents({}) == 0
    assert clients["viewer"].get("/api/catalog/jobs").status_code == 403


def test_original_vs_standardized(clients):
    assert upload(clients["owner"], "cards.csv", CSV, name="cards").status_code == 201
    body = clients["owner"].get("/api/catalog/cards/compare?rows=2").json()
    assert body["original"]["columns"] == ["Company Name", "Country", "Revenue"]
    assert body["original"]["rows"][0] == {"Company Name": "Acme", "Country": "USA", "Revenue": "$1.2M"}
    assert body["original"]["row_count"] == 3
    standardized = body["standardized"]
    assert [c["name"] for c in standardized["columns"]][:3] == ["company_name", "country", "revenue"]
    assert standardized["rows"][0]["company_name"] == "Acme"
    assert len(standardized["rows"]) == 2 and body["appended"] is False


def test_private_originals_stay_private(clients):
    assert upload(clients["owner"], "cards.csv", CSV, name="cards").status_code == 201
    assert clients["other"].get("/api/catalog/cards/original").status_code == 404
    assert clients["other"].get("/api/catalog/cards/compare").status_code == 404


def test_viewers_can_compare_shared_data_but_not_download_files(clients):
    assert upload(clients["owner"], "cards.csv", CSV, name="cards", visibility="everyone").status_code == 201
    assert clients["viewer"].get("/api/catalog/cards/compare").status_code == 200
    assert clients["viewer"].get("/api/catalog/cards/original").status_code == 403
    assert clients["other"].get("/api/catalog/cards/original").status_code == 200  # users may export


def test_deleting_a_dataset_removes_its_originals_but_not_shared_ones(clients):
    owner = clients["owner"]
    assert upload(owner, "cards.csv", CSV, name="cards").status_code == 201
    assert upload(owner, "copy.csv", CSV, name="cards_copy", allow_duplicate="true").status_code == 201
    assert upload(owner, "solo.csv", b"a,b\n1,2\n", name="solo").status_code == 201
    files = db[f"{data_pipeline.FILES_BUCKET}.files"]
    assert files.count_documents({}) == 2

    assert owner.delete("/api/catalog/solo").status_code == 200
    assert files.count_documents({}) == 1
    assert owner.delete("/api/catalog/cards").status_code == 200
    assert files.count_documents({}) == 1  # still used by cards_copy
    assert owner.get("/api/catalog/cards_copy/original").content == CSV
    assert owner.delete("/api/catalog/cards_copy").status_code == 200
    assert files.count_documents({}) == 0
    assert db[f"{data_pipeline.FILES_BUCKET}.chunks"].count_documents({}) == 0
    assert data_pipeline.import_jobs.count_documents({}) == 0
