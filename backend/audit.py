"""Central audit log.

One collection (``audit_log``) records who did what to which resource, with
what outcome, from where. Everything that changes state, signs someone in or
out, exports data or is refused for lack of permission goes through
``record()``; nothing else writes to the collection, and there is no API to
change or delete an entry.

Each event:

    at             UTC time
    actor          account key (email) of the person, "system", or None when unknown
    actor_role     the actor's role at that moment
    action         dotted name, e.g. ``user.role_change``, ``dataset.upload``
    category       auth | security | users | data | export | integration | admin | system
    resource_type  what kind of thing ``target`` is (user, dataset, project, ...)
    target         id or name of the resource
    outcome        success | failure | denied
    ip, user_agent, request_id   request context (see ``request_scope``)
    auth           session | api_key
    details        small JSON object; secrets are removed (see ``_scrub``)

Never stored: passwords, tokens, API keys, cookies or question text.
"""

import contextvars
import csv
import io
import re
import uuid
from datetime import datetime, timedelta, timezone

from backend.db import db

audit_log = db["audit_log"]

RETENTION_DAYS = 400
OUTCOMES = ("success", "failure", "denied")
CATEGORIES = ("auth", "security", "users", "data", "export", "integration", "admin", "system")
MAX_PAGE = 200
EXPORT_LIMIT = 10_000

# Request context of the current call, set by the HTTP middleware in main.py.
_request = contextvars.ContextVar("qc_audit_request", default=None)

_SECRET_KEY = re.compile(r"(pass(word)?|secret|token|cookie|authorization|api[_-]?key|otp|code)$", re.IGNORECASE)

# action prefix -> (category, resource type)
_PREFIXES = (
    ("login.", ("auth", "session")),
    ("logout", ("auth", "session")),
    ("signup", ("auth", "user")),
    ("password", ("auth", "user")),
    ("email.", ("auth", "user")),
    ("access.", ("security", "permission")),
    ("api_key.", ("security", "api_key")),
    ("user.", ("users", "user")),
    ("invite.", ("users", "invitation")),
    ("permission.", ("users", "user")),
    ("dataset.export", ("export", "dataset")),
    ("audit.export", ("export", "audit_log")),
    ("analytics.export", ("export", "analytics")),
    ("dataset.", ("data", "dataset")),
    ("project.", ("data", "project")),
    ("monitor.", ("data", "monitor")),
    ("integration.", ("integration", "integration")),
    ("agent.", ("integration", "agent")),
    ("system.", ("system", "system")),
)


def ensure_indexes():
    audit_log.create_index("at", expireAfterSeconds=RETENTION_DAYS * 86400)
    audit_log.create_index([("actor", 1), ("at", -1)])
    audit_log.create_index([("action", 1), ("at", -1)])
    audit_log.create_index([("category", 1), ("at", -1)])
    audit_log.create_index([("target", 1), ("at", -1)])


def new_request_context(request):
    """Request metadata kept for audit events written while it is handled."""

    return {
        "ip": request.client.host if request.client else None,
        "user_agent": (request.headers.get("user-agent") or "")[:200] or None,
        "request_id": uuid.uuid4().hex[:16],
        "method": request.method,
        "path": request.url.path[:200],
    }


def set_request(context):
    return _request.set(context)


def reset_request(token):
    try:
        _request.reset(token)
    except ValueError:  # reset from another context
        _request.set(None)


def classify(action):
    for prefix, pair in _PREFIXES:
        if action.startswith(prefix):
            return pair
    return ("admin", None)


def _scrub(value, depth=0):
    """Remove anything that looks like a credential from event details."""

    if depth > 4:
        return None
    if isinstance(value, dict):
        return {str(key)[:60]: ("[removed]" if _SECRET_KEY.search(str(key)) else _scrub(item, depth + 1))
                for key, item in list(value.items())[:40]}
    if isinstance(value, (list, tuple, set)):
        return [_scrub(item, depth + 1) for item in list(value)[:50]]
    if isinstance(value, str):
        return value[:500]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def record(actor, action, target=None, details=None, *, outcome="success", category=None, resource_type=None):
    """Write one audit event. Never raises: auditing must not break the request.

    ``actor`` is a resolved user dict, a plain account key, or None.
    """

    try:
        default_category, default_type = classify(action)
        context = _request.get() or {}
        if isinstance(actor, dict):
            actor_name, actor_role, auth_kind = actor.get("username"), actor.get("role"), actor.get("auth")
        else:
            actor_name, actor_role, auth_kind = actor, None, None
        audit_log.insert_one({
            "at": datetime.now(timezone.utc),
            "actor": actor_name,
            "actor_role": actor_role,
            "action": action,
            "category": category or default_category,
            "resource_type": resource_type or default_type,
            "target": None if target is None else str(target)[:200],
            "outcome": outcome if outcome in OUTCOMES else "success",
            "ip": context.get("ip"),
            "user_agent": context.get("user_agent"),
            "request_id": context.get("request_id"),
            "auth": auth_kind,
            "details": _scrub(details or {}),
        })
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------
# Reading (admin console)
# --------------------------------------------------

