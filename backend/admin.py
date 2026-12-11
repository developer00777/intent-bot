"""Admin console API: workspace overview, people and access, audit log.

Browser sessions only (an API key cannot reach these routes), and every route
asks ``backend.permissions`` for one permission. Accounts live in the Better
Auth service; role, suspension, sign-out and reset are forwarded to it with
the administrator's own session, so it checks the permission as well. Every
change is written to the audit log.

    GET    /api/admin/overview                          admin_analytics:read
    GET    /api/admin/users?q=                          users:read
    PATCH  /api/admin/users/{username}                  users:update / users:suspend
    GET    /api/admin/users/{username}/sessions         sessions:manage
    POST   /api/admin/users/{username}/sessions/revoke  sessions:manage
    GET    /api/admin/users/{username}/activity         audit_logs:read
    PUT    /api/admin/users/{username}/permissions      permissions:manage
    POST   /api/admin/users/{username}/reset-link       users:reset
    GET    /api/admin/roles                             roles:read
    GET    /api/admin/invites                           invitations:read
    POST   /api/admin/invites                           invitations:create
    DELETE /api/admin/invites/{id}                      invitations:delete
    GET    /api/admin/audit                             audit_logs:read   (search, filters, pages)
    GET    /api/admin/audit/export                      audit_logs:export (CSV)
    GET    /api/admin/auth-events                       audit_logs:read   (sign-in activity)

Rules that stop privilege escalation (enforced here and again by the auth service):

* nobody changes their own role, suspends themselves or edits their own overrides;
* administrators (admin, manager) are only changed, suspended, reset or
  signed out by someone holding ``roles:manage`` (a manager);
* the admin and manager roles are only assigned by a manager;
* the last active manager (or, before one exists, the last active admin)
  cannot be demoted or suspended.
"""

import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from backend import audit, better_auth, permissions
from backend.account import PLANS, USAGE_DAYS, usage
from backend.artifacts import artifacts
from backend.auth import api_keys, revoke_api_keys, users
from backend.config import settings
from backend.db import ping
from backend.feedback import feedback
from backend.observability import metrics_snapshot
from backend.threads import threads

audit_log = audit.audit_log

router = APIRouter(prefix="/api/admin", tags=["admin"])

ROLES = permissions.ROLES


def _session(permission):
    return permissions.require(permission, session_only=True)


def _audit(actor, action, target, details=None, outcome="success"):
    """Audit one action (kept as a short name: every module that changes data calls it)."""

    audit.record(actor, action, target=target, details=details, outcome=outcome)


def _iso(value):
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _days():
    today = datetime.now(timezone.utc).date()
    return [(today - timedelta(days=offset)).isoformat() for offset in range(USAGE_DAYS - 1, -1, -1)]


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _counts_by_user(collection, match=None):
    pipeline = ([{"$match": match}] if match else []) + [{"$group": {"_id": "$username", "n": {"$sum": 1}}}]
    return {row["_id"]: row["n"] for row in collection.aggregate(pipeline)}


# --------------------------------------------------
# Overview
# --------------------------------------------------

