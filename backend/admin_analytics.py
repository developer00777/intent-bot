"""Workspace analytics for administrators.

Every number is aggregated in MongoDB from data the application already
records; nothing is estimated or filled in. Where a source has no data for
the period the section comes back empty and the console shows an empty state.

    GET /api/admin/analytics?days=30          admin_analytics:read
    GET /api/admin/analytics/export?days=30   admin_analytics:export (CSV, audited)

Sources:

    app_usage            questions, tokens and cost per person per UTC day
    app_query_events     one row per answered question: route, outcome, latency, datasets read
                         (recorded since this module was added; earlier days have volume only)
    app_users            accounts mirrored from the auth service: role, suspended
    app_datasets         uploaded data cards: rows, quality report
    app_dataset_versions every import
    app_import_jobs      the processing pipeline: stage, outcome, duration
    agent_query_log      calls from other agents (MCP, A2A, API)
    audit_log            data changes, exports, refused actions
    auth service         sign-ins, failed sign-ins, lockouts, registrations (its own database)
"""

import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from backend import audit, better_auth, permissions
from backend.db import db

router = APIRouter(prefix="/api/admin/analytics", tags=["admin"])

usage = db["app_usage"]
query_events = db["app_query_events"]
users = db["app_users"]
datasets = db["app_datasets"]
versions = db["app_dataset_versions"]
import_jobs = db["app_import_jobs"]
agent_log = db["agent_query_log"]

MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 7, 180, 30
QUERY_EVENT_DAYS = 180
LATENCY_SAMPLE = 20_000
FAILED_STATUSES_NOTE = "blocked:* are refusals by the guardrails or the plan limit, not system errors"


def ensure_indexes():
    query_events.create_index("at", expireAfterSeconds=QUERY_EVENT_DAYS * 86400)
    query_events.create_index([("username", 1), ("at", -1)])
    import_jobs.create_index([("created_at", -1)])
    import_jobs.create_index([("username", 1), ("created_at", -1)])