def _iso(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return value


def public(doc):
    return {
        "id": str(doc["_id"]),
        "at": _iso(doc.get("at")),
        "actor": doc.get("actor"),
        "actor_role": doc.get("actor_role"),
        "action": doc.get("action"),
        "category": doc.get("category") or classify(doc.get("action") or "")[0],
        "resource_type": doc.get("resource_type") or classify(doc.get("action") or "")[1],
        "target": doc.get("target"),
        "outcome": doc.get("outcome") or "success",
        "ip": doc.get("ip"),
        "user_agent": doc.get("user_agent"),
        "auth": doc.get("auth"),
        "details": doc.get("details") or {},
    }


def parse_day(value, end=False):
    """'2026-12-08' -> aware datetime at the start (or end) of that UTC day, or None."""

    if not value:
        return None
    try:
        day = datetime.strptime(str(value)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("Dates must look like 2026-12-31.") from None
    return day + timedelta(days=1) if end else day


def build_query(q=None, actor=None, action=None, category=None, outcome=None, target=None,
                date_from=None, date_to=None):
    query = {}
    if actor:
        query["actor"] = str(actor).strip().lower()[:200]
    if action:
        # "user." matches every user action; a full name matches exactly.
        action = str(action).strip()[:80]
        query["action"] = {"$regex": "^" + re.escape(action)} if action.endswith(".") else action
    if category:
        if category not in CATEGORIES:
            raise ValueError("Unknown category.")
        query["category"] = category
    if outcome:
        if outcome not in OUTCOMES:
            raise ValueError("Unknown outcome.")
        query["outcome"] = outcome
    if target:
        query["target"] = str(target).strip()[:200]
    start, end = parse_day(date_from), parse_day(date_to, end=True)
    if start or end:
        query["at"] = {**({"$gte": start} if start else {}), **({"$lt": end} if end else {})}
    needle = (q or "").strip()[:80]
    if needle:
        pattern = {"$regex": re.escape(needle), "$options": "i"}
        query["$or"] = [{"actor": pattern}, {"action": pattern}, {"target": pattern}]
    return query


def search(page=1, page_size=50, **filters):
    """One page of events, newest first, with the total for the filter."""

    page = max(1, int(page))
    page_size = max(1, min(MAX_PAGE, int(page_size)))
    query = build_query(**filters)
    total = audit_log.count_documents(query)
    cursor = audit_log.find(query).sort("at", -1).skip((page - 1) * page_size).limit(page_size)
    return {"events": [public(doc) for doc in cursor], "total": total, "page": page, "page_size": page_size,
            "pages": max(1, -(-total // page_size))}


def facets():
    """Distinct actions and categories, for the filter menus."""

    return {"actions": sorted(a for a in audit_log.distinct("action") if a), "categories": list(CATEGORIES),
            "outcomes": list(OUTCOMES)}


def _csv_cell(value):
    """Neutralise spreadsheet formulas (=, +, -, @) in exported text."""

    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def export_csv(**filters):
    """The filtered log as CSV text (at most EXPORT_LIMIT rows, newest first)."""

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["at", "actor", "actor_role", "action", "category", "resource_type", "target", "outcome",
                     "ip", "auth", "details"])
    rows = 0
    for doc in audit_log.find(build_query(**filters)).sort("at", -1).limit(EXPORT_LIMIT):
        event = public(doc)
        details = "; ".join(f"{key}={value}" for key, value in event["details"].items())
        writer.writerow([_csv_cell(event[key]) for key in ("at", "actor", "actor_role", "action", "category",
                                                           "resource_type", "target", "outcome", "ip", "auth")]
                        + [_csv_cell(details)])
        rows += 1
    return out.getvalue(), rows