@router.get("/overview")
def overview(admin=Depends(_session("admin_analytics:read"))):
    days = _days()
    today = days[-1]
    week = set(days[-7:])

    per_day = {day: {"day": day, "messages": 0, "tokens": 0, "cost_usd": 0.0, "active_users": 0} for day in days}
    active_today, active_week = set(), set()
    per_user = {}
    for doc in usage.find({"day": {"$in": days}}):
        row = per_day[doc["day"]]
        messages = doc.get("messages", 0)
        row["messages"] += messages
        row["tokens"] += doc.get("tokens", 0)
        row["cost_usd"] += doc.get("cost_usd", 0.0)
        if messages:
            row["active_users"] += 1
            per_user[doc["username"]] = per_user.get(doc["username"], 0) + messages
            if doc["day"] == today:
                active_today.add(doc["username"])
            if doc["day"] in week:
                active_week.add(doc["username"])
    series = [{**row, "cost_usd": round(row["cost_usd"], 6)} for row in per_day.values()]

    plan_counts = {plan_id: 0 for plan_id in PLANS}
    role_counts = {role: 0 for role in ROLES}
    names = {}
    total_users = disabled = 0
    for doc in users.find({}, {"username": 1, "display_name": 1, "plan": 1, "role": 1, "disabled": 1}):
        total_users += 1
        names[doc["username"]] = doc.get("display_name") or doc["username"]
        if doc.get("disabled"):
            disabled += 1
        role_counts[permissions.normalize_role(doc.get("role"))] += 1
        plan = doc.get("plan") or settings.default_plan
        plan_counts[plan if plan in plan_counts else "free"] += 1

    top_users = [
        {"username": username, "display_name": names.get(username, username), "messages": count}
        for username, count in sorted(per_user.items(), key=lambda item: item[1], reverse=True)[:6]
    ]

    artifact_types = {row["_id"]: row["n"] for row in artifacts.aggregate(
        [{"$group": {"_id": "$type", "n": {"$sum": 1}}}]
    )}
    ratings = {row["_id"]: row["n"] for row in feedback.aggregate(
        [{"$group": {"_id": "$rating", "n": {"$sum": 1}}}]
    )}
    up, down = ratings.get("up", 0), ratings.get("down", 0)

    try:
        mongodb_ok = ping()
    except Exception:  # noqa: BLE001
        mongodb_ok = False

    return {
        "kpis": {
            "users": total_users,
            "disabled_users": disabled,
            "admins": role_counts["admin"] + role_counts["manager"],
            "active_today": len(active_today),
            "active_7d": len(active_week),
            "questions_today": per_day[today]["messages"],
            "questions_14d": sum(row["messages"] for row in series),
            "tokens_14d": sum(row["tokens"] for row in series),
            "cost_14d_usd": round(sum(row["cost_usd"] for row in series), 4),
            "conversations": threads.estimated_document_count(),
            "artifacts": sum(artifact_types.values()),
            "satisfaction": round(up / (up + down), 3) if up + down else None,
            "ratings": up + down,
        },
        "days": series,
        "plans": [{"id": plan_id, "name": PLANS[plan_id]["name"], "users": n} for plan_id, n in plan_counts.items()],
        "roles": role_counts,
        "top_users": top_users,
        "artifact_types": artifact_types,
        "system": {
            "mongodb": mongodb_ok,
            "openrouter_configured": bool(settings.openrouter_api_key),
            "default_model": settings.openui_model,
            "jev_enabled": settings.jev_enabled,
            "graphiti_enabled": settings.graphiti_enabled,
            "langfuse_enabled": bool(settings.langfuse_public_key and settings.langfuse_secret_key),
            "auth_provider": "better_auth",
            "plan_limits_enforced": settings.plan_limits_enforced,
        },
        "live": metrics_snapshot(),
    }


# --------------------------------------------------
# People
# --------------------------------------------------

def _accounts(request):
    """Accounts from the Better Auth service, merged with the local mirror."""

    status, body = better_auth.call("GET", "/internal/users", request)
    if status != 200:
        better_auth.raise_for(status, body, "Could not load users.")
    mirror = {doc["username"]: doc for doc in users.find({}, {"password_hash": 0})}
    docs = []
    for account in body.get("users", []):
        email = account["email"]
        local = mirror.get(email, {})
        docs.append({
            "username": email,
            "display_name": account.get("name") or email,
            "role": permissions.normalize_role(account.get("role")),
            "plan": local.get("plan"),
            "disabled": bool(account.get("banned")),
            "email_verified": bool(account.get("email_verified")),
            "passkeys": int(account.get("passkeys") or 0),
            "created_at": account.get("created_at"),
            "last_login": account.get("last_login_at"),
            "active_sessions": account.get("active_sessions"),
            "last_seen": local.get("last_seen"),
            "perm_grants": permissions.clean_overrides(local.get("perm_grants"), grantable_only=True),
            "perm_denies": permissions.clean_overrides(local.get("perm_denies")),
        })
    return docs


def _find(docs, username):
    for doc in docs:
        if doc["username"] == username:
            return doc
    raise _bad("not_found", "User not found.", 404)


