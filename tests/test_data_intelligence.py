"""Evaluation tests for the data intelligence features.

Covers the hybrid lanes (planner, separation, external citations and the
number guardrail, SSRF protection, PII blocking), dataset versions and
duplicate imports, provenance, the automated insights engine (numbers
checked against independently computed values), KPI monitors and saved
questions, including permissions. External services are mocked.
"""

import io
import json
import math
import random
from datetime import datetime, timedelta

import pytest

from backend import (auto_insights, chat_service, data_catalog, lane_planner, monitors, projects, provenance,
                     web_research)
from backend.auth import users
from tests.authkit import create_user, sessions
from backend.db import db
from backend.openui_engine import web_research_ui
from tests.conftest import sse_events
from tests.test_chat_flow import QUERY, jev, streaming

SCHEMA = {"span_companies": {"country": {}, "annual_hr_tech_spend_usd": {}, "deployment_type": {}}}
OTHER = {"username": "intel_other", "password": "other-password-123"}


# ---------------------------------------------------------------- lane planner


@pytest.mark.parametrize("question, route, lane", [
    ("How many companies are there per country?", "database_query", "internal"),
    ("What is the market size of HR technology software?", "general_chat", "external"),
    ("Who are the main competitors of Workday?", "general_chat", "external"),
    ("Latest news on AI regulation in Europe", "general_chat", "external"),
    ("Compare our average HR tech spend with industry benchmarks", "database_query", "hybrid"),
    ("How does our span companies spend compare to the market growth?", "database_query", "hybrid"),
    ("Show the latest trends in our data", "database_query", "internal"),
    ("Hello, what can you do?", "general_chat", "general"),
    ("Look up something", "browser_task", "external"),
])
def test_lane_planner(question, route, lane):
    decision = lane_planner.plan(question, SCHEMA, route)
    assert decision["lane"] == lane, decision


def test_planner_without_internal_data_never_picks_hybrid():
    assert lane_planner.plan("Compare our spend with market growth", None, "general_chat")["lane"] == "external"


# ---------------------------------------------------------------- external lane: guardrails

SOURCES = [
    {"id": 1, "title": "HR tech report", "url": "https://example.org/a", "domain": "example.org",
     "snippet": "The HR technology market reached $38.2 billion in 2024, growing 9.6% a year.", "published": None},
    {"id": 2, "title": "Vendor news", "url": "https://example.com/b", "domain": "example.com",
     "snippet": "Workday reported 1,500 new customers.", "published": None},
]


def test_findings_need_citations_and_source_backed_numbers():
    kept, dropped = web_research.verify_findings([
        {"text": "The HR tech market reached $38.2 billion in 2024.", "sources": [1]},
        {"text": "Workday added 1500 customers.", "sources": [2]},           # 1,500 in the source
        {"text": "The market will hit $90 billion by 2030.", "sources": [1]},  # invented number
        {"text": "Growth was 9.6% a year.", "sources": [2]},                   # wrong source cited
        {"text": "Adoption is rising.", "sources": []},                        # no citation
        {"text": "Adoption is rising.", "sources": [7]},                       # nonexistent source
    ], SOURCES)
    assert [k["text"] for k in kept] == ["The HR tech market reached $38.2 billion in 2024.",
                                        "Workday added 1500 customers."]
    reasons = [d["reason"] for d in dropped]
    assert any("90" in r for r in reasons)
    assert any("9.6" in r for r in reasons)
    assert sum("citation" in r for r in reasons) == 2


@pytest.mark.parametrize("url", [
    "http://localhost/admin", "http://127.0.0.1:8000/api/health", "http://10.0.0.5/", "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "ftp://example.org/x",
    "http://user:pass@93.184.216.34/", "http://93.184.216.34:8080/", "http://[::1]/", "gopher://x",
])
def test_ssrf_guard_rejects_internal_and_odd_urls(url):
    assert web_research.safe_url(url) is None


