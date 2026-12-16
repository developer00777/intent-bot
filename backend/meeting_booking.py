"""Book a meeting with the team from inside the chat (Zoom).

Offered only when the person asks for a meeting, a demo or to talk to the team
(``is_meeting_request``); never shown after ordinary data answers.

How it works
------------
* **Host**: the team's Zoom account is the one connected (Admin > Team Zoom
  account, OAuth) by a manager, or by the app user named in
  ``BOOKING_HOST_USERNAME``. Meetings are created on
  that account through the existing, documented Zoom Meetings API
  (``backend/zoom_meetings.py``); secrets and tokens never reach the browser.
* **Availability** is calculated, never invented: the team's working hours
  (``BOOKING_HOURS``, ``BOOKING_DAYS``, ``BOOKING_TIMEZONE``) minus meetings
  already booked here minus the host's real upcoming Zoom meetings
  (``GET /users/me/meetings?type=upcoming``). If Zoom cannot be read, no slots
  are offered. Another busy source (for example Google Calendar free/busy) can
  be added to ``BUSY_SOURCES``; none is configured by default.
* **No double booking**: a slot is reserved by a unique index on
  ``active_slot`` *before* Zoom is called; availability is recalculated right
  before reserving. A failed Zoom call releases the reservation.
* **Confirmed only on success**: a booking is ``confirmed`` only when Zoom
  answered 201 with a join link. Cancel deletes the Zoom meeting; reschedule
  reserves the new slot first, then moves the Zoom meeting.
* **Calendar event**: ``GET /api/bookings/{id}/ics`` returns a standard
  iCalendar event with the join link, to add to any calendar.
* Nothing from datasets is attached to the meeting; only the name, e-mail and
  the optional topic the person typed are stored and sent to Zoom.

Environment
-----------
``BOOKING_HOST_USERNAME`` (optional: by default the Zoom account a manager
connected under Admin > Team Zoom account), ``BOOKING_TIMEZONE`` (default UTC),
``BOOKING_HOURS`` (``09:00-17:00``), ``BOOKING_DAYS`` (``mon,tue,wed,thu,fri``),
``BOOKING_SLOT_MINUTES`` (30), ``BOOKING_DAYS_AHEAD`` (14),
``BOOKING_MIN_NOTICE_HOURS`` (12), ``BOOKING_REQUIRE_WORK_EMAIL`` (true), plus
the Zoom settings of ``backend/zoom_meetings.py``.

    GET    /api/bookings/availability        -> configured? dates with free slots, slots of one date
    POST   /api/bookings                     -> book a slot (recheck, reserve, create the Zoom meeting)
    GET    /api/bookings/mine                -> own bookings
    POST   /api/bookings/{id}/reschedule     -> move to another free slot
    DELETE /api/bookings/{id}                -> cancel (owner or admin)
    GET    /api/bookings/{id}/ics            -> calendar event file
"""

import os
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from backend import permissions, zoom_meetings
from backend.db import db

router = APIRouter(prefix="/api/bookings", tags=["bookings"])
bookings = db["app_bookings"]

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
             "aol.com", "icloud.com", "me.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "yandex.com",
             "zoho.com", "rediffmail.com"}
EMAIL = zoom_meetings.EMAIL

_MEETING_WORDS = re.compile(
    r"\b(book|schedule|set\s*up|arrange|organi[sz]e|plan|request|get)\b[^.?!]{0,40}\b(meeting|call|demo|zoom|session)\b"
    r"|\b(talk|speak|chat|meet)\s+(to|with)\s+(your|the|a|someone\s+(from|on)\s+(your|the))?\s*(team|sales|expert|"
    r"specialist|someone|person|human)\b"
    r"|\b(want|like|need|can i (have|get))\b[^.?!]{0,20}\bdemo\b"
    r"|\bdiscuss\b[^.?!]{0,40}\bwith (your|the) team\b", re.I)