def _forward(request, action, payload, message):
    status, body = better_auth.call("POST", f"/internal/users/{action}", request, payload)
    if status not in (200, 201):
        better_auth.raise_for(status, body, message)
    better_auth.forget_user(payload.get("email", ""))
    return body


def _would_orphan(docs, username):
    """True when changing ``username`` would leave nobody able to run the workspace."""

    target = _find(docs, username)
    if target["disabled"] or not permissions.is_privileged(target["role"]):
        return False
    others = [d for d in docs if d["username"] != username and not d["disabled"]]
    if any(d["role"] == "manager" for d in others):
        return False
    # No other manager: a manager must stay; an admin may go only if another admin stays.
    return target["role"] == "manager" or not any(d["role"] == "admin" for d in others)


def _require_manageable(actor, target, what):
    """403 unless ``actor`` may act on the account ``target`` (never on themselves)."""

    if target["username"] == actor["username"]:
        raise _bad("self_change", f"You can't {what} your own account here.")
    if not permissions.can_administer(actor, target["role"]):
        _audit(actor, "access.denied", target["username"], {"attempt": what}, outcome="denied")
        raise permissions.forbidden("Only a manager can change an admin's or a manager's account.")


def _public_user(doc, actor, usage_14d, last_day, conversations, artifact_counts, key_counts):
    username = doc["username"]
    day = last_day.get(username)
    seen = doc.get("last_seen")
    is_self = username == actor["username"]
    return {
        "username": username,
        "display_name": doc["display_name"],
        "role": doc["role"],
        "role_label": permissions.ROLE_LABELS[doc["role"]],
        "plan": doc.get("plan") or settings.default_plan,
        "disabled": doc["disabled"],
        "status": "suspended" if doc["disabled"] else "active",
        "email_verified": doc["email_verified"],
        "created_at": _iso(doc.get("created_at")),
        "last_login": _iso(doc.get("last_login")),
        "last_active": _iso(seen) if seen else (f"{day}T00:00:00+00:00" if day else None),
        "active_sessions": doc.get("active_sessions"),
        "signed_in": bool(seen),
        "messages_14d": usage_14d.get(username, 0),
        "conversations": conversations.get(username, 0),
        "artifacts": artifact_counts.get(username, 0),
        "api_keys": key_counts.get(username, 0),
        "passkeys": doc.get("passkeys"),
        "perm_grants": doc["perm_grants"],
        "perm_denies": doc["perm_denies"],
        # What the signed-in administrator may do to this account (the server checks again).
        "manageable": not is_self and permissions.can_administer(actor, doc["role"]),
    }


@router.get("/users")
def list_users(request: Request, q: str | None = None, role: str | None = None, status: str | None = None,
               admin=Depends(_session("users:read"))):
    needle = (q or "").strip()[:60].lower()
    docs = _accounts(request)
    if needle:
        docs = [d for d in docs if needle in d["username"].lower() or needle in d["display_name"].lower()]
    if role:
        docs = [d for d in docs if d["role"] == role]
    if status in ("active", "suspended"):
        docs = [d for d in docs if d["disabled"] == (status == "suspended")]

    days = _days()
    usage_14d, last_day = {}, {}
    for row in usage.aggregate([
        {"$match": {"day": {"$in": days}, "messages": {"$gt": 0}}},
        {"$group": {"_id": "$username", "n": {"$sum": "$messages"}, "last": {"$max": "$day"}}},
    ]):
        usage_14d[row["_id"]] = row["n"]
        last_day[row["_id"]] = row["last"]

    conversations = _counts_by_user(threads)
    artifact_counts = _counts_by_user(artifacts)
    key_counts = _counts_by_user(api_keys, {"revoked_at": None})

    return {
        "users": [_public_user(doc, admin, usage_14d, last_day, conversations, artifact_counts, key_counts)
                  for doc in docs],
        "plans": [{"id": plan["id"], "name": plan["name"]} for plan in PLANS.values()],
        "roles": [{"id": r, "label": permissions.ROLE_LABELS[r], "description": permissions.ROLE_DESCRIPTIONS[r]}
                  for r in ROLES],
        "assignable_roles": permissions.assignable_roles(admin),
        "me": admin["username"],
        "capabilities": {
            "invite": permissions.has(admin, "invitations:create"),
            "update": permissions.has(admin, "users:update"),
            "suspend": permissions.has(admin, "users:suspend"),
            "reset": permissions.has(admin, "users:reset"),
            "sessions": permissions.has(admin, "sessions:manage"),
            "permissions": permissions.has(admin, "permissions:manage"),
            "audit": permissions.has(admin, "audit_logs:read"),
        },
        # Kept for older clients: true when the caller can change accounts at all.
        "can_manage": permissions.has(admin, "users:update"),
        "auth_provider": "better_auth",
    }


