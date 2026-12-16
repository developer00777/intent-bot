"""In-chat meeting booking: intent, availability, double-booking, Zoom confirmation, cancel, reschedule.

Zoom is replaced by a fake with the documented status codes (201 create,
204 delete/patch, 200 list); no network call is made.
"""

from datetime import datetime, timedelta, timezone

import pytest

from backend import meeting_booking, zoom_meetings
from tests.test_data_pipeline import clients  # noqa: F401 - fixture reused

HOST = "teamhost"


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class FakeZoom:
    def __init__(self):
        self.calls = []
        self.fail_create = False
        self.upcoming = []

    def __call__(self, username, method, path, **kwargs):
        self.calls.append((username, method, path, kwargs.get("json")))
        if method == "GET":
            return FakeResponse(200, {"meetings": self.upcoming})
        if method == "POST":
            if self.fail_create:
                return FakeResponse(400, {"message": "bad request"})
            return FakeResponse(201, {"id": 123 + len(self.calls), "join_url": "https://zoom.us/j/123"})
        return FakeResponse(204)


@pytest.fixture()
def booking_env(clients, monkeypatch):  # noqa: F811
    fake = FakeZoom()
    monkeypatch.setenv("BOOKING_HOST_USERNAME", HOST)
    monkeypatch.setenv("BOOKING_TIMEZONE", "UTC")
    monkeypatch.setenv("BOOKING_HOURS", "09:00-11:00")
    monkeypatch.setenv("BOOKING_DAYS", "mon,tue,wed,thu,fri,sat,sun")
    monkeypatch.setenv("BOOKING_MIN_NOTICE_HOURS", "0")
    monkeypatch.setattr(zoom_meetings, "configured", lambda: True)
    monkeypatch.setattr(zoom_meetings, "_api", fake)
    zoom_meetings.connections.update_one({"username": HOST}, {"$set": {"username": HOST}}, upsert=True)
    meeting_booking.ensure_indexes()
    meeting_booking.bookings.delete_many({})
    yield fake
    meeting_booking.bookings.delete_many({})
    zoom_meetings.connections.delete_many({"username": HOST})


def first_slot(client):
    dates = client.get("/api/bookings/availability?tz=UTC").json()["dates"]
    slots = client.get(f"/api/bookings/availability?tz=UTC&day={dates[0]}").json()["slots"]
    return slots


@pytest.mark.parametrize("text,expected", [
    ("Can I book a meeting with your team?", True),
    ("I'd like a demo", True),
    ("I want to speak with the team about these findings", True),
    ("Schedule a call for next week", True),
    ("Which HR software has the most companies?", False),
    ("How many meetings are in the dataset?", False),
    ("Show companies by country", False),
])
def test_only_explicit_requests_open_booking(text, expected):
    assert meeting_booking.is_meeting_request(text) is expected


def test_slots_come_from_working_hours_minus_busy_time(monkeypatch):
    monkeypatch.setenv("BOOKING_TIMEZONE", "UTC")
    monkeypatch.setenv("BOOKING_HOURS", "09:00-11:00")
    monkeypatch.setenv("BOOKING_DAYS", "mon,tue,wed,thu,fri")
    monkeypatch.setenv("BOOKING_MIN_NOTICE_HOURS", "0")
    monday = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)  # a Monday
    busy = (datetime(2026, 12, 21, 9, 30, tzinfo=timezone.utc), datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc))
    slots = meeting_booking.free_slots(monday, monday + timedelta(days=1), now=monday,
                                       busy_sources=[lambda a, b: [busy]])
    assert [s.strftime("%H:%M") for s in slots] == ["09:00", "10:00", "10:30"]
    saturday = datetime(2026, 12, 26, tzinfo=timezone.utc)
    assert meeting_booking.free_slots(saturday, saturday + timedelta(days=1), now=saturday, busy_sources=[]) == []


def test_not_configured_shows_no_slots(clients, monkeypatch):  # noqa: F811
    monkeypatch.delenv("BOOKING_HOST_USERNAME", raising=False)
    body = clients["owner"].get("/api/bookings/availability?tz=UTC").json()
    assert body["configured"] is False and body["slots"] == [] and body["dates"] == []
    response = clients["owner"].post("/api/bookings", json={"start": "2030-01-01T09:00:00Z", "name": "A",
                                                            "email": "a@acme.example"})
    assert response.status_code == 503