def is_meeting_request(question):
    """True only for an explicit wish to meet, get a demo or talk to the team."""

    return bool(_MEETING_WORDS.search(question or ""))


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def settings():
    zone = os.getenv("BOOKING_TIMEZONE", "UTC").strip() or "UTC"
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = "UTC"
    hours = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", os.getenv("BOOKING_HOURS", "09:00-17:00").strip())
    start, end = (time(int(hours[1]), int(hours[2])), time(int(hours[3]), int(hours[4]))) if hours else (time(9), time(17))
    days = [d.strip().lower()[:3] for d in os.getenv("BOOKING_DAYS", "mon,tue,wed,thu,fri").split(",")]

    def number(name, default, low, high):
        try:
            return max(low, min(high, int(os.getenv(name, default))))
        except ValueError:
            return default

    return {
        "host": host_username(),
        "timezone": zone,
        "start": start,
        "end": end,
        "days": [DAY_NAMES.index(d) for d in days if d in DAY_NAMES],
        "slot": number("BOOKING_SLOT_MINUTES", 30, 15, 120),
        "ahead": number("BOOKING_DAYS_AHEAD", 14, 1, 60),
        "notice": number("BOOKING_MIN_NOTICE_HOURS", 12, 0, 168),
        "work_email": os.getenv("BOOKING_REQUIRE_WORK_EMAIL", "true").strip().lower() not in {"0", "false", "no"},
    }


def host_username():
    """The app user whose Zoom connection hosts booked meetings.

    ``BOOKING_HOST_USERNAME`` when set; otherwise the earliest Zoom connection
    made by a manager (the role is recorded when Zoom is connected).
    """

    configured_host = os.getenv("BOOKING_HOST_USERNAME", "").strip()
    if configured_host:
        return configured_host
    doc = zoom_meetings.connections.find_one({"role": "manager"}, {"username": 1}, sort=[("connected_at", 1)])
    return (doc or {}).get("username", "")


def status():
    """Whether booking can work, and why not (shown in the chat instead of fake slots)."""

    s = settings()
    if not zoom_meetings.configured():
        return False, "Meeting booking is not set up yet: the server has no Zoom app configured."
    if not s["host"]:
        return False, ("Meeting booking is not set up yet: a manager needs to connect the team Zoom account "
                       "(Admin > Team Zoom account).")
    if not zoom_meetings.connections.find_one({"username": s["host"]}, {"_id": 1}):
        return False, "Meeting booking is not set up yet: the team's Zoom account is not connected."
    return True, None


def ensure_indexes():
    bookings.create_index("active_slot", unique=True, sparse=True)
    bookings.create_index([("username", 1), ("start", -1)])


# --------------------------------------------------
# Availability
# --------------------------------------------------