def _clamp_days(days):
    try:
        return max(MIN_DAYS, min(MAX_DAYS, int(days)))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def _window(days):
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days - 1)
    labels = [(start + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(days)]
    return start, labels


def _by_day(collection, field, start, match=None, extra_group=None):
    """{day: {...}} grouped in MongoDB by UTC day of ``field``."""

    group = {"_id": {"$dateToString": {"format": "%Y-%m-%d", "date": f"${field}", "timezone": "UTC"}},
             "n": {"$sum": 1}, **(extra_group or {})}
    pipeline = [{"$match": {field: {"$gte": start}, **(match or {})}}, {"$group": group}]
    return {row["_id"]: row for row in collection.aggregate(pipeline)}


def _percentile(ordered, pct):
    if not ordered:
        return None
    index = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return round(ordered[index], 3)


def _pct_change(current, previous):
    if not previous:
        return None
    return round(100 * (current - previous) / previous, 1)


# --------------------------------------------------
# Sections
# --------------------------------------------------

def _usage_section(start, labels, days):
    rows = {}
    for row in usage.aggregate([
        {"$match": {"day": {"$gte": labels[0], "$lte": labels[-1]}}},
        {"$group": {"_id": "$day", "messages": {"$sum": "$messages"}, "tokens": {"$sum": "$tokens"},
                    "cost_usd": {"$sum": "$cost_usd"},
                    "active_users": {"$sum": {"$cond": [{"$gt": ["$messages", 0]}, 1, 0]}}}},
    ]):
        rows[row["_id"]] = row
    series = [{"day": day, "questions": rows.get(day, {}).get("messages", 0),
               "tokens": rows.get(day, {}).get("tokens", 0),
               "cost_usd": round(rows.get(day, {}).get("cost_usd", 0.0), 6),
               "active_users": rows.get(day, {}).get("active_users", 0)} for day in labels]

    previous_start = (start - timedelta(days=days)).strftime("%Y-%m-%d")
    previous = next(iter(usage.aggregate([
        {"$match": {"day": {"$gte": previous_start, "$lt": labels[0]}}},
        {"$group": {"_id": None, "messages": {"$sum": "$messages"}}},
    ])), {"messages": 0})["messages"]

    top = list(usage.aggregate([
        {"$match": {"day": {"$gte": labels[0], "$lte": labels[-1]}, "messages": {"$gt": 0}}},
        {"$group": {"_id": "$username", "questions": {"$sum": "$messages"}, "days": {"$sum": 1},
                    "last_day": {"$max": "$day"}}},
        {"$sort": {"questions": -1}}, {"$limit": 10},
    ]))
    active = usage.aggregate([
        {"$match": {"day": {"$gte": labels[0], "$lte": labels[-1]}, "messages": {"$gt": 0}}},
        {"$group": {"_id": "$username"}}, {"$count": "n"},
    ])
    total = sum(row["questions"] for row in series)
    return {
        "series": series,
        "questions": total,
        "questions_previous_period": previous,
        "questions_change_pct": _pct_change(total, previous),
        "tokens": sum(row["tokens"] for row in series),
        "cost_usd": round(sum(row["cost_usd"] for row in series), 4),
        "active_users": next(iter(active), {"n": 0})["n"],
        "top_users": [{"username": row["_id"], "questions": row["questions"], "active_days": row["days"],
                       "last_day": row["last_day"]} for row in top],
    }


def _users_section():
    roles = {role: 0 for role in permissions.ROLES}
    total = suspended = 0
    for row in users.aggregate([{"$group": {"_id": {"role": "$role", "disabled": "$disabled"}, "n": {"$sum": 1}}}]):
        role = permissions.normalize_role(row["_id"].get("role"))
        roles[role] += row["n"]
        total += row["n"]
        if row["_id"].get("disabled"):
            suspended += row["n"]
    return {"total": total, "suspended": suspended, "active_accounts": total - suspended,
            "roles": [{"role": role, "label": permissions.ROLE_LABELS[role], "users": n} for role, n in roles.items()]}


def _auth_section(request, days):
    """Sign-in statistics from the auth service (its own database)."""

    try:
        status, body = better_auth.call("POST", "/internal/events/summary", request, {"days": days})
    except Exception:  # noqa: BLE001 - the auth service is down: say so, do not invent numbers
        return {"available": False}
    if status != 200 or not isinstance(body, dict):
        return {"available": False}
    return {"available": True, **body}


def _queries_section(start, labels):
    by_day = _by_day(query_events, "at", start, extra_group={
        "ok": {"$sum": {"$cond": ["$ok", 1, 0]}},
        "blocked": {"$sum": {"$cond": [{"$eq": ["$route", "blocked"]}, 1, 0]}},
    })
    series = []
    for day in labels:
        row = by_day.get(day, {})
        total, ok, blocked = row.get("n", 0), row.get("ok", 0), row.get("blocked", 0)
        series.append({"day": day, "total": total, "ok": ok, "blocked": blocked, "failed": total - ok - blocked})
    total = sum(row["total"] for row in series)
    if not total:
        return {"recorded": False, "series": series, "total": 0}

    match = {"$match": {"at": {"$gte": start}}}
    statuses = list(query_events.aggregate([match, {"$group": {"_id": "$status", "n": {"$sum": 1}}},
                                            {"$sort": {"n": -1}}, {"$limit": 12}]))
    routes = list(query_events.aggregate([match, {"$group": {"_id": "$route", "n": {"$sum": 1}}},
                                          {"$sort": {"n": -1}}, {"$limit": 12}]))
    used = list(query_events.aggregate([
        match, {"$unwind": "$collections"},
        {"$group": {"_id": "$collections", "queries": {"$sum": 1}, "users": {"$addToSet": "$username"},
                    "last": {"$max": "$at"}}},
        {"$project": {"queries": 1, "users": {"$size": "$users"}, "last": 1}},
        {"$sort": {"queries": -1}}, {"$limit": 10},
    ]))
    latencies = sorted(doc["latency_s"] for doc in query_events.find(
        {"at": {"$gte": start}, "latency_s": {"$type": "number"}}, {"latency_s": 1, "_id": 0}
    ).sort("at", -1).limit(LATENCY_SAMPLE))
    first = query_events.find_one({}, {"at": 1}, sort=[("at", 1)])
    ok = sum(row["ok"] for row in series)
    blocked = sum(row["blocked"] for row in series)
    failed = total - ok - blocked
    extras = next(iter(query_events.aggregate([match, {"$group": {
        "_id": None, "fallbacks": {"$sum": {"$cond": ["$fallback_used", 1, 0]}},
        "repaired": {"$sum": {"$cond": ["$repaired", 1, 0]}}}}])), {})
    return {
        "recorded": True,
        "recorded_since": audit._iso(first["at"]) if first else None,
        "series": series,
        "total": total, "ok": ok, "blocked": blocked, "failed": failed,
        "success_rate": round(ok / (total - blocked), 4) if total - blocked else None,
        "fallbacks": extras.get("fallbacks", 0), "repaired": extras.get("repaired", 0),
        "latency_p50_s": _percentile(latencies, 50), "latency_p95_s": _percentile(latencies, 95),
        "statuses": [{"status": row["_id"] or "unknown", "count": row["n"]} for row in statuses],
        "routes": [{"route": row["_id"] or "unknown", "count": row["n"]} for row in routes],
        "most_used_datasets": [{"dataset": row["_id"], "queries": row["queries"], "users": row["users"],
                                "last_queried": audit._iso(row["last"])} for row in used],
        "note": FAILED_STATUSES_NOTE,
    }


def _data_section(start, labels):
    total = next(iter(datasets.aggregate([{"$group": {
        "_id": None, "n": {"$sum": 1}, "rows": {"$sum": {"$ifNull": ["$rows", 0]}},
        "shared": {"$sum": {"$cond": [{"$eq": ["$visibility", "everyone"]}, 1, 0]}},
        "temporary": {"$sum": {"$cond": ["$temporary", 1, 0]}},
        "scored": {"$sum": {"$cond": [{"$isNumber": "$quality.score"}, 1, 0]}},
        "score_sum": {"$sum": {"$ifNull": ["$quality.score", 0]}}}}])), None)
    uploads = _by_day(versions, "imported_at", start, extra_group={"rows": {"$sum": "$rows_imported"}})
    upload_series = [{"day": day, "uploads": uploads.get(day, {}).get("n", 0),
                      "rows": uploads.get(day, {}).get("rows", 0)} for day in labels]

    bands = {"90-100": 0, "70-89": 0, "50-69": 0, "under 50": 0}
    for row in datasets.aggregate([{"$match": {"quality.score": {"$type": "number"}}}, {"$bucket": {
            "groupBy": "$quality.score", "boundaries": [0, 50, 70, 90, 101], "default": "other",
            "output": {"n": {"$sum": 1}}}}]):
        key = {0: "under 50", 50: "50-69", 70: "70-89", 90: "90-100"}.get(row["_id"])
        if key:
            bands[key] += row["n"]
    weakest = [{"dataset": doc["name"], "label": doc.get("label") or doc["name"],
                "score": doc.get("quality", {}).get("score"),
                "issues": len(doc.get("quality", {}).get("issues") or []),
                "top_issue": next((i.get("message") for i in doc.get("quality", {}).get("issues") or []
                                   if i.get("level") == "warning"), None)}
               for doc in datasets.find({"quality.score": {"$type": "number"}},
                                        {"name": 1, "label": 1, "quality": 1}).sort("quality.score", 1).limit(5)]

    jobs = {row["_id"]: row for row in import_jobs.aggregate([
        {"$match": {"created_at": {"$gte": start}}},
        {"$group": {"_id": "$status", "n": {"$sum": 1}, "avg_ms": {"$avg": "$duration_ms"},
                    "max_ms": {"$max": "$duration_ms"}}}])}
    done, failed = jobs.get("completed", {}).get("n", 0), jobs.get("failed", {}).get("n", 0)
    failures = list(import_jobs.aggregate([
        {"$match": {"created_at": {"$gte": start}, "status": "failed"}},
        {"$group": {"_id": {"stage": "$error.stage", "code": "$error.code"}, "n": {"$sum": 1}}},
        {"$sort": {"n": -1}}, {"$limit": 8}]))
    stages = list(import_jobs.aggregate([
        {"$match": {"created_at": {"$gte": start}, "status": "completed"}}, {"$unwind": "$stages"},
        {"$group": {"_id": "$stages.name", "avg_ms": {"$avg": "$stages.ms"}, "max_ms": {"$max": "$stages.ms"}}}]))
    formats = list(import_jobs.aggregate([
        {"$match": {"created_at": {"$gte": start}}},
        {"$group": {"_id": "$format", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}]))
    activity = list(audit.audit_log.aggregate([
        {"$match": {"at": {"$gte": start}, "category": {"$in": ["data", "export"]}}},
        {"$group": {"_id": "$action", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}, {"$limit": 12}]))
    return {
        "datasets": total["n"] if total else 0,
        "rows": total["rows"] if total else 0,
        "shared": total["shared"] if total else 0,
        "temporary": total["temporary"] if total else 0,
        "average_quality": round(total["score_sum"] / total["scored"], 1) if total and total["scored"] else None,
        "uploads": upload_series,
        "uploads_total": sum(row["uploads"] for row in upload_series),
        "quality_bands": [{"band": band, "datasets": n} for band, n in bands.items()],
        "weakest": weakest,
        "processing": {
            "recorded": bool(jobs),
            "completed": done, "failed": failed,
            "in_progress": sum(row["n"] for status, row in jobs.items() if status not in ("completed", "failed")),
            "success_rate": round(done / (done + failed), 4) if done + failed else None,
            "average_ms": round(jobs["completed"]["avg_ms"]) if jobs.get("completed", {}).get("avg_ms") else None,
            "slowest_ms": jobs.get("completed", {}).get("max_ms"),
            "failures": [{"stage": row["_id"].get("stage"), "code": row["_id"].get("code"), "count": row["n"]}
                         for row in failures],
            "stages": sorted(({"stage": row["_id"], "average_ms": round(row["avg_ms"] or 0),
                               "slowest_ms": row["max_ms"]} for row in stages),
                             key=lambda item: item["average_ms"], reverse=True),
            "formats": [{"format": row["_id"] or "unknown", "count": row["n"]} for row in formats],
        },
        "activity": [{"action": row["_id"], "count": row["n"]} for row in activity],
    }


def _integrations_section(start, labels):
    by_day = _by_day(agent_log, "ts", start)
    channels = list(agent_log.aggregate([
        {"$match": {"ts": {"$gte": start}}},
        {"$group": {"_id": "$channel", "calls": {"$sum": 1},
                    "errors": {"$sum": {"$cond": [{"$in": ["$status", ["ok", "answered", "success"]]}, 0, 1]}},
                    "avg_ms": {"$avg": "$latency_ms"}, "agents": {"$addToSet": "$agent"}}},
        {"$project": {"calls": 1, "errors": 1, "avg_ms": 1, "agents": {"$size": "$agents"}}},
        {"$sort": {"calls": -1}}]))
    statuses = list(agent_log.aggregate([{"$match": {"ts": {"$gte": start}}},
                                         {"$group": {"_id": "$status", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}]))
    return {
        "series": [{"day": day, "calls": by_day.get(day, {}).get("n", 0)} for day in labels],
        "calls": sum(row["calls"] for row in channels),
        "channels": [{"channel": row["_id"] or "api", "calls": row["calls"], "agents": row["agents"],
                      "average_ms": round(row["avg_ms"] or 0)} for row in channels],
        "statuses": [{"status": row["_id"] or "unknown", "count": row["n"]} for row in statuses],
    }


def _security_section(start, labels):
    by_day = _by_day(audit.audit_log, "at", start, match={"outcome": {"$in": ["denied", "failure"]}})
    outcomes = {row["_id"]: row["n"] for row in audit.audit_log.aggregate([
        {"$match": {"at": {"$gte": start}}}, {"$group": {"_id": "$outcome", "n": {"$sum": 1}}}])}
    return {
        "series": [{"day": day, "refused": by_day.get(day, {}).get("n", 0)} for day in labels],
        "events": sum(outcomes.values()),
        "denied": outcomes.get("denied", 0),
        "failures": outcomes.get("failure", 0),
    }


def _insights(payload, days):
    """Plain-language findings, each backed by the numbers in ``payload``. None when the data is silent."""

    found = []
    use = payload["usage"]
    change = use["questions_change_pct"]
    if change is not None and use["questions"] >= 10 and abs(change) >= 20:
        found.append({"kind": "trend", "level": "info",
                      "title": f"Questions are {'up' if change > 0 else 'down'} {abs(change):.0f}% on the previous {days} days",
                      "detail": f"{use['questions']} questions in this period, {use['questions_previous_period']} in the one before."})
    people = payload["users"]
    if people["active_accounts"] and use["questions"]:
        share = use["active_users"] / people["active_accounts"]
        if share < 0.4:
            found.append({"kind": "engagement", "level": "info",
                          "title": f"{use['active_users']} of {people['active_accounts']} active accounts asked a question",
                          "detail": "Most people with access have not used the chatbot in this period."})
    auth = payload["auth"]
    if auth.get("available"):
        failed, success = auth.get("failed", 0), auth.get("success", 0)
        if failed >= 10 and failed > success:
            found.append({"kind": "unusual", "level": "warning",
                          "title": f"More failed sign-ins ({failed}) than successful ones ({success})",
                          "detail": "Check Admin → Audit → Sign-in activity for the addresses involved."})
        series = auth.get("series") or []
        if len(series) >= 8:
            earlier = [row.get("failed", 0) for row in series[:-1]]
            average = sum(earlier) / len(earlier)
            today = series[-1].get("failed", 0)
            if today >= 5 and today > 3 * max(average, 1):
                found.append({"kind": "unusual", "level": "warning",
                              "title": f"Failed sign-ins today ({today}) are well above the daily average ({average:.1f})",
                              "detail": "This can mean someone is guessing passwords. Accounts lock after repeated failures."})
        if auth.get("lockouts"):
            found.append({"kind": "unusual", "level": "warning",
                          "title": f"{auth['lockouts']} account lockout(s) in this period",
                          "detail": "An account is locked for a while after too many failed sign-ins."})
    queries = payload["queries"]
    if queries.get("recorded"):
        answered = queries["total"] - queries["blocked"]
        if answered >= 20 and queries["success_rate"] is not None and queries["success_rate"] < 0.85:
            worst = next((s for s in queries["statuses"] if s["status"] != "ok" and not s["status"].startswith("blocked")), None)
            found.append({"kind": "quality", "level": "warning",
                          "title": f"{(1 - queries['success_rate']) * 100:.0f}% of questions did not get a data answer",
                          "detail": f"Most common reason: {worst['status']} ({worst['count']})." if worst else ""})
        if queries["latency_p95_s"] and queries["latency_p95_s"] > 30:
            found.append({"kind": "bottleneck", "level": "info",
                          "title": f"1 in 20 answers takes longer than {queries['latency_p95_s']:.0f} s",
                          "detail": f"Median is {queries['latency_p50_s']:.1f} s."})
        if queries["most_used_datasets"]:
            top = queries["most_used_datasets"][0]
            found.append({"kind": "datasets", "level": "info",
                          "title": f"Most queried dataset: {top['dataset']}",
                          "detail": f"{top['queries']} answers read it, asked by {top['users']} person(s)."})
    data = payload["data"]
    processing = data["processing"]
    if processing["recorded"]:
        if processing["failed"] and processing["success_rate"] is not None and processing["success_rate"] < 0.9:
            worst = processing["failures"][0] if processing["failures"] else None
            found.append({"kind": "bottleneck", "level": "warning",
                          "title": f"{processing['failed']} of {processing['failed'] + processing['completed']} imports failed",
                          "detail": f"Most often at the {worst['stage']} stage ({worst['code']})." if worst else ""})
        if processing["stages"] and processing["average_ms"] and processing["average_ms"] >= 2000:
            slow = processing["stages"][0]
            found.append({"kind": "bottleneck", "level": "info",
                          "title": f"The slowest import stage is {slow['stage']} ({slow['average_ms']} ms on average)",
                          "detail": f"A whole import takes {processing['average_ms']} ms on average."})
    for item in data["weakest"]:
        if item["score"] is not None and item["score"] < 70:
            found.append({"kind": "quality", "level": "info",
                          "title": f"'{item['label']}' has a data-quality score of {item['score']}",
                          "detail": item["top_issue"] or f"{item['issues']} finding(s) in its quality report."})
            break
    security = payload["security"]
    if security["denied"] >= 10:
        found.append({"kind": "unusual", "level": "warning",
                      "title": f"{security['denied']} actions were refused for lack of permission",
                      "detail": "Filter the audit log by outcome 'denied' to see who tried what."})
    return found


def build(request, days):
    days = _clamp_days(days)
    start, labels = _window(days)
    payload = {
        "days": days,
        "from": labels[0],
        "to": labels[-1],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "usage": _usage_section(start, labels, days),
        "users": _users_section(),
        "auth": _auth_section(request, days),
        "queries": _queries_section(start, labels),
        "data": _data_section(start, labels),
        "integrations": _integrations_section(start, labels),
        "security": _security_section(start, labels),
    }
    payload["insights"] = _insights(payload, days)
    return payload


@router.get("")
def analytics(request: Request, days: int = DEFAULT_DAYS,
              admin=Depends(permissions.require("admin_analytics:read", session_only=True))):
    payload = build(request, days)
    payload["can_export"] = permissions.has(admin, "admin_analytics:export")
    return payload


@router.get("/export")
def export(request: Request, days: int = DEFAULT_DAYS,
           admin=Depends(permissions.require("admin_analytics:export", session_only=True))):
    """Daily series as CSV: one row per day."""

    payload = build(request, days)
    auth_days = {row["day"]: row for row in (payload["auth"].get("series") or [])}
    columns = {
        "questions": {row["day"]: row["questions"] for row in payload["usage"]["series"]},
        "active_users": {row["day"]: row["active_users"] for row in payload["usage"]["series"]},
        "tokens": {row["day"]: row["tokens"] for row in payload["usage"]["series"]},
        "cost_usd": {row["day"]: row["cost_usd"] for row in payload["usage"]["series"]},
        "answers_ok": {row["day"]: row["ok"] for row in payload["queries"]["series"]},
        "answers_failed": {row["day"]: row["failed"] for row in payload["queries"]["series"]},
        "answers_blocked": {row["day"]: row["blocked"] for row in payload["queries"]["series"]},
        "dataset_uploads": {row["day"]: row["uploads"] for row in payload["data"]["uploads"]},
        "agent_calls": {row["day"]: row["calls"] for row in payload["integrations"]["series"]},
        "refused_actions": {row["day"]: row["refused"] for row in payload["security"]["series"]},
    }
    if payload["auth"].get("available"):
        for key in ("success", "failed", "lockouts", "signups"):
            columns[f"sign_in_{key}" if key != "signups" else "registrations"] = {
                day: row.get(key, 0) for day, row in auth_days.items()}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["day", *columns])
    for day in payload["usage"]["series"]:
        writer.writerow([day["day"], *[values.get(day["day"], 0) for values in columns.values()]])
    audit.record(admin, "analytics.export", target="workspace-analytics", details={"days": payload["days"]})
    name = f"workspace-analytics-{payload['from']}-to-{payload['to']}.csv"
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