class UserPatch(BaseModel):
    role: str | None = None
    plan: str | None = None
    display_name: str | None = Field(default=None, max_length=80)
    disabled: bool | None = None


@router.patch("/users/{username}")
def update_user(username: str, payload: UserPatch, request: Request, admin=Depends(_session("users:read"))):
    docs = _accounts(request)
    doc = _find(docs, username)
    changes = {}

    if payload.display_name is not None and " ".join(payload.display_name.split()) not in ("", doc["display_name"]):
        raise _bad("self_service_name", "People change their own display name in Settings.")

    if payload.role is not None and payload.role != doc["role"]:
        if payload.role not in ROLES:
            raise _bad("invalid_role", "Unknown role.")
        if username == admin["username"]:
            raise _bad("self_change", "You can't change your own role.")
        try:
            permissions.check_role_change(admin, doc["role"], payload.role)
        except HTTPException:
            _audit(admin, "user.role_change", username, {"from": doc["role"], "to": payload.role}, outcome="denied")
            raise
        if permissions.rank(payload.role) < permissions.rank(doc["role"]) and _would_orphan(docs, username):
            raise _bad("last_admin", "The workspace needs at least one active manager or admin.")
        _forward(request, "role", {"email": username, "role": payload.role}, "Could not change the role.")
        users.update_one({"username": username}, {"$set": {"role": payload.role}})
        _audit(admin, "user.role_change", username, {"from": doc["role"], "to": payload.role})
        doc["role"] = changes["role"] = payload.role

    if payload.disabled is not None and payload.disabled != doc["disabled"]:
        permissions.check(admin, "users:suspend")
        _require_manageable(admin, doc, "suspend")
        if payload.disabled:
            if _would_orphan(docs, username):
                raise _bad("last_admin", "The workspace needs at least one active manager or admin.")
            # Suspending signs the person out everywhere; their API keys stop too.
            _forward(request, "ban", {"email": username}, "Could not suspend the account.")
            keys = revoke_api_keys(username)
            _audit(admin, "user.suspend", username, {"api_keys_revoked": keys})
        else:
            _forward(request, "unban", {"email": username}, "Could not reactivate the account.")
            _audit(admin, "user.reactivate", username, {})
        users.update_one({"username": username}, {"$set": {"disabled": payload.disabled}})
        doc["disabled"] = changes["disabled"] = payload.disabled

    if payload.plan is not None and payload.plan != (doc.get("plan") or settings.default_plan):
        permissions.check(admin, "users:update")
        if payload.plan not in PLANS:
            raise _bad("unknown_plan", "Unknown plan.")
        if username != admin["username"] and not permissions.can_administer(admin, doc["role"]):
            raise permissions.forbidden("Only a manager can change an admin's or a manager's account.")
        users.update_one({"username": username}, {"$set": {"plan": payload.plan}}, upsert=False)
        _audit(admin, "user.plan_change", username, {"plan": payload.plan})
        doc["plan"] = changes["plan"] = payload.plan

    return {
        "username": username,
        "display_name": doc["display_name"],
        "role": doc["role"],
        "role_label": permissions.ROLE_LABELS[doc["role"]],
        "plan": doc.get("plan") or settings.default_plan,
        "disabled": doc["disabled"],
        "changed": sorted(changes),
    }


