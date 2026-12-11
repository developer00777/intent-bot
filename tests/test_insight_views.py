"""Insights page and Analytics lab: ten-plus findings per upload, every one a different kind.

Covers backend.data_views (descriptive views), the merge into
auto_insights (one card per kind, no duplicates of a pattern), the lab's
``analytics`` list, the AI briefing (model sees findings only, computed
fallback) and access control on the briefing endpoint.
"""

import dataclasses
import io
import json
import random
from collections import Counter
from datetime import datetime, timedelta

from backend import ai_briefing, auto_insights, data_views, project_lab
from tests.test_data_intelligence import OTHER, login, people  # noqa: F401 - fixture

CHART_TYPES = {"bars", "columns", "donut", "gauge", "box", "ranges", "trend", "heatmap", "pareto", "scatter"}


def _sales(n=600, seed=1):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        quantity, price = rng.randint(1, 20), round(rng.uniform(5, 500), 2)
        rows.append({
            "order_id": 1000 + i, "customer_name": f"Customer {i % 40}", "contact_email": f"c{i}@example.com",
            "region": rng.choice(["North", "South", "East", "West"]), "product": rng.choice("ABCDEF"),
            "quantity": quantity, "price": price, "amount": round(quantity * price, 2),
            "order_date": datetime(2023, 1, 1) + timedelta(days=rng.randint(0, 700)),
            "returned": "Yes" if rng.random() < 0.1 else "No",
            "note": rng.choice(["fast delivery", "late delivery", "damaged box", "great product", "late again"]),
        })
    return rows


def _model_key(monkeypatch, key):
    """Settings are frozen; swap in a copy with (or without) an OpenRouter key."""

    monkeypatch.setattr(ai_briefing, "settings", dataclasses.replace(ai_briefing.settings, openrouter_api_key=key))


def _check_card(card):
    assert card["title"] and card["finding"]
    if card.get("chart"):
        assert card["chart"]["type"] in CHART_TYPES
    text = json.dumps(card, default=str)
    assert "@example.com" not in text and "contact_email" not in text


def test_sales_upload_gets_ten_plus_insights_all_different_kinds():
    result = auto_insights.analyze("sales", docs=_sales())
    kinds = [i["kind"] for i in result["insights"]]
    assert len(kinds) >= 10
    assert len(kinds) == len(set(kinds)), Counter(kinds)
    for ins in result["insights"]:
        _check_card(ins)
        assert ins["confidence"] in {"high", "medium", "low"} and ins["limitations"]
    assert [i["rank"] for i in result["insights"]] == list(range(1, len(kinds) + 1))
    assert len({(i["chart"] or {}).get("type") for i in result["insights"]}) >= 6  # varied visuals too
    json.dumps(result, default=str)


def test_descriptive_view_never_repeats_a_pattern():
    result = auto_insights.analyze("sales", docs=_sales())
    kinds = {i["kind"] for i in result["insights"]}
    for kind, same in data_views.SAME_AS.items():
        assert not (kind in kinds and same in kinds), (kind, same)


def test_view_numbers_match_the_records():
    rows = _sales()
    columns = auto_insights.profile_columns(rows)
    views = {v["kind"]: v for v in data_views.build("sales", rows, columns, "amount", "customer_name")}
    returned = sum(r["returned"] == "Yes" for r in rows) / len(rows)
    assert views["flag_rate"]["chart"]["value"] == round(returned, 4)
    top = max(rows, key=lambda r: r["amount"])
    assert views["top_records"]["chart"]["rows"][0]["value"] == round(top["amount"], 2)
    histogram = views["distribution"]["chart"]["rows"]
    assert sum(r["value"] for r in histogram) <= len(rows)


def test_free_text_gets_a_word_view():
    rng = random.Random(4)
    rows = [{"comment": f"order {i} arrived {rng.choice(['late', 'early'])} with {rng.choice(['damaged', 'perfect'])} packaging",
             "score": rng.randint(1, 5)} for i in range(60)]
    views = {v["kind"]: v for v in data_views.build("reviews", rows, auto_insights.profile_columns(rows), "score")}
    words = [r["label"] for r in views["text_terms"]["chart"]["rows"]]
    assert words[:2] == ["order", "arrived"] or "packaging" in words[:3]


