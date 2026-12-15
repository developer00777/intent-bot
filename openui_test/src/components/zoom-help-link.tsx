"use client";

import { CalendarClock } from "lucide-react";

import { zoomSchedulerUrl } from "@/lib/scheduler";

/**
 * "Need help? Book a Zoom call": the Zoom Scheduler booking page, shown in the
 * chat (start page and next to the composer) so anyone with a question about
 * their data can reach the team. Opens in a new tab; hidden when no booking
 * page is configured.
 */
export function ZoomHelpLink({ variant = "inline" }: { variant?: "inline" | "fab" }) {
  const url = zoomSchedulerUrl();
  if (!url) return null;
  if (variant === "fab") {
    return (
      <a className="voice-fab zoom-help-fab" href={url} target="_blank" rel="noopener noreferrer"
         aria-label="Need help? Book a Zoom call with us" title="Need help? Book a Zoom call with us">
        <CalendarClock size={17} aria-hidden="true" />
        <span>Book a call</span>
      </a>
    );
  }
  return (
    <a className="zoom-help-link" href={url} target="_blank" rel="noopener noreferrer">
      <CalendarClock size={14} aria-hidden="true" />
      Have an issue or question? <strong>Book a Zoom call with us</strong>
    </a>
  );
}