@router.get("/users/{username}/sessions")
def user_sessions(username: str, request: Request, admin=Depends(_session("sessions:manage"))):
    """Signed-in devices of one person (no tokens)."""

    doc = _find(_accounts(request), username)
    if username != admin["username"] and not permissions.can_administer(admin, doc["role"]):
        raise permissions.forbidden("Only a manager can see an admin's or a manager's sessions.")
    status, body = better_auth.call("POST", "/internal/users/sessions", request, {"email": username})
    if status != 200:
        better_auth.raise_for(status, body, "Could not load the sessions.")
    return {"sessions": body.get("sessions", [])}


@router.post("/users/{username}/sessions/revoke")
def revoke_sessions(username: str, request: Request, admin=Depends(_session("sessions:manage"))):
    if username == admin["username"]:
        raise _bad("self_change", "Use Settings → Security to sign out your other devices.")
    doc = _find(_accounts(request), username)
    _require_manageable(admin, doc, "sign out")
    _forward(request, "revoke-sessions", {"email": username}, "Could not sign the person out.")
    _audit(admin, "user.sessions_revoke", username, {})
    return {"ok": True, "sessions_revoked": None}


@router.get("/users/{username}/activity")
def user_activity(username: str, request: Request, limit: int = 50, admin=Depends(_session("audit_logs:read"))):
    """What one person did, and what was done to their account (newest first)."""

    _find(_accounts(request), username)
    limit = max(1, min(200, limit))
    cursor = audit_log.find({"$or": [{"actor": username}, {"target": username}]}).sort("at", -1).limit(limit)
    return {"events": [audit.public(doc) for doc in cursor]}


class Overrides(BaseModel):
    grants: list[str] = Field(default_factory=list, max_length=100)
    denies: list[str] = Field(default_factory=list, max_length=100)


@router.put("/users/{username}/permissions")
def set_permissions(username: str, payload: Overrides, request: Request,
                    admin=Depends(_session("permissions:manage"))):
    """Grant or deny single permissions for one person, on top of their role."""

    doc = _find(_accounts(request), username)
    if username == admin["username"]:
        raise _bad("self_change", "You can't change your own permissions.")
    unknown = sorted(set(payload.grants + payload.denies) - permissions.ALL_PERMISSIONS)
    if unknown:
        raise _bad("unknown_permission", f"Unknown permission: {', '.join(unknown[:5])}.")
    role_only = sorted(set(payload.grants) & permissions.ROLE_ONLY)
    if role_only:
        raise _bad("role_only", f"{', '.join(role_only)} can only come from the manager role.", 403)
    grants = permissions.clean_overrides(payload.grants, grantable_only=True)
    denies = permissions.clean_overrides(payload.denies)
    result = users.update_one({"username": username}, {"$set": {"perm_grants": grants, "perm_denies": denies}})
    if not result.matched_count:
        # The mirror record appears at the person's first sign-in.
        raise _bad("not_signed_in_yet", "This person has not signed in yet; set overrides after their first sign-in.", 409)
    better_auth.forget_user(username)
    _audit(admin, "permission.override", username,
           {"grants": grants, "denies": denies, "before_grants": doc["perm_grants"], "before_denies": doc["perm_denies"]})
    return {"username": username, "perm_grants": grants, "perm_denies": denies,
            "permissions": sorted(permissions.effective(doc["role"], grants, denies))}


@router.get("/roles")
def roles_matrix(admin=Depends(_session("roles:read"))):
    return {**permissions.matrix(), "assignable_roles": permissions.assignable_roles(admin),
            "can_override": permissions.has(admin, "permissions:manage")}


# --------------------------------------------------
# Audit log
# --------------------------------------------------

def _audit_filters(q, actor, action, category, outcome, target, date_from, date_to):
    return {"q": q, "actor": actor, "action": action, "category": category, "outcome": outcome,
            "target": target, "date_from": date_from, "date_to": date_to}


@router.get("/audit")
def audit_search(page: int = 1, page_size: int = 50, q: str | None = None, actor: str | None = None,
                 action: str | None = None, category: str | None = None, outcome: str | None = None,
                 target: str | None = None, date_from: str | None = None, date_to: str | None = None,
                 admin=Depends(_session("audit_logs:read"))):
    try:
        result = audit.search(page=page, page_size=page_size,
                              **_audit_filters(q, actor, action, category, outcome, target, date_from, date_to))
    except ValueError as error:
        raise _bad("bad_request", str(error)) from None
    return {**result, "facets": audit.facets(), "can_export": permissions.has(admin, "audit_logs:export")}


