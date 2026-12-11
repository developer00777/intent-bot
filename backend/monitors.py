"""KPI monitors and alerts.

A monitor is a single number computed from an internal dataset (count, sum,
average, minimum or maximum of a column, optionally filtered) and a rule
(above / below a threshold, or a percentage change since the last check).

* The number is computed by the same allowlist validator and read-only
  query tool as chat answers, limited to the datasets the monitor's owner may
  read *at the time of the check* (losing access stops the monitor).
* Every check is stored (value, status, time), so the history is auditable.
* Checks run on demand and, when MONITOR_INTERVAL_MINUTES > 0, in the
  background; a triggered monitor shows as an alert in the KPI monitors page.
"""

import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import projects
from backend import permissions
from backend.admin import _audit
from backend.auth import require_user
from backend.config import settings
from backend.db import db, project_scope
from backend.guardrails import is_pii_field
from backend.observability import logger

router = APIRouter(prefix="/api/monitors", tags=["monitors"])
monitors = db["app_monitors"]

OPS = {"count": None, "sum": "$sum", "avg": "$avg", "min": "$min", "max": "$max"}
RULES = {"above", "below", "change_pct_above"}
MAX_PER_USER = 25
HISTORY = 60


def ensure_indexes():
    monitors.create_index("owner")


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class MonitorIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    collection: str = Field(min_length=1, max_length=64)
    op: str = Field(pattern="^(count|sum|avg|min|max)$")
    field: str | None = Field(default=None, max_length=64)
    filters: dict = Field(default_factory=dict)
    rule: str = Field(pattern="^(above|below|change_pct_above)$")
    threshold: float


def build_query(monitor):
    """The validated read-only query for one monitor."""

    op = monitor["op"]
    if op != "count" and not monitor.get("field"):
        raise _bad("bad_request", "Pick the column to aggregate.")
    if monitor.get("field") and is_pii_field(monitor["field"]):
        raise _bad("forbidden", "Personal-data columns cannot be monitored.", 403)
    for key in monitor.get("filters") or {}:
        if str(key).startswith("$") or is_pii_field(key):
            raise _bad("bad_request", f"Filter on '{key}' is not allowed.")
    pipeline = []
    if monitor.get("filters"):
        pipeline.append({"$match": monitor["filters"]})
    value = {"$sum": 1} if op == "count" else {OPS[op]: f"${monitor['field']}"}
    pipeline.append({"$group": {"_id": None, "value": value}})
    return {"collection": monitor["collection"], "operation": "aggregate", "pipeline": pipeline}


def _owner(username):
    from backend.auth import users

    return users.find_one({"username": username}, {"password_hash": 0}) or None


def evaluate(monitor, owner=None):
    """Compute the KPI now and decide whether the rule fires. Stores the check."""

    from backend import langchain_agent  # heavy import, only needed when checking

    owner = owner or _owner(monitor["owner"])
    now = datetime.now(timezone.utc)
    check = {"at": now}
    try:
        if not owner or owner.get("disabled"):
            raise PermissionError("The monitor's owner no longer has access.")
        allowed = projects.allowed_collections(owner, None)
        if monitor["collection"] not in allowed:
            raise PermissionError("The dataset is no longer available to the monitor's owner.")
        with project_scope(allowed):
            rows = langchain_agent.execute_mongodb_query(build_query(monitor))
        value = rows[0]["value"] if rows else 0
        value = float(value) if value is not None else None
        previous = monitor.get("last_value")
        status = "ok"
        if value is None:
            status = "no_data"
        elif monitor["rule"] == "above" and value > monitor["threshold"]:
            status = "triggered"
        elif monitor["rule"] == "below" and value < monitor["threshold"]:
            status = "triggered"
        elif monitor["rule"] == "change_pct_above" and previous not in (None, 0):
            change = (value - previous) / abs(previous) * 100
            check["change_pct"] = round(change, 2)
            if abs(change) > monitor["threshold"]:
                status = "triggered"
        check.update({"value": value, "status": status})
    except HTTPException as error:
        check.update({"value": None, "status": "error", "error": error.detail.get("message")
                      if isinstance(error.detail, dict) else str(error.detail)})
    except PermissionError as error:
        check.update({"value": None, "status": "error", "error": str(error)})
    except Exception as error:  # noqa: BLE001 - one broken monitor never stops the others
        logger.warning("monitor %s failed: %s", monitor.get("_id"), error)
        check.update({"value": None, "status": "error", "error": "The query did not pass validation or failed."})
    update = {"$set": {"last_checked": now, "last_status": check["status"], "last_error": check.get("error")},
              "$push": {"history": {"$each": [check], "$slice": -HISTORY}}}
    if check.get("value") is not None:
        update["$set"]["last_value"] = check["value"]
    if check["status"] == "triggered" and monitor.get("last_status") != "triggered":
        update["$set"]["triggered_at"] = now
    monitors.update_one({"_id": monitor["_id"]}, update)
    return check