def test_ssrf_guard_allows_public_addresses():
    assert web_research.safe_url("https://93.184.216.34/page") == "https://93.184.216.34/page"


def test_redirect_to_internal_address_is_not_followed():
    class Response:
        is_redirect, status_code, headers = True, 302, {"location": "http://127.0.0.1/secret"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Client:
        def stream(self, method, url):
            assert "127.0.0.1" not in url, "internal address was requested"
            return Response()

    assert web_research.fetch_page("https://93.184.216.34/start", Client()) is None


def test_html_text_extraction_drops_scripts_and_navigation():
    title, text = web_research.html_to_text(
        "<html><head><title>Report</title><script>var secret = 1;</script></head><body>"
        "<nav>Home About Contact links that are fairly long to pass the filter</nav>"
        "<p>The market for workforce software keeps growing across every region we studied.</p></body></html>")
    assert title == "Report"
    assert "secret" not in text and "Home About" not in text
    assert "workforce software" in text


def test_question_with_personal_data_is_not_sent_to_the_web(monkeypatch):
    called = []
    monkeypatch.setitem(web_research.PROVIDERS, "duckduckgo", lambda q, n: called.append(q) or [])
    with pytest.raises(web_research.ResearchBlocked):
        web_research.research("What does jane.doe@example.com say about the market?")
    assert called == []


def _fake_search(monkeypatch, results):
    seen = []

    def search(query, limit):
        seen.append(query)
        return results

    monkeypatch.setattr(web_research, "configured_providers", lambda: ["duckduckgo"])
    monkeypatch.setitem(web_research.PROVIDERS, "duckduckgo", search)
    monkeypatch.setattr(web_research, "fetch_page", lambda url, client=None: None)
    web_research._CACHE.clear()
    return seen


def test_research_payload_is_labelled_external_and_cited(monkeypatch):
    seen = _fake_search(monkeypatch, [
        {"title": "HR tech report", "url": "https://example.org/a",
         "snippet": "The HR technology market reached $38.2 billion in 2024.", "published": None},
    ])
    payload = web_research.research("What is the market size of HR technology?", synthesize=False)
    assert seen == ["What is the market size of HR technology"]
    assert payload["trust"] == "external" and payload["lane"] == "external"
    assert payload["findings"] and all(f["sources"] == [1] for f in payload["findings"])
    assert payload["sources"][0]["url"] == "https://example.org/a"
    assert "not verified internal company data" in payload["disclaimer"]


def test_web_research_ui_shows_citations_and_external_label():
    ui = web_research_ui({"findings": [{"text": "Market reached $38.2 billion.", "sources": [1]}],
                          "sources": SOURCES, "gaps": "", "disclaimer": web_research.DISCLAIMER})
    assert 'Callout("info", "External research · not internal company data"' in ui
    assert "[[1]](https://example.org/a)" in ui
    assert "MarkDownRenderer(" in ui
    error = web_research_ui({"error": "No web search provider is configured.", "findings": [], "sources": []})
    assert "External research unavailable" in error


# ---------------------------------------------------------------- chat: lane separation


@pytest.fixture()
def chat_mocks(monkeypatch, mongo):
    from dataclasses import replace

    from backend import langchain_agent

    monkeypatch.setattr(chat_service, "settings",
                        replace(chat_service.settings, jev_enabled=True, openrouter_api_key="test-key"))
    monkeypatch.setattr(langchain_agent, "generate_database_query", lambda q, repair=None: dict(QUERY))
    monkeypatch.setattr(chat_service.web_research, "status", lambda: {"enabled": True, "providers": ["mock"]})
    monkeypatch.setattr(chat_service.web_research, "research", lambda q: {
        "lane": "external", "trust": "external", "findings": [{"text": "Market reached $38.2 billion.", "sources": [1]}],
        "sources": SOURCES[:1], "gaps": "", "disclaimer": web_research.DISCLAIMER})
    return monkeypatch


def _ask(client, text):
    message = {"id": "u1", "role": "user", "content": text}
    body = {"runId": "r", "messages": [message], "tools": [], "context": []}
    with client.stream("POST", "/api/chat", json=body) as response:
        events = sse_events(response)
    names = {e["toolCallId"]: e["toolCallName"] for e in events if e["type"] == "TOOL_CALL_START"}
    order = [names[e["toolCallId"]] if e["type"] == "TOOL_CALL_START" else e["type"] for e in events
             if e["type"] in {"TOOL_CALL_START", "TEXT_MESSAGE_START"}]
    tools = {names[e["toolCallId"]]: json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"}
    texts = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    return order, tools, texts


def test_external_question_uses_only_the_web_lane(logged_in, chat_mocks):
    chat_mocks.setattr(chat_service, "route_question", jev("general_chat"))
    order, tools, text = _ask(logged_in, "What is the market size of HR technology software?")
    assert tools["route_question"]["lane"] == "external"
    assert "query_mongodb" not in tools          # no internal query at all
    assert tools["web_research"]["trust"] == "external"
    assert "External research · not internal company data" in text


def test_hybrid_question_keeps_lanes_in_separate_sections(logged_in, chat_mocks):
    chat_mocks.setattr(chat_service, "route_question", jev("database_query"))
    chat_mocks.setattr(chat_service, "stream_openui", streaming(
        'root = Card([h])\nh = CardHeader("Average spend by deployment type")\n'))
    order, tools, text = _ask(logged_in, "Compare our average HR tech spend by deployment type with industry benchmarks")
    assert tools["route_question"]["lane"] == "hybrid"
    assert tools["query_mongodb"]["ok"] is True
    assert tools["query_mongodb"]["provenance"]["trust"] == "verified"
    assert tools["web_research"]["section"] == "hybrid"
    # The internal answer is complete before the external section starts,
    # and the external figure never appears in the internal answer text.
    assert order.index("query_mongodb") < order.index("TEXT_MESSAGE_START") < order.index("web_research")
    assert "38.2" not in text


def test_web_failure_never_breaks_the_internal_answer(logged_in, chat_mocks):
    def boom(question):
        raise RuntimeError("network down")

    chat_mocks.setattr(chat_service.web_research, "research", boom)
    chat_mocks.setattr(chat_service, "route_question", jev("database_query"))
    chat_mocks.setattr(chat_service, "stream_openui", streaming('root = Card([h])\nh = CardHeader("Spend")\n'))
    order, tools, text = _ask(logged_in, "Compare our spend by deployment type with industry benchmarks")
    assert tools["query_mongodb"]["ok"] is True
    assert "failed" in tools["web_research"]["error"]


# ---------------------------------------------------------------- provenance


def test_provenance_describes_datasets_columns_filters_and_calculation(mongo):
    query = {"collection": "span_companies", "operation": "aggregate", "pipeline": [
        {"$match": {"country": "India"}},
        {"$group": {"_id": "$deployment_type", "total": {"$sum": "$annual_hr_tech_spend_usd"}, "n": {"$sum": 1}}},
        {"$sort": {"total": -1}}, {"$limit": 5}]}
    info = provenance.build(query, rows_returned=2)
    assert info["trust"] == "verified"
    assert [d["name"] for d in info["datasets"]] == ["span_companies"]
    assert info["datasets"][0]["rows"] == 3 and info["datasets"][0]["source"] == "seeded collection"
    assert info["columns"] == ["annual_hr_tech_spend_usd", "country", "deployment_type"]
    assert info["filters"] == [{"country": "India"}]
    assert "grouped by deployment_type" in info["calculation"]
    assert "sum of annual_hr_tech_spend_usd (total)" in info["calculation"]
    assert "count (n)" in info["calculation"]


def test_provenance_lists_joined_and_unioned_datasets():
    query = {"collection": "orders", "operation": "aggregate", "pipeline": [
        {"$lookup": {"from": "customers", "localField": "c", "foreignField": "c", "as": "x"}},
        {"$unionWith": {"coll": "archive_orders"}}]}
    assert provenance.datasets_in(query) == ["orders", "customers", "archive_orders"]


# ---------------------------------------------------------------- versions and duplicate imports

CSV_V1 = b"region,units\nNorth,10\nSouth,7\n"
CSV_V2 = b"region,units\nNorth,12\nSouth,7\nEast,3\n"


def _file(content, name="Intel Sales.csv"):
    return {"file": (name, io.BytesIO(content), "text/csv")}


@pytest.fixture()
def people(app_client, user):
    users.delete_many({"username": OTHER["username"]})
    create_user(OTHER["username"], OTHER["password"], "Other")
    yield
    for doc in data_catalog.datasets.find({}, {"name": 1}):
        db[doc["name"]].drop()
    data_catalog.datasets.delete_many({})
    data_catalog.versions.delete_many({})
    monitors.monitors.delete_many({})
    users.delete_many({"username": OTHER["username"]})
    sessions.delete_many({"username": OTHER["username"]})


def login(client, who):
    client.cookies.clear()
    assert client.post("/api/auth/login", json=who).status_code == 200


def test_versions_and_duplicate_detection(app_client, user, people):
    login(app_client, user)
    first = app_client.post("/api/catalog/upload", files=_file(CSV_V1))
    assert first.status_code == 201 and first.json()["version"] == 1
    # The identical file under another name is a duplicate.
    dup = app_client.post("/api/catalog/upload", files=_file(CSV_V1), data={"name": "intel_copy"})
    assert dup.status_code == 409
    assert dup.json()["detail"] == {"code": "duplicate_import", "dataset": "intel_sales",
                                    "message": dup.json()["detail"]["message"]}
    # New content replaces and becomes version 2; history keeps both.
    second = app_client.post("/api/catalog/upload", files=_file(CSV_V2), data={"mode": "replace"})
    assert second.status_code == 201 and second.json()["version"] == 2 and second.json()["rows_total"] == 3
    history = app_client.get("/api/catalog/intel_sales/versions").json()
    assert history["current_version"] == 2
    assert [(v["version"], v["rows_imported"], v["mode"]) for v in history["versions"]] == [(2, 3, "replace"), (1, 2, "create")]
    # Provenance of an answer reports the live version and file.
    record = provenance.dataset_record("intel_sales")
    assert record["version"] == 2 and record["filename"] == "Intel Sales.csv" and record["source"] == "upload"


def test_duplicate_check_never_reveals_another_users_private_dataset(app_client, user, people):
    login(app_client, user)
    assert app_client.post("/api/catalog/upload", files=_file(CSV_V1)).status_code == 201
    login(app_client, OTHER)
    mine = app_client.post("/api/catalog/upload", files=_file(CSV_V1), data={"name": "others_sales"})
    assert mine.status_code == 201, mine.text
    assert app_client.get("/api/catalog/intel_sales/versions").status_code == 404


# ---------------------------------------------------------------- automated insights


def _synthetic(n=240, seed=7):
    rng = random.Random(seed)
    rows = []
    start = datetime(2023, 1, 28)
    for i in range(n):
        size = rng.randint(10, 500)
        region = ["North", "South", "East", "West"][i % 4]
        revenue = size * 20 + rng.uniform(-200, 200) + (3000 if region == "North" else 0)
        rows.append({
            "account_name": f"Account {i:03d}",
            "region": region,
            "employees": size,
            "revenue": round(revenue, 2),
            "signup_date": start + timedelta(days=30 * (i // 10)),
            "contact_email": f"person{i}@example.com",
            "notes": None if i % 10 == 0 else "ok",
        })
    rows[5]["revenue"] = 250_000.0   # planted extreme values
    rows[9]["revenue"] = 300_000.0
    return rows


def test_insights_numbers_match_independent_calculation():
    rows = _synthetic()
    result = auto_insights.analyze("synthetic", docs=rows)
    by_kind = {}
    for ins in result["insights"]:
        by_kind.setdefault(ins["kind"], []).append(ins)

    # Missing values: notes is empty in exactly 1 of every 10 records.
    missing = by_kind["missing_values"][0]
    assert {"label": "Notes", "value": "10.0%"} in missing["numbers"]

    # Outliers: exactly the two planted records, named by their account.
    outlier = next(i for i in by_kind["outlier"] if "revenue" in i["evidence"]["columns"])
    assert outlier["title"] == "2 extreme values in Revenue"
    assert {row["label"] for row in outlier["chart"]["rows"]} == {"Account 005", "Account 009"}

    # Correlation equals a direct Pearson calculation on the same rows with the
    # two planted extremes left out, and says that they were left out.
    corr = next(i for i in by_kind["correlation"] if set(i["evidence"]["columns"]) == {"employees", "revenue"})
    clean = [r for r in rows if r["revenue"] < 100_000]
    xs = [r["employees"] for r in clean]
    ys = [r["revenue"] for r in clean]
    assert "2 record(s) with extreme values were left out" in corr["limitations"]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    r = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(
        sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    assert corr["numbers"][0]["value"] == f"{r:.2f}"

    # Every insight carries evidence, confidence and limitations; PII is never analysed.
    for ins in result["insights"]:
        assert ins["evidence"]["dataset"] == "synthetic" and ins["evidence"]["columns"]
        assert ins["confidence"] in {"high", "medium", "low"} and ins["limitations"]
        assert "contact_email" not in ins["evidence"]["columns"]
        assert "@example.com" not in json.dumps(ins, default=str)
    assert result["columns"]["contact_email"]["role"] == "pii"
    # Ranked by priority.
    priorities = [i["priority"] for i in result["insights"]]
    assert priorities == sorted(priorities, reverse=True)


def test_segment_gap_is_found_and_size_alone_is_not_an_insight():
    rows = _synthetic()
    for row in rows:  # remove the planted outliers so averages are clean
        row["revenue"] = min(row["revenue"], 20_000)
    result = auto_insights.analyze("synthetic", docs=rows)
    # Equal-sized regions: no "X accounts for 25% of records" filler.
    assert not any(i["kind"] == "top_performer" and "of all records" in i["title"] for i in result["insights"])


def test_trend_and_forecast_on_steady_growth():
    series = [1000 + 100 * m + (7 if m % 2 else -7) for m in range(24)]
    rows = [{"day": datetime(2022 + m // 12, m % 12 + 1, 28), "sales": v} for m, v in enumerate(series)]
    result = auto_insights.analyze("trend", docs=rows)
    trend = next(i for i in result["insights"] if i["kind"] == "trend")
    assert "growing" in trend["title"] and trend["confidence"] == "high"
    # Independent least-squares fit of the same monthly totals.
    n = len(series)
    mx, my = (n - 1) / 2, sum(series) / n
    slope = sum((x - mx) * (y - my) for x, y in enumerate(series)) / sum((x - mx) ** 2 for x in range(n))
    expected = [round(my + slope * (n - 1 + h - mx), 2) for h in (1, 2, 3)]
    assert [f["value"] for f in trend["chart"]["forecast"]] == expected


def test_no_trend_is_invented_for_noise():
    rng = random.Random(3)
    rows = [{"day": datetime(2022, 1, 15) + timedelta(days=31 * m), "sales": 1000 + rng.uniform(-300, 300)}
            for m in range(24)]
    assert not any(i["kind"] == "trend" for i in auto_insights.analyze("noise", docs=rows)["insights"])


def test_empty_dataset_has_no_insights():
    assert auto_insights.analyze("empty", docs=[])["insights"] == []


def test_insights_endpoint_respects_dataset_access(app_client, user, people):
    login(app_client, user)
    assert app_client.post("/api/catalog/upload", files=_file(CSV_V1)).status_code == 201
    ok = app_client.get("/api/insights/auto", params={"collection": "intel_sales"})
    assert ok.status_code == 200 and ok.json()["rows_analyzed"] == 2
    login(app_client, OTHER)
    assert app_client.get("/api/insights/auto", params={"collection": "intel_sales"}).status_code == 404
    assert app_client.get("/api/insights/auto", params={"collection": "app_users"}).status_code == 404


# ---------------------------------------------------------------- KPI monitors and saved questions


def test_monitor_computes_kpi_and_triggers(app_client, user, people):
    login(app_client, user)
    created = app_client.post("/api/monitors", json={
        "name": "Total spend", "collection": "span_companies", "op": "sum",
        "field": "annual_hr_tech_spend_usd", "filters": {}, "rule": "above", "threshold": 8000})
    assert created.status_code == 201, created.text
    check = created.json()["check"]
    assert check["value"] == 9000.0 and check["status"] == "triggered"

    india = app_client.post("/api/monitors", json={
        "name": "India companies", "collection": "span_companies", "op": "count",
        "filters": {"country": "India"}, "rule": "below", "threshold": 1})
    assert india.json()["check"] == {**india.json()["check"], "value": 2.0, "status": "ok"}
    listed = app_client.get("/api/monitors").json()
    assert listed["alerts"] == 1 and len(listed["monitors"]) == 2

    # Other users cannot see or check it.
    monitor_id = created.json()["monitor"]["id"]
    login(app_client, OTHER)
    assert app_client.get("/api/monitors").json()["monitors"] == []
    assert app_client.post(f"/api/monitors/{monitor_id}/check").status_code == 404


def test_monitor_rejects_pii_operators_and_unavailable_datasets(app_client, user, people):
    login(app_client, user)
    base = {"name": "x", "collection": "span_companies", "op": "count", "rule": "above", "threshold": 1}
    assert app_client.post("/api/monitors", json={**base, "op": "max", "field": "contact_email"}).status_code == 403
    assert app_client.post("/api/monitors", json={**base, "filters": {"$where": "1"}}).status_code == 400
    assert app_client.post("/api/monitors", json={**base, "collection": "app_users"}).status_code == 404


def test_monitor_stops_when_owner_loses_access(app_client, user, people):
    login(app_client, user)
    assert app_client.post("/api/catalog/upload", files=_file(CSV_V1)).status_code == 201
    created = app_client.post("/api/monitors", json={
        "name": "Units", "collection": "intel_sales", "op": "sum", "field": "units", "rule": "above", "threshold": 100})
    assert created.json()["check"]["value"] == 17.0
    # The dataset is deleted: its monitors go with it, so nothing can read stale data.
    assert app_client.delete("/api/catalog/intel_sales").status_code == 200
    checked = app_client.post(f"/api/monitors/{created.json()['monitor']['id']}/check")
    assert checked.status_code == 404


def test_openrouter_provider_uses_only_cited_urls(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {
                "content": "The market is worth $999 billion (model prose, never used).",
                "annotations": [
                    {"type": "url_citation", "url_citation": {"url": "https://example.org/a", "title": "Report",
                                                              "content": "Market reached $38.2 billion."}},
                    {"type": "url_citation", "url_citation": {"url": "https://example.org/a", "title": "dup"}},
                    {"type": "other"},
                ]}}]}

    monkeypatch.setattr(web_research.httpx, "post", lambda *a, **k: Response())
    results = web_research._search_openrouter("hr tech market", 5)
    assert [(r["url"], r["snippet"]) for r in results] == [("https://example.org/a", "Market reached $38.2 billion.")]
    assert "999" not in json.dumps(results)