@router.get("/audit/export")
def audit_export(q: str | None = None, actor: str | None = None, action: str | None = None,
                 category: str | None = None, outcome: str | None = None, target: str | None = None,
                 date_from: str | None = None, date_to: str | None = None,
                 admin=Depends(_session("audit_logs:export"))):
    filters = _audit_filters(q, actor, action, category, outcome, target, date_from, date_to)
    try:
        text, rows = audit.export_csv(**filters)
    except ValueError as error:
        raise _bad("bad_request", str(error)) from None
    _audit(admin, "audit.export", "audit_log", {"rows": rows, **{k: v for k, v in filters.items() if v}})
    name = f"audit-log-{datetime.now(timezone.utc):%Y%m%d-%H%M}.csv"
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/auth-events")
def auth_events(request: Request, page: int = 1, page_size: int = 50, email: str | None = None,
                action: str | None = None, date_from: str | None = None, date_to: str | None = None,
                admin=Depends(_session("audit_logs:read"))):
    """Sign-in activity recorded by the auth service (sign-ins, failures, lockouts, resets)."""

    payload = {"page": max(1, page), "page_size": max(1, min(200, page_size)), "email": email, "action": action,
               "date_from": date_from, "date_to": date_to}
    status, body = better_auth.call("POST", "/internal/events", request, payload)
    if status != 200:
        better_auth.raise_for(status, body, "Could not load sign-in activity.")
    return body


# --------------------------------------------------
# Invite and password links
# --------------------------------------------------

class NewInvite(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    role: str = permissions.DEFAULT_ROLE
    email: str | None = Field(default=None, max_length=254)


@router.get("/invites")
def list_invites(request: Request, admin=Depends(_session("invitations:read"))):
    status, body = better_auth.call("GET", "/internal/invites", request)
    if status != 200:
        better_auth.raise_for(status, body, "Could not load invites.")
    return body


@router.post("/invites", status_code=201)
def create_invite(payload: NewInvite, request: Request, admin=Depends(_session("invitations:create"))):
    if payload.role not in ROLES:
        raise _bad("invalid_role", "Unknown role.")
    if payload.role not in permissions.assignable_roles(admin):
        _audit(admin, "invite.create", payload.name, {"role": payload.role}, outcome="denied")
        raise permissions.forbidden("Only a manager can invite an admin or a manager.")
    body_in = {"name": payload.name, "role": payload.role}
    if payload.email and payload.email.strip():
        body_in["email"] = payload.email.strip().lower()
    status, body = better_auth.call("POST", "/internal/invites", request, body_in)
    if status != 201:
        better_auth.raise_for(status, body, "Could not create the invite.")
    _audit(admin, "invite.create", body.get("name"),
           {"role": payload.role, "expires_at": body.get("expires_at"), "emailed": bool(body.get("emailed"))})
    return body


@router.delete("/invites/{invite_id}")
def revoke_invite(invite_id: str, request: Request, admin=Depends(_session("invitations:delete"))):
    if not re.fullmatch(r"[a-f0-9]{24}", invite_id):
        raise _bad("not_found", "Invite not found.", 404)
    status, body = better_auth.call("DELETE", f"/internal/invites/{invite_id}", request)
    if status != 200:
        better_auth.raise_for(status, body, "Could not revoke the invite.")
    _audit(admin, "invite.revoke", invite_id)
    return {"ok": True}


@router.post("/users/{username}/reset-link", status_code=201)
def create_reset_link(username: str, request: Request, admin=Depends(_session("users:reset"))):
    doc = _find(_accounts(request), username)
    _require_manageable(admin, doc, "reset")
    body = _forward(request, "reset-link", {"email": username}, "Could not create the password link.")
    # The person is getting a new password: keys made under the old one stop now.
    keys = revoke_api_keys(username)
    _audit(admin, "user.password_link", username, {"api_keys_revoked": keys})
    return body