def _public(doc):
    def iso(value):
        return value.isoformat() if hasattr(value, "isoformat") else value

    history = [{**h, "at": iso(h.get("at"))} for h in doc.get("history") or []]
    return {
        "id": doc["_id"], "name": doc["name"], "collection": doc["collection"], "op": doc["op"],
        "field": doc.get("field"), "filters": doc.get("filters") or {}, "rule": doc["rule"],
        "threshold": doc["threshold"], "owner": doc["owner"], "last_value": doc.get("last_value"),
        "last_status": doc.get("last_status") or "pending", "last_error": doc.get("last_error"),
        "last_checked": iso(doc.get("last_checked")), "triggered_at": iso(doc.get("triggered_at")),
        "created_at": iso(doc.get("created_at")), "history": history[-30:],
    }


def _mine(monitor_id, user):
    doc = monitors.find_one({"_id": monitor_id})
    if not doc or (doc["owner"] != user["username"] and not permissions.has(user, "datasets:manage")):
        raise _bad("not_found", "Monitor not found.", 404)
    return doc


@router.get("")
def list_monitors(user=Depends(require_user)):
    query = {} if permissions.has(user, "datasets:manage") else {"owner": user["username"]}
    docs = [_public(d) for d in monitors.find(query).sort("created_at", -1).limit(200)]
    return {"monitors": docs, "alerts": sum(1 for d in docs if d["last_status"] == "triggered"),
            "interval_minutes": settings.monitor_interval_minutes}


@router.post("", status_code=201)
def create_monitor(payload: MonitorIn, user=Depends(permissions.require("monitors:manage", session_only=True))):
    if monitors.count_documents({"owner": user["username"]}) >= MAX_PER_USER:
        raise _bad("quota", f"You can keep up to {MAX_PER_USER} monitors.", 409)
    if payload.collection not in projects.allowed_collections(user, None):
        raise _bad("not_found", "That dataset is not available to you.", 404)
    doc = {"_id": uuid.uuid4().hex[:16], **payload.model_dump(), "owner": user["username"],
           "created_at": datetime.now(timezone.utc), "history": []}
    build_query(doc)  # reject PII fields and bad filters before saving
    monitors.insert_one(doc)
    check = evaluate(doc, user)
    _audit(user, "monitor.create", doc["_id"], {"collection": doc["collection"], "op": doc["op"], "field": doc.get("field")})
    return {"monitor": _public(monitors.find_one({"_id": doc["_id"]})), "check": {**check, "at": check["at"].isoformat()}}


@router.post("/{monitor_id}/check")
def check_monitor(monitor_id: str, user=Depends(permissions.require("monitors:manage"))):
    doc = _mine(monitor_id, user)
    check = evaluate(doc, user if doc["owner"] == user["username"] else None)
    return {"monitor": _public(monitors.find_one({"_id": monitor_id})), "check": {**check, "at": check["at"].isoformat()}}


@router.delete("/{monitor_id}")
def delete_monitor(monitor_id: str, user=Depends(permissions.require("monitors:manage", session_only=True))):
    doc = _mine(monitor_id, user)
    monitors.delete_one({"_id": doc["_id"]})
    _audit(user, "monitor.delete", monitor_id, {})
    return {"deleted": monitor_id}


def check_all():
    """Evaluate every monitor once (background loop and tests)."""

    results = 0
    for doc in list(monitors.find({}).limit(1000)):
        evaluate(doc)
        results += 1
    return results


async def background_loop():
    interval = settings.monitor_interval_minutes
    if interval <= 0:
        return
    while True:
        await asyncio.sleep(interval * 60)
        try:
            count = await asyncio.to_thread(check_all)
            logger.info("checked %s KPI monitor(s)", count)
        except Exception:  # noqa: BLE001
            logger.warning("KPI monitor loop failed", exc_info=True)