def _utc(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _slot_key(start):
    return _utc(start).strftime("%Y-%m-%dT%H:%MZ")


def _booked_busy(start, end, exclude=None):
    query = {"active_slot": {"$exists": True}, "start": {"$lt": end}, "end": {"$gt": start}}
    if exclude:
        query["_id"] = {"$ne": exclude}
    return [(_utc(b["start"]), _utc(b["end"])) for b in bookings.find(query, {"start": 1, "end": 1})]


def _zoom_busy(start, end):
    """The host's real upcoming Zoom meetings. Raises when Zoom cannot be read (no guessing)."""

    host = settings()["host"]
    response = zoom_meetings._api(host, "GET", "/users/me/meetings", params={"type": "upcoming", "page_size": 300})
    if response.status_code != 200:
        raise zoom_meetings._zoom_error(response)
    busy = []
    for meeting in response.json().get("meetings") or []:
        begin = meeting.get("start_time")
        if not begin:
            continue  # recurring meetings without a fixed time
        try:
            first = _utc(datetime.fromisoformat(begin.replace("Z", "+00:00")))
        except ValueError:
            continue
        last = first + timedelta(minutes=int(meeting.get("duration") or 30))
        if first < end and last > start:
            busy.append((first, last))
    return busy


BUSY_SOURCES = [_zoom_busy]


def free_slots(range_start, range_end, now=None, exclude=None, busy_sources=None):
    """Free slots (UTC start times) between two instants, from working hours minus busy time."""

    s = settings()
    zone = ZoneInfo(s["timezone"])
    now = _utc(now or datetime.now(timezone.utc))
    earliest = max(_utc(range_start), now + timedelta(hours=s["notice"]))
    latest = min(_utc(range_end), now + timedelta(days=s["ahead"]))
    if earliest >= latest:
        return []
    busy = _booked_busy(earliest, latest, exclude)
    for source in (BUSY_SOURCES if busy_sources is None else busy_sources):
        busy.extend(source(earliest, latest))
    step = timedelta(minutes=s["slot"])
    slots = []
    day = earliest.astimezone(zone).date()
    while day <= latest.astimezone(zone).date():
        if day.weekday() in s["days"]:
            cursor = datetime.combine(day, s["start"], zone)
            close = datetime.combine(day, s["end"], zone)
            while cursor + step <= close:
                begin, finish = _utc(cursor), _utc(cursor + step)
                if begin >= earliest and finish <= latest and not any(b < finish and e > begin for b, e in busy):
                    slots.append(begin)
                cursor += step
        day += timedelta(days=1)
    return slots


def _zone(name):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise _bad("bad_timezone", "Unknown time zone.") from None


@router.get("/availability")
def availability(day: str | None = None, tz: str = "UTC",
                 user=Depends(permissions.require("chat:create", session_only=True))):
    """Dates with free slots in the next days, and the slots of one date (in the person's time zone)."""

    ok, reason = status()
    s = settings()
    viewer = _zone(tz)
    if not ok:
        return {"configured": False, "message": reason, "dates": [], "slots": [], "timezone": tz,
                "team_timezone": s["timezone"]}
    now = datetime.now(timezone.utc)
    slots = free_slots(now, now + timedelta(days=s["ahead"]), now)
    dates = sorted({slot.astimezone(viewer).date().isoformat() for slot in slots})
    chosen = []
    if day:
        try:
            wanted = date.fromisoformat(day)
        except ValueError:
            raise _bad("bad_request", "Use a date like 2026-12-18.") from None
        chosen = [{"start": slot.isoformat().replace("+00:00", "Z"),
                   "label": slot.astimezone(viewer).strftime("%H:%M")}
                  for slot in slots if slot.astimezone(viewer).date() == wanted]
    return {"configured": True, "timezone": tz, "team_timezone": s["timezone"], "slot_minutes": s["slot"],
            "dates": dates, "slots": chosen}


# --------------------------------------------------
# Booking, cancelling, rescheduling
# --------------------------------------------------

class BookingRequest(BaseModel):
    start: str = Field(description="Slot start, ISO 8601 UTC as returned by /availability")
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    topic: str = Field("", max_length=300)
    timezone: str = Field("UTC", max_length=64)
    thread_id: str | None = Field(None, max_length=64)

    @field_validator("email")
    @classmethod
    def _email(cls, value):
        value = value.strip()
        if not EMAIL.match(value):
            raise ValueError("Enter a valid e-mail address.")
        return value

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown time zone.") from None
        return value


class RescheduleRequest(BaseModel):
    start: str


def _parse_start(text):
    try:
        return _utc(datetime.fromisoformat(str(text).replace("Z", "+00:00")))
    except ValueError:
        raise _bad("bad_request", "The slot time is not valid.") from None


def _check_free(start, exclude=None):
    """Recalculate availability for exactly this slot right before reserving it."""

    s = settings()
    end = start + timedelta(minutes=s["slot"])
    if start not in free_slots(start, end, exclude=exclude):
        raise _bad("slot_taken", "That time is no longer available. Pick another slot.", 409)
    return end


def _public(doc):
    return {
        "id": doc["_id"], "status": doc["status"], "name": doc.get("name"), "email": doc.get("email"),
        "topic": doc.get("topic") or "", "start": _utc(doc["start"]).isoformat().replace("+00:00", "Z"),
        "end": _utc(doc["end"]).isoformat().replace("+00:00", "Z"), "timezone": doc.get("timezone"),
        "join_url": doc.get("join_url") if doc["status"] == "confirmed" else None,
        "meeting_id": doc.get("meeting_id"), "thread_id": doc.get("thread_id"),
    }


def _audit(user, action, target, details):
    try:
        from backend.admin import _audit as write

        write(user, action, target, details)
    except Exception:  # noqa: BLE001 - auditing never blocks a booking
        pass


@router.post("", status_code=201)
def book(payload: BookingRequest, user=Depends(permissions.require("chat:create", session_only=True))):
    ok, reason = status()
    if not ok:
        raise _bad("booking_not_configured", reason, 503)
    s = settings()
    domain = payload.email.rsplit("@", 1)[-1].lower()
    if s["work_email"] and domain in FREE_MAIL:
        raise _bad("work_email", "Please use your work e-mail address.")
    start = _parse_start(payload.start)
    end = _check_free(start)
    booking_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    doc = {"_id": booking_id, "status": "pending", "active_slot": _slot_key(start), "start": start, "end": end,
           "username": user["username"], "name": payload.name.strip(), "email": payload.email,
           "topic": payload.topic.strip(), "timezone": payload.timezone, "thread_id": payload.thread_id,
           "created_at": now}
    try:
        bookings.insert_one(doc)
    except DuplicateKeyError:
        raise _bad("slot_taken", "That time was just booked by someone else. Pick another slot.", 409) from None
    zone = ZoneInfo(s["timezone"])
    body = {
        "topic": (f"Meeting with {doc['name']}" + (f": {doc['topic']}" if doc["topic"] else ""))[:200],
        "type": 2, "start_time": start.astimezone(zone).strftime("%Y-%m-%dT%H:%M:%S"), "timezone": s["timezone"],
        "duration": s["slot"], "agenda": doc["topic"][:2000],
        "settings": {"waiting_room": True, "join_before_host": False,
                     "meeting_invitees": [{"email": doc["email"]}]},
    }
    try:
        response = zoom_meetings._api(s["host"], "POST", "/users/me/meetings", json=body)
        if response.status_code != 201:
            raise zoom_meetings._zoom_error(response)
        meeting = response.json()
        if not meeting.get("join_url"):
            raise _bad("zoom_error", "Zoom did not return a join link, so the meeting is not confirmed.", 502)
    except BaseException:
        bookings.delete_one({"_id": booking_id})  # release the slot: nothing was booked
        raise
    bookings.update_one({"_id": booking_id}, {"$set": {"status": "confirmed", "meeting_id": meeting.get("id"),
                                                       "join_url": meeting["join_url"], "confirmed_at": now}})
    _audit(user, "booking.create", booking_id, {"meeting_id": meeting.get("id"), "start": doc["active_slot"]})
    return {"booked": True, "booking": _public(bookings.find_one({"_id": booking_id}))}


def _own(booking_id, user):
    doc = bookings.find_one({"_id": str(booking_id)[:64]})
    if not doc or (doc["username"] != user["username"] and not permissions.has(user, "users:update")):
        raise _bad("not_found", "Booking not found.", 404)
    return doc


@router.get("/mine")
def mine(user=Depends(permissions.require("chat:create", session_only=True))):
    docs = bookings.find({"username": user["username"], "status": {"$in": ["confirmed", "cancelled"]}}).sort("start", -1)
    return {"bookings": [_public(d) for d in docs.limit(50)]}


@router.delete("/{booking_id}")
def cancel(booking_id: str, user=Depends(permissions.require("chat:create", session_only=True))):
    doc = _own(booking_id, user)
    if doc["status"] != "confirmed":
        raise _bad("not_active", "Only a confirmed booking can be cancelled.", 409)
    if doc.get("meeting_id"):
        response = zoom_meetings._api(settings()["host"], "DELETE", f"/meetings/{doc['meeting_id']}")
        if response.status_code not in (204, 404):  # 404: already deleted in Zoom
            raise zoom_meetings._zoom_error(response)
    bookings.update_one({"_id": doc["_id"]}, {"$set": {"status": "cancelled",
                                                      "cancelled_at": datetime.now(timezone.utc)},
                                             "$unset": {"active_slot": ""}})
    _audit(user, "booking.cancel", doc["_id"], {"meeting_id": doc.get("meeting_id")})
    return {"cancelled": True, "booking": _public(bookings.find_one({"_id": doc["_id"]}))}


@router.post("/{booking_id}/reschedule")
def reschedule(booking_id: str, payload: RescheduleRequest,
               user=Depends(permissions.require("chat:create", session_only=True))):
    doc = _own(booking_id, user)
    if doc["status"] != "confirmed":
        raise _bad("not_active", "Only a confirmed booking can be moved.", 409)
    s = settings()
    start = _parse_start(payload.start)
    end = _check_free(start, exclude=doc["_id"])
    old = {"active_slot": doc["active_slot"], "start": doc["start"], "end": doc["end"]}
    try:  # reserve the new slot first: the unique index refuses a slot someone else holds
        bookings.update_one({"_id": doc["_id"]}, {"$set": {"active_slot": _slot_key(start), "start": start, "end": end}})
    except DuplicateKeyError:
        raise _bad("slot_taken", "That time was just booked by someone else. Pick another slot.", 409) from None
    zone = ZoneInfo(s["timezone"])
    try:
        response = zoom_meetings._api(s["host"], "PATCH", f"/meetings/{doc['meeting_id']}", json={
            "start_time": start.astimezone(zone).strftime("%Y-%m-%dT%H:%M:%S"), "timezone": s["timezone"],
            "duration": s["slot"]})
        if response.status_code != 204:
            raise zoom_meetings._zoom_error(response)
    except BaseException:
        bookings.update_one({"_id": doc["_id"]}, {"$set": old})  # Zoom did not move it: keep the old time
        raise
    _audit(user, "booking.reschedule", doc["_id"], {"from": old["active_slot"], "to": _slot_key(start)})
    return {"rescheduled": True, "booking": _public(bookings.find_one({"_id": doc["_id"]}))}


def _ics_text(value):
    return re.sub(r"([,;\\])", r"\\\1", str(value or "")).replace("\n", "\\n")


@router.get("/{booking_id}/ics")
def ics(booking_id: str, user=Depends(permissions.require("chat:create", session_only=True))):
    doc = _own(booking_id, user)
    if doc["status"] != "confirmed":
        raise _bad("not_active", "Only a confirmed booking has a calendar event.", 409)
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Intent Bot//Bookings//EN", "METHOD:PUBLISH", "BEGIN:VEVENT",
        f"UID:{doc['_id']}@bookings", f"DTSTAMP:{datetime.now(timezone.utc).strftime(stamp)}",
        f"DTSTART:{_utc(doc['start']).strftime(stamp)}", f"DTEND:{_utc(doc['end']).strftime(stamp)}",
        f"SUMMARY:{_ics_text('Meeting with the team' + (': ' + doc['topic'] if doc.get('topic') else ''))}",
        f"DESCRIPTION:{_ics_text('Join Zoom meeting: ' + (doc.get('join_url') or ''))}",
        f"LOCATION:{_ics_text(doc.get('join_url') or 'Zoom')}", "END:VEVENT", "END:VCALENDAR", "",
    ]
    return Response("\r\n".join(lines), media_type="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="meeting-{doc["_id"][:8]}.ics"'})
