// Same-origin relay for product analytics: the browser posts events to
// /ingest/* on this site and they are forwarded to PostHog. Used by
// custom-worker.js (Cloudflare) and src/app/ingest/[...path]/route.ts (Node),
// so both send exactly the same request.
//
// Why a relay: the Content-Security-Policy only allows requests to this
// origin, and it stays that way; and the session cookie, which the browser
// attaches to every same-origin request, is removed here so it never reaches
// PostHog. Nothing is sent unless the site was built with NEXT_PUBLIC_POSTHOG_KEY.

export const ANALYTICS_PREFIX = "/ingest";
const DEFAULT_HOST = "https://us.i.posthog.com";
const MAX_BODY_BYTES = 1024 * 1024;
// Only what the PostHog SDK needs to see; cookies and authorization never pass.
const FORWARDED = ["content-type", "content-encoding", "accept", "accept-encoding", "accept-language", "user-agent"];

/** https://us.i.posthog.com -> https://us-assets.i.posthog.com (scripts the SDK loads on demand). */
export function assetsHost(host) {
  return host.replace(/^(https:\/\/)([a-z]+)(\.i\.posthog\.com)$/, "$1$2-assets$3");
}

export function analyticsHost(value) {
  const host = String(value ?? "").trim().replace(/^["']|["']$/g, "").replace(/\/+$/, "") || DEFAULT_HOST;
  return /^https:\/\/[a-z0-9.-]+$/i.test(host) ? host : DEFAULT_HOST;
}

/**
 * Forward one /ingest/* request. Returns null for any other path.
 * @param {Request} request
 * @param {{ host?: string, clientIp?: string | null }} options
 */
export async function analyticsProxy(request, { host, clientIp } = {}) {
  const url = new URL(request.url);
  if (url.pathname !== ANALYTICS_PREFIX && !url.pathname.startsWith(`${ANALYTICS_PREFIX}/`)) return null;
  if (!["GET", "POST", "OPTIONS"].includes(request.method)) return new Response(null, { status: 405 });
  const length = Number(request.headers.get("content-length") ?? 0);
  if (length > MAX_BODY_BYTES) return new Response(null, { status: 413 });

  const base = analyticsHost(host);
  const path = url.pathname.slice(ANALYTICS_PREFIX.length) || "/";
  const target = /^\/(static|array)\//.test(path) ? assetsHost(base) : base;
  const headers = new Headers();
  for (const name of FORWARDED) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  if (clientIp) headers.set("x-forwarded-for", clientIp);
  const hasBody = request.method === "POST";
  try {
    const upstream = await fetch(`${target}${path}${url.search}`, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      signal: AbortSignal.timeout(15_000),
    });
    const out = new Headers();
    for (const name of ["content-type", "cache-control", "etag", "last-modified"]) {
      const value = upstream.headers.get(name);
      if (value) out.set(name, value);
    }
    out.set("x-content-type-options", "nosniff");
    return new Response(upstream.body, { status: upstream.status, headers: out });
  } catch {
    // Analytics must never break the app: report "accepted, nothing to say".
    return new Response(null, { status: 204 });
  }
}
