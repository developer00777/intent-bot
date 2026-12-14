/**
 * Zoom Scheduler booking page, shown as "Book a meeting" in the sidebar.
 *
 * Set NEXT_PUBLIC_ZOOM_SCHEDULER_URL at build time (for example
 * https://scheduler.zoom.us/your-name). Without it, or with anything that is
 * not an https zoom.us address, the button is hidden. The page opens in a new
 * tab, so the site's Content-Security-Policy needs no change.
 */
export function zoomSchedulerUrl(raw = process.env.NEXT_PUBLIC_ZOOM_SCHEDULER_URL ?? ""): string | null {
  const value = raw.trim();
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
