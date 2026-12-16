"""Zoom meetings: connect a Zoom account (OAuth) and create / list meetings.

Follows Zoom's documented user-level OAuth flow and Meetings API:

* authorize   https://zoom.us/oauth/authorize?response_type=code&client_id&redirect_uri&state
* token       POST https://zoom.us/oauth/token (Basic client_id:client_secret)
              grant_type=authorization_code | refresh_token. Refresh tokens rotate:
              the newest one is always stored.
* revoke      POST https://zoom.us/oauth/revoke  token=<access token>
* create      POST https://api.zoom.us/v2/users/me/meetings  -> 201
* list        GET  https://api.zoom.us/v2/users/me/meetings?type=upcoming

Scopes to add to the Zoom app: meeting:write:meeting, meeting:read:list_meetings,
user:read:user.

Secrets stay on the server: the client secret is an environment variable and
tokens are stored encrypted (Fernet) per user in ``app_zoom_connections``.
The browser only ever sees whether a connection exists and the meetings'
join links. A meeting is reported as created only when Zoom answers 201.

Environment: ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET, ZOOM_REDIRECT_URI (the
backend's /api/integrations/zoom/callback as Zoom calls it), optional
ZOOM_TOKEN_KEY (encryption secret; defaults to one derived from
AUTH_INTERNAL_SECRET) and ZOOM_SCHEDULER_URL.

    GET    /api/integrations/zoom/status      -> configured? connected? scheduler link
    GET    /api/integrations/zoom/connect     -> {url}: Zoom's consent page (one-time state)
    GET    /api/integrations/zoom/callback    -> Zoom redirects here; stores tokens, back to the app
    POST   /api/integrations/zoom/meetings    -> create a meeting
    GET    /api/integrations/zoom/meetings    -> upcoming meetings
    DELETE /api/integrations/zoom/connection  -> revoke and forget the tokens
"""

import base64
import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator

from backend import permissions
from backend.config import settings
from backend.db import db

router = APIRouter(prefix="/api/integrations/zoom", tags=["integrations"])

AUTHORIZE_URL = "https://zoom.us/oauth/authorize"
TOKEN_URL = "https://zoom.us/oauth/token"
REVOKE_URL = "https://zoom.us/oauth/revoke"
API_URL = "https://api.zoom.us/v2"
DEFAULT_SCHEDULER_URL = ""  # no booking page unless ZOOM_SCHEDULER_URL is set
STATE_MINUTES = 10
TIMEOUT = 15.0
MAX_INVITEES = 50

connections = db["app_zoom_connections"]
states = db["app_zoom_oauth_states"]

EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[A-Za-z]{2,}$")


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def config():
    return {
        "client_id": os.getenv("ZOOM_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("ZOOM_CLIENT_SECRET", "").strip(),
        "redirect_uri": os.getenv("ZOOM_REDIRECT_URI", "").strip(),
    }


def configured():
    c = config()
    return bool(c["client_id"] and c["client_secret"] and c["redirect_uri"].startswith(("https://", "http://127.0.0.1",
                                                                                       "http://localhost")))


def scheduler_url():
    value = os.getenv("ZOOM_SCHEDULER_URL", DEFAULT_SCHEDULER_URL).strip()
    if not value:
        return None
    host = re.sub(r"^https://([^/]+).*$", r"\1", value).lower()
    return value if value.startswith("https://") and (host == "zoom.us" or host.endswith(".zoom.us")) else None


def ensure_indexes():
    connections.create_index("username", unique=True)
    states.create_index("expires_at", expireAfterSeconds=0)


# --------------------------------------------------
# Token storage (encrypted at rest)
# --------------------------------------------------

def _fernet():
    from cryptography.fernet import Fernet

    secret = os.getenv("ZOOM_TOKEN_KEY") or os.getenv("AUTH_INTERNAL_SECRET") or ""
    if len(secret) < 16:
        raise _bad("zoom_not_configured", "Zoom token encryption is not configured (ZOOM_TOKEN_KEY).", 503)
    key = base64.urlsafe_b64encode(hashlib.sha256(b"zoom-tokens:" + secret.encode()).digest())
    return Fernet(key)


def _seal(text):
    return _fernet().encrypt(text.encode()).decode()


def _open(token):
    return _fernet().decrypt(token.encode()).decode()


def _basic():
    c = config()
    raw = f"{c['client_id']}:{c['client_secret']}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


def _store(username, tokens):
    now = datetime.now(timezone.utc)
    connections.update_one({"username": username}, {"$set": {
        "username": username,
        "access_token": _seal(tokens["access_token"]),
        "refresh_token": _seal(tokens["refresh_token"]),
        "expires_at": now + timedelta(seconds=int(tokens.get("expires_in") or 3600) - 60),
        "scope": tokens.get("scope"),
        "updated_at": now,
    }, "$setOnInsert": {"connected_at": now}}, upsert=True)


def _remember_profile(username):
    """Name and e-mail of the connected Zoom user (scope user:read:user), shown in the Meetings panel."""

    try:
        response = _api(username, "GET", "/users/me")
        if response.status_code == 200:
            me = response.json()
            name = " ".join(p for p in (me.get("first_name"), me.get("last_name")) if p) or me.get("display_name")
            connections.update_one({"username": username}, {"$set": {"zoom_user": {
                "name": (name or "")[:120], "email": (me.get("email") or "")[:200]}}})
    except Exception:  # noqa: BLE001 - the connection works without the profile
        pass


def _zoom_error(response):
    try:
        body = response.json()
    except ValueError:
        body = {}
    reason = body.get("reason") or body.get("message") or body.get("error_description") or body.get("error")
    if response.status_code == 429:
        return _bad("zoom_rate_limited", "Zoom's rate limit was reached. Wait a moment and try again.", 429)
    if response.status_code in (401, 403):
        return _bad("zoom_unauthorized", "Zoom refused the request"
                    + (f" ({reason})" if reason else "") + ". Reconnect your Zoom account; check the app's scopes.", 502)
    return _bad("zoom_error", "Zoom returned an error" + (f": {reason}" if reason else f" ({response.status_code})."), 502)


def _refresh(username, doc):
    response = httpx.post(TOKEN_URL, headers=_basic(), timeout=TIMEOUT,
                          data={"grant_type": "refresh_token", "refresh_token": _open(doc["refresh_token"])})
    if response.status_code != 200:
        if response.status_code in (400, 401):
            connections.delete_one({"username": username})
            raise _bad("zoom_reconnect", "The Zoom connection expired. Connect your Zoom account again.", 409)
        raise _zoom_error(response)
    _store(username, response.json())  # Zoom rotates refresh tokens: keep the newest
    return connections.find_one({"username": username})


def _access_token(username):
    doc = connections.find_one({"username": username})
    if not doc:
        raise _bad("zoom_not_connected", "Connect your Zoom account first.", 409)
    expires = doc.get("expires_at")
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if not expires or expires <= datetime.now(timezone.utc):
        doc = _refresh(username, doc)
    return doc


def _api(username, method, path, **kwargs):
    """Call the Zoom API as the user; refresh once if the token was rejected."""

    doc = _access_token(username)
    for attempt in (1, 2):
        response = httpx.request(method, API_URL + path, timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {_open(doc['access_token'])}"}, **kwargs)
        if response.status_code == 401 and attempt == 1:
            doc = _refresh(username, doc)
            continue
        return response
    return response


# --------------------------------------------------
# API
# --------------------------------------------------

@router.get("/status")
def status(user=Depends(permissions.require("chat:create", session_only=True))):
    doc = connections.find_one({"username": user["username"]}, {"connected_at": 1, "scope": 1, "zoom_user": 1})
    return {
        "configured": configured(),
        "connected": bool(doc),
        "zoom_user": (doc or {}).get("zoom_user"),
        "connected_at": doc["connected_at"].isoformat() if doc and doc.get("connected_at") else None,
        "scheduler_url": scheduler_url(),
        "message": None if configured() else
        "Zoom meeting creation is not configured yet. An administrator must set ZOOM_CLIENT_ID, "
        "ZOOM_CLIENT_SECRET and ZOOM_REDIRECT_URI on the server.",
    }


@router.get("/connect")
def connect(user=Depends(permissions.require("chat:create", session_only=True))):
    if not configured():
        raise _bad("zoom_not_configured", "Zoom meeting creation is not configured yet.", 503)
    state = secrets.token_urlsafe(32)
    states.insert_one({"_id": hashlib.sha256(state.encode()).hexdigest(), "username": user["username"],
                       "expires_at": datetime.now(timezone.utc) + timedelta(minutes=STATE_MINUTES)})
    c = config()
    query = httpx.QueryParams({"response_type": "code", "client_id": c["client_id"],
                               "redirect_uri": c["redirect_uri"], "state": state})
    return {"url": f"{AUTHORIZE_URL}?{query}"}


def _back(result):
    return RedirectResponse(f"{settings.frontend_url.rstrip('/')}/?zoom={result}", status_code=302)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
             user=Depends(permissions.require("chat:create", session_only=True))):
    """Zoom sends the browser back here. The state must be one this user asked for, unused and fresh."""

    if error or not code or not state:
        return _back("cancelled")
    record = states.find_one_and_delete({"_id": hashlib.sha256(state.encode()).hexdigest()})
    expires = (record or {}).get("expires_at")
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if not record or record.get("username") != user["username"] or not expires or expires < datetime.now(timezone.utc):
        return _back("invalid_state")
    try:
        response = httpx.post(TOKEN_URL, headers=_basic(), timeout=TIMEOUT,
                              data={"grant_type": "authorization_code", "code": code,
                                    "redirect_uri": config()["redirect_uri"]})
    except httpx.HTTPError:
        return _back("error")
    if response.status_code != 200 or not response.json().get("access_token"):
        return _back("error")
    _store(user["username"], response.json())
    # The role at connection time: a manager's connection hosts meetings booked in the chat
    # (backend/meeting_booking.py) unless BOOKING_HOST_USERNAME names someone else.
    connections.update_one({"username": user["username"]},
                           {"$set": {"role": permissions.normalize_role(user.get("role"))}})
    _remember_profile(user["username"])
    _audit(user, "zoom.connect", {})
    return _back("connected")


class MeetingRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    agenda: str = Field("", max_length=2000)
    start_time: str = Field(description="Local date and time, YYYY-MM-DDTHH:MM")
    timezone: str = Field("UTC", max_length=64)
    duration: int = Field(30, ge=5, le=1440)
    invitees: list[str] = Field(default_factory=list, max_length=MAX_INVITEES)
    waiting_room: bool = True
    join_before_host: bool = False
    passcode: str | None = Field(None, max_length=10)

    @field_validator("start_time")
    @classmethod
    def _start(cls, value):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?", value or ""):
            raise ValueError("Use the format YYYY-MM-DDTHH:MM.")
        return value if len(value) == 19 else value + ":00"

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown time zone.") from None
        return value

    @field_validator("invitees")
    @classmethod
    def _emails(cls, value):
        clean = []
        for email in value:
            email = email.strip()
            if not EMAIL.match(email):
                raise ValueError(f"'{email}' is not an e-mail address.")
            if email.lower() not in {e.lower() for e in clean}:
                clean.append(email)
        return clean

    @field_validator("passcode")
    @classmethod
    def _passcode(cls, value):
        if value and not re.fullmatch(r"[A-Za-z0-9@\-_*]{1,10}", value):
            raise ValueError("A passcode has up to 10 letters, digits or @ - _ *.")
        return value or None


def _meeting(body):
    return {key: body.get(key) for key in ("id", "topic", "start_time", "timezone", "duration", "join_url", "agenda")
            if body.get(key) is not None}


@router.post("/meetings", status_code=201)
def create_meeting(payload: MeetingRequest, user=Depends(permissions.require("chat:create", session_only=True))):
    if not configured():
        raise _bad("zoom_not_configured", "Zoom meeting creation is not configured yet.", 503)
    start = datetime.fromisoformat(payload.start_time).replace(tzinfo=ZoneInfo(payload.timezone))
    if start < datetime.now(timezone.utc) - timedelta(minutes=5):
        raise _bad("bad_request", "The start time is in the past.")
    body = {
        "topic": payload.topic, "type": 2, "start_time": payload.start_time, "timezone": payload.timezone,
        "duration": payload.duration, "agenda": payload.agenda,
        "settings": {"waiting_room": payload.waiting_room, "join_before_host": payload.join_before_host,
                     "meeting_invitees": [{"email": e} for e in payload.invitees]},
    }
    if payload.passcode:
        body["password"] = payload.passcode
    response = _api(user["username"], "POST", "/users/me/meetings", json=body)
    if response.status_code != 201:
        raise _zoom_error(response)
    meeting = _meeting(response.json())
    if not meeting.get("join_url"):
        raise _bad("zoom_error", "Zoom did not return a join link, so the meeting is not confirmed.", 502)
    _audit(user, "zoom.meeting_create", {"meeting_id": meeting.get("id"), "invitees": len(payload.invitees)})
    return {"created": True, "meeting": meeting}


@router.get("/meetings")
def list_meetings(user=Depends(permissions.require("chat:create", session_only=True))):
    if not configured():
        raise _bad("zoom_not_configured", "Zoom meeting creation is not configured yet.", 503)
    response = _api(user["username"], "GET", "/users/me/meetings", params={"type": "upcoming", "page_size": 30})
    if response.status_code != 200:
        raise _zoom_error(response)
    return {"meetings": [_meeting(m) for m in response.json().get("meetings") or []]}


@router.delete("/connection")
def disconnect(user=Depends(permissions.require("chat:create", session_only=True))):
    doc = connections.find_one({"username": user["username"]})
    if doc and configured():
        try:
            httpx.post(REVOKE_URL, headers=_basic(), timeout=TIMEOUT, data={"token": _open(doc["access_token"])})
        except Exception:  # noqa: BLE001 - the local tokens are removed either way
            pass
    connections.delete_one({"username": user["username"]})
    if doc:
        _audit(user, "zoom.disconnect", {})
    return {"connected": False}


def _audit(user, action, details):
    try:
        from backend.admin import _audit as write

        write(user, action, user["username"], details)
    except Exception:  # noqa: BLE001 - auditing never blocks the integration
        pass
