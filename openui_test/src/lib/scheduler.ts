/**
 * Zoom Scheduler booking page, linked from the chat ("Book a Zoom call with us").
 *
 * Shown only when a booking page is configured: NEXT_PUBLIC_ZOOM_SCHEDULER_URL
 * at build time, or ZOOM_SCHEDULER_URL on the API ("off" hides it). Anything that is not an https zoom.us address is ignored. The page
 * opens in a new tab, so the site's Content-Security-Policy needs no change.
 */
export const DEFAULT_ZOOM_SCHEDULER_URL = "https://scheduler.zoom.us/veeresh-shetkar";

export function zoomSchedulerUrl(raw = process.env.NEXT_PUBLIC_ZOOM_SCHEDULER_URL || DEFAULT_ZOOM_SCHEDULER_URL): string | null {
  const value = raw.trim();
  if (value.toLowerCase() === "off") return null;
  if (!value) return null;
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    if (url.protocol !== "https:" || !(host === "zoom.us" || host.endsWith(".zoom.us"))) return null;
    return url.toString();
  } catch {
    return null;
  }
}