def test_lab_analytics_are_ten_plus_and_unique():
    analytics = project_lab.analytics_views("sales", _sales())
    kinds = [a["kind"] for a in analytics]
    assert len(kinds) >= 10 and len(kinds) == len(set(kinds))
    assert len({a["id"] for a in analytics}) == len(analytics)
    for item in analytics:
        _check_card(item)


def test_small_dataset_still_works_and_never_invents():
    tiny = auto_insights.analyze("tiny", docs=[{"a": "x", "b": 1}, {"a": "y", "b": 2}])
    kinds = [i["kind"] for i in tiny["insights"]]
    assert kinds and len(kinds) == len(set(kinds))
    assert project_lab.analytics_views("empty", []) == []


def test_briefing_falls_back_without_a_model(monkeypatch):
    _model_key(monkeypatch, "")
    findings = auto_insights.analyze("sales", docs=_sales())["insights"]
    brief = ai_briefing.briefing("Sales", findings, 600)
    assert brief["source"] == "computed" and findings[0]["title"] in brief["summary"]


def test_briefing_sends_findings_not_records(monkeypatch):
    import backend.personal_agent as agent

    sent = {}

    def fake_llm(messages, tools=None, max_tokens=1800):
        sent["prompt"] = messages[-1]["content"]
        return {"content": json.dumps({"summary": "Amount rises with price.", "takeaways": ["Watch returns"],
                                       "questions": ["Which product is returned most?"]})}

    _model_key(monkeypatch, "test-key")
    monkeypatch.setattr(agent, "llm", fake_llm)
    findings = auto_insights.analyze("sales", docs=_sales())["insights"]
    brief = ai_briefing.briefing("Sales", findings, 600)
    assert brief["source"] == "ai" and brief["summary"] == "Amount rises with price."
    assert "@example.com" not in sent["prompt"] and "Customer 1" not in sent["prompt"]


def test_briefing_with_unusable_model_reply_falls_back(monkeypatch):
    import backend.personal_agent as agent

    _model_key(monkeypatch, "test-key")
    monkeypatch.setattr(agent, "llm", lambda *a, **k: {"content": "sorry, no json"})
    brief = ai_briefing.briefing("Sales", auto_insights.analyze("sales", docs=_sales())["insights"], 600)
    assert brief["source"] == "computed"


def test_briefing_endpoint_respects_dataset_access(app_client, user, people, monkeypatch):  # noqa: F811
    _model_key(monkeypatch, "")
    login(app_client, user)
    csv = "region,units,day\n" + "\n".join(f"{'North' if i % 3 else 'South'},{i},2024-0{1 + i % 9}-1{i % 9}" for i in range(40))
    upload = app_client.post("/api/catalog/upload", files={"file": ("Brief Sales.csv", io.BytesIO(csv.encode()), "text/csv")})
    assert upload.status_code == 201
    name = upload.json()["name"]
    for view in ("insights", "lab"):
        ok = app_client.get("/api/insights/briefing", params={"collection": name, "view": view})
        assert ok.status_code == 200 and ok.json()["summary"]
    lab = app_client.get("/api/analytics/dataset-lab", params={"collection": name}).json()
    kinds = [a["kind"] for a in lab["analytics"]]
    assert kinds and len(kinds) == len(set(kinds))
    login(app_client, OTHER)
    assert app_client.get("/api/insights/briefing", params={"collection": name}).status_code == 404


def test_insights_endpoint_sends_new_cards_only_when_asked(app_client, user, people):  # noqa: F811
    login(app_client, user)
    csv = "region,units,price\n" + "\n".join(f"{['North', 'South', 'East'][i % 3]},{i},{i * 1.5 + 3}" for i in range(60))
    name = app_client.post("/api/catalog/upload", files={"file": ("Compat Sales.csv", io.BytesIO(csv.encode()), "text/csv")}).json()["name"]
    old = app_client.get("/api/insights/auto", params={"collection": name}).json()
    new = app_client.get("/api/insights/auto", params={"collection": name, "views": 1}).json()
    assert all((i["chart"] or {}).get("type", "bars") in {"bars", "trend", "scatter"} for i in old["insights"])
    assert len(new["insights"]) > len(old["insights"])