def test_book_confirm_double_booking_cancel_and_reschedule(clients, booking_env):  # noqa: F811
    slots = first_slot(clients["owner"])
    assert slots
    payload = {"start": slots[0]["start"], "name": "Dana", "email": "dana@acme.example", "topic": "HR adoption",
               "timezone": "UTC"}
    assert clients["owner"].post("/api/bookings", json={**payload, "email": "dana@gmail.com"}).status_code == 400

    booked = clients["owner"].post("/api/bookings", json=payload)
    assert booked.status_code == 201, booked.text
    booking = booked.json()["booking"]
    assert booking["status"] == "confirmed" and booking["join_url"] == "https://zoom.us/j/123"
    create = [c for c in booking_env.calls if c[1] == "POST"][0]
    assert create[0] == HOST and create[3]["settings"]["meeting_invitees"] == [{"email": "dana@acme.example"}]

    # The same slot cannot be booked twice, by anyone.
    again = clients["other"].post("/api/bookings", json={**payload, "email": "lee@beta.example"})
    assert again.status_code == 409
    remaining = first_slot(clients["owner"])
    assert slots[0]["start"] not in [s["start"] for s in remaining]

    # Someone else cannot cancel it; the owner can, and the slot is free again.
    assert clients["other"].delete(f"/api/bookings/{booking['id']}").status_code == 404
    ics = clients["owner"].get(f"/api/bookings/{booking['id']}/ics")
    assert ics.status_code == 200 and "BEGIN:VEVENT" in ics.text and "zoom.us/j/123" in ics.text

    moved = clients["owner"].post(f"/api/bookings/{booking['id']}/reschedule", json={"start": slots[1]["start"]})
    assert moved.status_code == 200, moved.text
    assert moved.json()["booking"]["start"] == slots[1]["start"]
    assert any(c[1] == "PATCH" for c in booking_env.calls)

    cancelled = clients["owner"].delete(f"/api/bookings/{booking['id']}")
    assert cancelled.status_code == 200 and cancelled.json()["booking"]["status"] == "cancelled"
    assert any(c[1] == "DELETE" for c in booking_env.calls)
    assert slots[1]["start"] in [s["start"] for s in first_slot(clients["owner"])]


def test_zoom_failure_books_nothing_and_frees_the_slot(clients, booking_env):  # noqa: F811
    booking_env.fail_create = True
    slot = first_slot(clients["owner"])[0]["start"]
    response = clients["owner"].post("/api/bookings", json={"start": slot, "name": "Dana",
                                                            "email": "dana@acme.example"})
    assert response.status_code == 502
    assert meeting_booking.bookings.count_documents({}) == 0
    assert slot in [s["start"] for s in first_slot(clients["owner"])]


def test_existing_zoom_meetings_block_slots(clients, booking_env):  # noqa: F811
    slot = first_slot(clients["owner"])[0]["start"]
    booking_env.upcoming = [{"start_time": slot, "duration": 30}]
    assert slot not in [s["start"] for s in first_slot(clients["owner"])]


def test_host_defaults_to_the_zoom_account_a_manager_connected(mongo, monkeypatch):
    monkeypatch.delenv("BOOKING_HOST_USERNAME", raising=False)
    zoom_meetings.connections.delete_many({"username": {"$in": ["plainuser", "teammanager"]}})
    assert meeting_booking.host_username() == ""
    now = datetime.now(timezone.utc)
    zoom_meetings.connections.insert_many([
        {"username": "plainuser", "role": "user", "connected_at": now - timedelta(days=2)},
        {"username": "teammanager", "role": "manager", "connected_at": now - timedelta(days=1)}])
    try:
        assert meeting_booking.host_username() == "teammanager"
        monkeypatch.setenv("BOOKING_HOST_USERNAME", "someoneelse")
        assert meeting_booking.host_username() == "someoneelse"
    finally:
        zoom_meetings.connections.delete_many({"username": {"$in": ["plainuser", "teammanager"]}})
