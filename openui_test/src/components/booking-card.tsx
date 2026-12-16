"use client";

import { useEffect, useMemo, useState } from "react";
import { defineArtifactRenderer } from "@openuidev/react-ui";
import { CalendarCheck, CalendarDays, Clock, Loader2, TriangleAlert, Video } from "lucide-react";

import { authFetch, errorMessage } from "@/lib/api";

/**
 * In-chat meeting booking (backend/meeting_booking.py). Shown only when the
 * person asked for a meeting, a demo or to talk to the team. Dates and times
 * come from GET /api/bookings/availability (working hours minus real busy
 * time); nothing is shown as booked until the server confirms the Zoom
 * meeting. Steps: date -> time -> details -> review -> confirmation.
 */

type BookingTool = { configured?: boolean; message?: string | null; team_timezone?: string; thread_id?: string | null };
type Availability = { configured: boolean; message?: string; dates: string[]; slots: { start: string; label: string }[]; timezone: string; team_timezone: string; slot_minutes?: number };
type Booking = { id: string; status: string; start: string; end: string; join_url: string | null; topic: string; name: string; email: string };

const viewerZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

function dayLabel(iso: string) {
  return new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

function when(iso: string, zone: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "full", timeStyle: "short", timeZone: zone });
}

function BookingCard({ tool }: { tool: BookingTool }) {
  const zone = useMemo(() => viewerZone(), []);
  const [dates, setDates] = useState<string[] | null>(null);
  const [day, setDay] = useState("");
  const [slots, setSlots] = useState<Availability["slots"] | null>(null);
  const [slot, setSlot] = useState<{ start: string; label: string } | null>(null);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [topic, setTopic] = useState("");
  const [reviewing, setReviewing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [booking, setBooking] = useState<Booking | null>(null);
  const [message, setMessage] = useState(tool.configured ? "" : tool.message ?? "Meeting booking is not available.");

  useEffect(() => {
    if (!tool.configured) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await authFetch(`/api/bookings/availability?tz=${encodeURIComponent(zone)}`);
        if (!response.ok) throw new Error(await errorMessage(response, "Availability could not be loaded."));
        const body = (await response.json()) as Availability;
        if (cancelled) return;
        if (!body.configured) setMessage(body.message ?? "Meeting booking is not available.");
        setDates(body.dates);
      } catch (failure) {
        if (!cancelled) setError(failure instanceof Error ? failure.message : "Availability could not be loaded.");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [tool.configured, zone]);

  const pickDay = async (next: string) => {
    setDay(next);
    setSlot(null);
    setSlots(null);
    setError("");
    try {
      const response = await authFetch(`/api/bookings/availability?tz=${encodeURIComponent(zone)}&day=${next}`);
      if (!response.ok) throw new Error(await errorMessage(response, "Times could not be loaded."));
      setSlots(((await response.json()) as Availability).slots);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Times could not be loaded.");
    }
  };

  const confirm = async () => {
    if (!slot) return;
    setBusy(true);
    setError("");
    try {
      const response = await authFetch("/api/bookings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start: slot.start, name, email, topic, timezone: zone, thread_id: tool.thread_id ?? null }),
      });
      if (!response.ok) {
        const text = await errorMessage(response, "The meeting could not be booked.");
        if (response.status === 409) {
          setReviewing(false);
          void pickDay(day); // the slot was taken meanwhile: show the current free times
        }
        throw new Error(text);
      }
      setBooking(((await response.json()) as { booking: Booking }).booking);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The meeting could not be booked.");
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    if (!booking) return;
    setBusy(true);
    setError("");
    try {
      const response = await authFetch(`/api/bookings/${booking.id}`, { method: "DELETE" });
      if (!response.ok) throw new Error(await errorMessage(response, "The meeting could not be cancelled."));
      setBooking(((await response.json()) as { booking: Booking }).booking);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The meeting could not be cancelled.");
    } finally {
      setBusy(false);
    }
  };

  const downloadIcs = async () => {
    if (!booking) return;
    const response = await authFetch(`/api/bookings/${booking.id}/ics`);
    if (!response.ok) {
      setError(await errorMessage(response, "The calendar file could not be created."));
      return;
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `meeting-${booking.id.slice(0, 8)}.ics`;
    link.click();
    URL.revokeObjectURL(url);
  };

  if (message) {
    return <div className="bk-card" role="status"><TriangleAlert size={15} aria-hidden="true" /> {message}</div>;
  }

  if (booking) {
    return (
      <div className="bk-card" role="status">
        {booking.status === "confirmed" ? (
          <>
            <h4><CalendarCheck size={16} aria-hidden="true" /> Meeting booked</h4>
            <p>{when(booking.start, zone)} ({zone})</p>
            {booking.join_url && (
              <p>
                <a className="bk-join" href={booking.join_url} target="_blank" rel="noopener noreferrer">
                  <Video size={14} aria-hidden="true" /> Join Zoom meeting
                </a>
              </p>
            )}
            <div className="bk-row">
              <button type="button" className="qr-action" onClick={() => void downloadIcs()}>Add to calendar (.ics)</button>
              <button type="button" className="qr-action" disabled={busy} onClick={() => void cancel()}>Cancel meeting</button>
            </div>
          </>
        ) : (
          <p>The meeting on {when(booking.start, zone)} was cancelled.</p>
        )}
        {error && <p className="bk-error" role="alert">{error}</p>}
      </div>
    );
  }

  const emailOk = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(email.trim());
  return (
    <div className="bk-card">
      <h4><CalendarDays size={16} aria-hidden="true" /> Book a meeting with the team</h4>
      <p className="bk-muted">Times are shown in your time zone ({zone}). Team time zone: {tool.team_timezone ?? "UTC"}.</p>
      {dates === null && !error && <p className="bk-muted"><Loader2 size={14} className="bk-spin" aria-hidden="true" /> Checking availability…</p>}
      {dates && dates.length === 0 && <p>No free times in the coming days. Please try again later.</p>}
      {dates && dates.length > 0 && !reviewing && (
        <>
          <div className="bk-row" role="group" aria-label="Dates">
            {dates.map((d) => (
              <button key={d} type="button" className="bk-chip" aria-pressed={d === day} onClick={() => void pickDay(d)}>{dayLabel(d)}</button>
            ))}
          </div>
          {day && slots === null && <p className="bk-muted">Loading times…</p>}
          {slots && slots.length === 0 && <p>No free times left on this day.</p>}
          {slots && slots.length > 0 && (
            <div className="bk-row" role="group" aria-label="Times">
              {slots.map((s) => (
                <button key={s.start} type="button" className="bk-chip" aria-pressed={slot?.start === s.start} onClick={() => setSlot(s)}>
                  <Clock size={12} aria-hidden="true" /> {s.label}
                </button>
              ))}
            </div>
          )}
          {slot && (
            <div className="bk-form">
              <label>Name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} autoComplete="name" /></label>
              <label>Work e-mail<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={254} autoComplete="email" /></label>
              <label className="bk-wide">Topic <span className="bk-muted">(optional)</span>
                <input value={topic} onChange={(e) => setTopic(e.target.value)} maxLength={300} placeholder="What would you like to discuss?" />
              </label>
              <button type="button" className="qc-primary-button" disabled={!name.trim() || !emailOk} onClick={() => setReviewing(true)}>Review booking</button>
            </div>
          )}
        </>
      )}
      {reviewing && slot && (
        <div className="bk-review">
          <p><strong>{when(slot.start, zone)}</strong> ({zone})</p>
          <p>{name} · {email}{topic ? ` · ${topic}` : ""}</p>
          <div className="bk-row">
            <button type="button" className="qr-action" disabled={busy} onClick={() => setReviewing(false)}>Change</button>
            <button type="button" className="qc-primary-button" disabled={busy} onClick={() => void confirm()}>
              {busy ? "Booking…" : "Confirm booking"}
            </button>
          </div>
        </div>
      )}
      {error && <p className="bk-error" role="alert">{error}</p>}
    </div>
  );
}

function parse(text: unknown): BookingTool | null {
  if (typeof text !== "string") return (text as BookingTool) ?? null;
  try {
    return JSON.parse(text) as BookingTool;
  } catch {
    return null;
  }
}

export const bookingRenderer = defineArtifactRenderer<{ tool: BookingTool | null }>({
  type: "qc_booking",
  toolName: "book_meeting",
  parser: ({ response }) => ({ props: { tool: parse(response) }, meta: null }),
  preview: ({ tool }) => (tool ? <BookingCard tool={tool} /> : <div className="bk-card bk-muted">Preparing the booking…</div>),
  actual: ({ tool }) => (tool ? <BookingCard tool={tool} /> : null),
  label: "Book a meeting",
});
