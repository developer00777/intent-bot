"""Server-side product events (PostHog), for work the browser cannot see.

Only file processing is tracked here: ``file_processing_started``,
``file_processing_completed`` and ``file_processing_failed``, one per import
job. Everything else is tracked in the browser (openui_test/src/lib/analytics.ts).

Off unless ``POSTHOG_PROJECT_KEY`` is set. Sending never blocks or breaks a
request: events go out on a background thread with a short timeout and a
failure is only logged.

Privacy: the person is the same one-way hash the browser uses (never the
email), and only counts, formats, stage names and error codes are sent; no
file names, dataset names, cell values or messages.
"""

import hashlib
import logging
import os
import queue
import threading
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)

KEY = os.getenv("POSTHOG_PROJECT_KEY", "").strip()
HOST = (os.getenv("POSTHOG_HOST", "").strip() or "https://us.i.posthog.com").rstrip("/")
ENVIRONMENT = os.getenv("POSTHOG_ENV", "").strip() or "test"
EVENTS = {"file_processing_started", "file_processing_completed", "file_processing_failed"}
ALLOWED_PROPERTIES = {"format", "stage", "error_code", "http_status", "rows", "columns", "sheets", "size_kb",
                      "duration_ms", "mode", "temporary", "attempt", "missing_values", "duplicate_rows"}

_queue: "queue.Queue[dict]" = queue.Queue(maxsize=1000)
_worker = None
_lock = threading.Lock()


def enabled():
    return bool(KEY)


def person_id(account_id):
    """Same hash as the browser (lib/analytics.ts), so both sides name the same person."""

    text = f"queryable-chatbot:{str(account_id or '').strip().lower()}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def clean(properties):
    out = {}
    for name, value in (properties or {}).items():
        if name in ALLOWED_PROPERTIES and (value is None or isinstance(value, (str, int, float, bool))):
            out[name] = value[:60] if isinstance(value, str) else value
    return out


def _send_forever():
    with httpx.Client(timeout=5.0) as client:
        while True:
            event = _queue.get()
            try:
                client.post(f"{HOST}/i/v0/e/", json=event)
            except Exception as error:  # noqa: BLE001 - analytics must never break the app
                log.info("product analytics: event not sent (%s)", type(error).__name__)
            finally:
                _queue.task_done()


def capture(event, account_id, properties=None):
    """Queue one event. Returns the payload (for tests) or None when off or not allowed."""

    global _worker
    if not enabled() or event not in EVENTS or not account_id:
        return None
    payload = {
        "api_key": KEY,
        "event": event,
        "distinct_id": person_id(account_id),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "properties": {**clean(properties), "environment": ENVIRONMENT, "app": "queryable-chatbot",
                       "source": "backend", "$process_person_profile": False},
    }
    with _lock:
        if _worker is None:
            _worker = threading.Thread(target=_send_forever, name="product-analytics", daemon=True)
            _worker.start()
    try:
        _queue.put_nowait(payload)
    except queue.Full:
        return None
    return payload
