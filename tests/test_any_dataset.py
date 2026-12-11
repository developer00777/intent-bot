"""Any uploaded dataset must be answerable, from its own data only.

Uploads a dataset whose schema appears nowhere in the code (crop yields)
and checks every path end to end against values computed independently
from the CSV: schema discovery, routing, the filter-value check (case
mismatch fixed, a missing value explained instead of answered as 0),
provenance, suggested questions, automated insights and monitors. The LLM
that writes queries is mocked with the kind of near-miss it really makes.
"""

import csv
import io
import json

import pytest

from backend import chat_service, data_catalog, langchain_agent, monitors, suggestions, value_check
from backend.db import db
from backend.schema_discovery import get_schema
from tests.conftest import sse_events
from tests.test_chat_flow import jev, streaming

CROPS = """crop,region,yield_tonnes,area_hectares,harvest_date
Wheat,Punjab,120.5,40,2024-03-28
Wheat,Haryana,98.0,35,2024-03-29
Rice,Punjab,150.25,50,2024-10-27
Rice,Bihar,80.0,30,2024-10-28
Maize,Bihar,60.75,25,2024-07-26
Maize,Karnataka,72.0,28,2024-07-27
Cotton,Gujarat,45.5,20,2024-11-28
"""
ROWS = list(csv.DictReader(io.StringIO(CROPS)))
WHEAT_TOTAL = sum(float(r["yield_tonnes"]) for r in ROWS if r["crop"] == "Wheat")   # computed from the CSV


@pytest.fixture()
def crops(app_client, user):
    app_client.post("/api/auth/login", json=user)
    response = app_client.post("/api/catalog/upload",
                               files={"file": ("Crop Yields.csv", io.BytesIO(CROPS.encode()), "text/csv")})
    assert response.status_code == 201, response.text
    yield app_client
    for doc in data_catalog.datasets.find({}, {"name": 1}):
        db[doc["name"]].drop()
    data_catalog.datasets.delete_many({})
    data_catalog.versions.delete_many({})
    monitors.monitors.delete_many({})


def _chat(client, question):
    message = {"id": "u1", "role": "user", "content": question}
    with client.stream("POST", "/api/chat", json={"runId": "r", "messages": [message], "tools": [], "context": []}) as response:
        events = sse_events(response)
    names = {e["toolCallId"]: e["toolCallName"] for e in events if e["type"] == "TOOL_CALL_START"}
    tools = {names[e["toolCallId"]]: json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"}
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    return tools, text


@pytest.fixture()
def llm(monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(chat_service, "settings",
                        replace(chat_service.settings, jev_enabled=True, openrouter_api_key="test-key"))
    monkeypatch.setattr(chat_service, "route_question", jev("database_query"))
    return monkeypatch


def test_new_dataset_is_discovered_with_its_real_columns(crops):
    schema = get_schema()
    assert set(schema["crop_yields"]) >= {"crop", "region", "yield_tonnes", "area_hectares", "harvest_date"}


def test_wrong_case_filter_is_corrected_and_the_total_is_exact(crops, llm):
    # The planner saw a few sample values and wrote "wheat"; the data says "Wheat".
    llm.setattr(langchain_agent, "generate_database_query", lambda q, repair=None: {
        "collection": "crop_yields", "operation": "aggregate",
        "pipeline": [{"$match": {"crop": "wheat"}},
                     {"$group": {"_id": None, "total": {"$sum": "$yield_tonnes"}}}]})
    llm.setattr(chat_service, "stream_openui", streaming(
        f'root = Card([t])\nt = TextContent("Total wheat yield is {WHEAT_TOTAL} tonnes.")\n'))
    tools, text = _chat(crops, "What is the total wheat yield?")
    result = tools["query_mongodb"]
    assert result["value_fixes"] == [{"field": "crop", "from": "wheat", "to": "Wheat"}]
    assert result["preview"][0]["total"] == pytest.approx(WHEAT_TOTAL)
    prov = result["provenance"]
    assert prov["datasets"][0]["name"] == "crop_yields" and prov["datasets"][0]["filename"] == "Crop Yields.csv"
    assert prov["columns"] == ["crop", "yield_tonnes"] and prov["filters"] == [{"crop": "Wheat"}]


def test_value_not_in_the_data_is_explained_not_answered_as_zero(crops, llm):
    llm.setattr(langchain_agent, "generate_database_query", lambda q, repair=None: {
        "collection": "crop_yields", "operation": "count", "filters": {"crop": "Barley"}})
    tools, text = _chat(crops, "How many barley harvests are there?")
    assert tools["query_mongodb"]["unmatched_values"][0]["field"] == "crop"
    assert "That value is not in the data" in text
    assert "Wheat" in text and "Barley" in text
    assert '"0"' not in text and "0 records" not in text


def test_value_check_unit(crops):
    query = {"collection": "crop_yields", "operation": "find",
             "filters": {"$or": [{"region": "PUNJAB"}, {"region": {"$in": ["bihar", "Karnataka"]}}]}}
    fixed, fixes, unmatched = value_check.check(query)
    assert fixed["filters"] == {"$or": [{"region": "Punjab"}, {"region": {"$in": ["Bihar", "Karnataka"]}}]}
    assert {(f["from"], f["to"]) for f in fixes} == {("PUNJAB", "Punjab"), ("bihar", "Bihar")}
    assert unmatched == []
    # Collections outside the user's data are never probed.
    assert value_check.check({"collection": "app_users", "filters": {"username": "x"}}) == (
        {"collection": "app_users", "filters": {"username": "x"}}, [], [])


def test_routing_fallback_knows_the_new_datasets_words(crops, monkeypatch):
    class Garbled:
        content = "I think maybe"

    monkeypatch.setattr(langchain_agent, "monitored_llm_invoke", lambda prompt, stage: Garbled())
    assert langchain_agent.is_database_question("Which crop has the best yield per hectare?") is True
    assert langchain_agent.is_database_question("Write me a haiku about autumn") is False


def test_suggested_questions_come_from_the_uploaded_columns(crops):
    groups = {g["dataset"]: g for g in crops.get("/api/suggestions").json()["groups"]}
    questions = groups["crop_yields"]["questions"]
    assert questions[0] == "How many records are in Crop Yields?"
    joined = " ".join(questions).lower()
    assert "yield tonnes" in joined and "crop" in joined and "per month" in joined


def test_insights_and_monitors_work_on_the_new_dataset(crops):
    insights = crops.get("/api/insights/auto", params={"collection": "crop_yields"}).json()
    assert insights["rows_analyzed"] == len(ROWS) and insights["metric"] == "yield_tonnes"
    assert insights["columns"]["harvest_date"]["role"] == "date"
    created = crops.post("/api/monitors", json={"name": "Wheat yield", "collection": "crop_yields", "op": "sum",
                                                "field": "yield_tonnes", "filters": {"crop": "Wheat"},
                                                "rule": "below", "threshold": 100})
    assert created.json()["check"]["value"] == pytest.approx(WHEAT_TOTAL)
    assert created.json()["check"]["status"] == "ok"
