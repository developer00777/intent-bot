"""Query repair: near-miss queries become valid ones; rejections carry a reason.

The repair never widens what the validator allows: every repaired query is
re-checked by ``validator.validate_query``, and unsafe queries stay rejected.
"""

import pytest

from backend import query_repair, validator

SCHEMA = {
    "crm_contacts": {
        "company_name": {}, "country": {}, "employees": {}, "employees_num": {},
        "crm_platform": {}, "renewal_date": {}, "contact_email": {},
    },
    "crm_datacard": {"breakdown": {}, "segment": {}, "companies": {}, "contacts": {}},
}


@pytest.fixture(autouse=True)
def fixed_schema(monkeypatch):
    monkeypatch.setattr(validator, "get_available_schema", lambda: SCHEMA)


def repaired(query):
    return query_repair.strip_annotations(query_repair.normalize_query(query, SCHEMA))


def test_find_with_sort_and_limit_becomes_valid_aggregate():
    query = {"collection": "crm_datacard", "operation": "find", "filters": {"breakdown": "Country"},
             "fields": ["segment", "companies"], "sort": {"companies": "desc"}, "limit": "3"}
    assert not validator.validate_query(query)
    fixed = repaired(query)
    assert validator.validate_query(fixed)
    assert fixed["pipeline"] == [
        {"$match": {"breakdown": "Country"}},
        {"$sort": {"companies": -1}},
        {"$limit": 3},
        {"$project": {"_id": 0, "segment": 1, "companies": 1}},
    ]


def test_aggregate_top_level_filters_move_into_match():
    query = {"collection": "crm_contacts", "operation": "aggregate", "filters": {"country": "USA"},
             "pipeline": [{"$group": {"_id": "$crm_platform", "n": {"$sum": 1}}}]}
    fixed = repaired(query)
    assert validator.validate_query(fixed)
    assert fixed["pipeline"][0] == {"$match": {"country": "USA"}}


def test_near_miss_field_names_are_mapped_and_reported():
    query = {"collection": "crm_contacts", "operation": "aggregate",
             "pipeline": [{"$match": {"Employees_Num": {"$gte": 10001}}},
                          {"$group": {"_id": "$CRM Platform", "n": {"$sum": 1}}},
                          {"$sort": {"n": -1}}]}
    normalized = query_repair.normalize_query(query, SCHEMA)
    assert normalized["_field_fixes"] == {"Employees_Num": "employees_num", "CRM Platform": "crm_platform"}
    fixed = query_repair.strip_annotations(normalized)
    assert validator.validate_query(fixed)
    # Names created by $group ("n") are not touched.
    assert fixed["pipeline"][2] == {"$sort": {"n": -1}}


def test_meta_keys_and_aliases_are_cleaned():
    query = {"collection": "crm_contacts", "operation": "count", "filter": {"country": "Thailand"},
             "explanation": "contacts in Thailand"}
    fixed = repaired(query)
    assert fixed == {"collection": "crm_contacts", "operation": "count", "filters": {"country": "Thailand"}}
    assert validator.validate_query(fixed)


def test_group_with_bare_number_becomes_sum():
    query = {"collection": "crm_contacts", "operation": "aggregate",
             "pipeline": [{"$group": {"_id": "$country", "count": 1}}]}
    fixed = repaired(query)
    assert fixed["pipeline"][0]["$group"]["count"] == {"$sum": 1}
    assert validator.validate_query(fixed)


def test_repair_never_makes_pii_queries_valid():
    query = {"collection": "crm_contacts", "operation": "find", "filters": {"contact_email": {"$regex": "^a"}},
             "fields": ["company_name"], "limit": 5}
    fixed = repaired(query)
    assert not validator.validate_query(fixed)
    assert "personal-data" in query_repair.explain_rejection(fixed)


def test_unanswerable_passes_through_untouched():
    query = {"unanswerable": "salary"}
    assert query_repair.normalize_query(query, SCHEMA) is query


@pytest.mark.parametrize("query, expected", [
    ({"collection": "nope", "operation": "count"}, "Unknown collection 'nope'"),
    ({"collection": "crm_contacts", "operation": "count", "filters": {"cuntry": "USA"}},
     "Did you mean: country"),
    ({"collection": "crm_contacts", "operation": "aggregate", "pipeline": [{"$out": "x"}]},
     "$out is never allowed"),
    ({"collection": "crm_contacts", "operation": "aggregate",
      "pipeline": [{"$sort": {"country": "up"}}]}, "use 1 or -1"),
    ({"collection": "crm_contacts", "operation": "find", "fields": ["platform"]}, "Unknown field 'platform'"),
])
def test_rejections_explain_why(query, expected):
    assert expected in query_repair.explain_rejection(query)


def test_valid_query_has_no_rejection():
    assert query_repair.explain_rejection({"collection": "crm_contacts", "operation": "count"}) is None


def test_operation_aliases_are_normalised():
    fixed = repaired({"collection": "crm_contacts", "operation": "countDocuments", "filters": {"country": "USA"}})
    assert fixed["operation"] == "count"
    assert validator.validate_query(fixed)


def test_openrouter_fallback_chain(monkeypatch):
    from dataclasses import replace

    from backend import config

    monkeypatch.setattr(config, "settings", replace(config.settings, llm_fallback_models=[
        "openai/gpt-4.1-mini", "google/gemini-3.5-flash"]))
    assert config.openrouter_routing("google/gemini-3.5-flash") == {
        "models": ["google/gemini-3.5-flash", "openai/gpt-4.1-mini"]}
    monkeypatch.setattr(config, "settings", replace(config.settings, llm_fallback_models=[]))
    assert config.openrouter_routing("google/gemini-3.5-flash") == {}
    # Fast mode never sends "reasoning off" (rejected by reasoning-only models).
    assert config.openrouter_speed_options() in ({}, {"reasoning": {"effort": config.settings.llm_reasoning_effort}})


def test_tool_reports_the_rejection_reason():
    import json

    from backend.langchain_tools import query_mongodb

    out = query_mongodb.invoke({"query": json.dumps({"collection": "crm_contacts", "operation": "count",
                                                      "filters": {"cuntry": "USA"}})})
    assert out.startswith("query validation failed: Unknown field 'cuntry'")


def test_find_with_pipeline_stages_runs_as_an_aggregation():
    from backend.query_repair import normalize_query

    query = normalize_query({"collection": "orders", "operation": "find", "filters": {"status": "open"},
                             "fields": ["region", "amount"],
                             "pipeline": [{"$sort": {"amount": -1}}, {"$limit": 1}]}, schema={})
    assert query["operation"] == "aggregate"
    assert query["pipeline"] == [{"$match": {"status": "open"}}, {"$sort": {"amount": -1}}, {"$limit": 1},
                                 {"$project": {"_id": 0, "region": 1, "amount": 1}}]
