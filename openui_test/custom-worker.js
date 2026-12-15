// Cloudflare Worker entry: the OpenNext site, plus pre-built pages served
// straight from static assets, the treg people sample (people-sample.mjs),
// plus a cron job that keeps the Render services
// awake. Render's free plan sleeps after ~15 minutes
// without traffic and then takes 30-60 s to start, which shows as
// "Waking up the server..." in the UI. The cron in wrangler.jsonc calls this
// every 10 minutes so the first visitor never waits.
import handler from "./.open-next/worker.js";
import { analyticsProxy } from "./analytics-proxy.mjs";
import { peopleSample } from "./people-sample.mjs";
import { securityHeaders } from "./security-headers.mjs";

export { DOQueueHandler, DOShardedTagCache, BucketCachePurge } from "./.open-next/worker.js";

const DEFAULT_BACKEND_URL = "https://intentbot-api.onrender.com";
const DEFAULT_AUTH_URL = "https://intentbot-auth.onrender.com";
// The address the sign-in service trusts (its FRONTEND_URL). The sign-in
// service is shared with that site, so this Worker's own sign-in requests are
// sent with that Origin; set AUTH_TRUSTED_ORIGIN when it changes.
const DEFAULT_AUTH_TRUSTED_ORIGIN = "https://data-intent-bot.veeresh-s.workers.dev";

// The backend blocks browser writes whose Origin is not its FRONTEND_URL
// (CSRF protection). This site can be reached on more than one address
// (workers.dev names, custom domains), so a same-origin request from this
// Worker's own pages has its Origin removed before it is proxied: the backend
// lets requests without an Origin through. A request from any other site keeps
// its foreign Origin and is still refused by the backend.
// Sign-in requests (/api/auth/*) keep their Origin: Better Auth checks it
// against FRONTEND_URL itself.
const PROXIED = /^\/(api\/(?!auth\/)|a2a$|ask(\/|$))/;

function dropOwnOrigin(request) {
  const origin = request.headers.get("origin");
  if (!origin) return request;
  const url = new URL(request.url);
  if (origin !== url.origin || !PROXIED.test(url.pathname)) return request;
  const headers = new Headers(request.headers);
  headers.delete("origin");
  return new Request(request, { headers });
}

// Every page of the app is prerendered by `next build`, and
// scripts/copy-prebuilt-pages.mjs copies that HTML to assets/__pages/. Opening a
// page returns it from there without starting the Next.js server, whose
// rendering exceeded the Workers free plan's 10 ms CPU limit ("Worker exceeded
// CPU time limit", 503). Keep in sync with PAGES in that script.
const PAGES = new Map([
  ["/", "home"],
  ["/login", "login"],
  ["/signup", "signup"],
  ["/invite", "invite"],
  ["/reset-password", "reset-password"],
  ["/forgot-password", "forgot-password"],
  ["/verify-email", "verify-email"],
  ["/auth-error", "auth-error"],
]);
// Same rule as src/proxy.ts: only the app itself needs a session cookie.
const SESSION_COOKIES = ["intentbot.session_token", "__Secure-intentbot.session_token"];
const PAGE_HEADERS = securityHeaders(false);

function hasSession(request) {
  const cookie = request.headers.get("cookie") ?? "";
  return cookie.split(";").some((part) => {
    const [name, ...value] = part.trim().split("=");
    return SESSION_COOKIES.includes(name) && value.join("=").length > 0;
  });
}

async function prebuiltPage(request, env) {
  if (request.method !== "GET" || !env.ASSETS) return null;
  const url = new URL(request.url);
  const name = PAGES.get(url.pathname);
  // React Server Component requests (client-side navigation) go to Next.js.
  if (!name || request.headers.has("rsc") || url.searchParams.has("_rsc")) return null;
  if (name === "home" && !hasSession(request)) {
    return Response.redirect(new URL("/login", url), 307);
  }
  const asset = await env.ASSETS.fetch(new URL(`/__pages/${name}`, url));
  if (asset.status !== 200) return null; // not in this build: let Next.js render it
  const headers = new Headers({
    "content-type": "text/html; charset=utf-8",
    // The HTML names this deployment's script files; always check for a newer one.
    "cache-control": "no-cache",
  });
  for (const { key, value } of PAGE_HEADERS) headers.set(key, value);
  return new Response(asset.body, { status: 200, headers });
}

// Sign-in requests (/api/auth/*) go straight to the Better Auth service. Its
// redirects (email confirmation, password reset link, return from Google) must
// reach the browser as they are, with their cookies: the Next.js rewrite
// followed them on the server instead, which showed "Not found." and lost
// the session cookie.
async function authProxy(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/auth/")) return null;
  const base = (String(env.AUTH_URL ?? "").trim() || DEFAULT_AUTH_URL).replace(/\/+$/, "");
  const headers = new Headers(request.headers);
  headers.delete("host");
  // Better Auth refuses an Origin other than its FRONTEND_URL ("Invalid origin").
  // A request from this Worker's own pages is first-party: present it with the
  // trusted address. Requests from any other site keep their Origin and are
  // still refused.
  const trusted = (String(env.AUTH_TRUSTED_ORIGIN ?? "").trim() || DEFAULT_AUTH_TRUSTED_ORIGIN).replace(/\/+$/, "");
  if (headers.get("origin") === url.origin && trusted !== url.origin) {
    headers.set("origin", trusted);
    const referer = headers.get("referer");
    if (referer && referer.startsWith(`${url.origin}/`)) headers.set("referer", trusted + referer.slice(url.origin.length));
  }
  const ip = request.headers.get("cf-connecting-ip");
  if (ip) headers.set("x-forwarded-for", ip);
  const hasBody = !["GET", "HEAD"].includes(request.method);
  return fetch(`${base}${url.pathname}${url.search}`, {
    method: request.method,
    headers,
    body: hasBody ? request.body : undefined,
    redirect: "manual",
  });
}

// Every other /api/* call goes straight to the FastAPI backend. It used to
// pass through the Next.js server inside this Worker first (its /api rewrite),
// which added about a second to every request and spent the free plan's CPU
// allowance. The body is streamed both ways, so chat answers (SSE) and file
// uploads work unchanged. The same-origin Origin rule above still applies.
async function apiProxy(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/")) return null;
  const base = (String(env.BACKEND_URL ?? "").trim() || DEFAULT_BACKEND_URL).replace(/\/+$/, "");
  // Decide on the Origin without copying the request: a copy takes over the
  // body stream, and the original could then no longer be sent (502 on writes).
  const headers = new Headers(request.headers);
  if (headers.get("origin") === url.origin) headers.delete("origin");
  headers.delete("host");
  headers.set("x-forwarded-host", url.host);
  headers.set("x-forwarded-proto", url.protocol.replace(":", ""));
  const ip = request.headers.get("cf-connecting-ip");
  if (ip) headers.set("x-forwarded-for", ip);
  const hasBody = !["GET", "HEAD"].includes(request.method);
  try {
    return await fetch(`${base}${url.pathname}${url.search}`, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      redirect: "manual",
    });
  } catch (error) {
    console.log(`api proxy failed for ${url.pathname}: ${error}`);
    return Response.json(
      { detail: { code: "backend_unreachable", message: "The server is not reachable right now. Try again in a moment." } },
      { status: 502 },
    );
  }
}

const worker = {
  async fetch(request, env, ctx) {
    const auth = await authProxy(request, env);
    if (auth) return auth;
    // Product analytics relay (/ingest/*): see analytics-proxy.mjs.
    const analytics = await analyticsProxy(request, {
      host: env.POSTHOG_HOST,
      clientIp: request.headers.get("cf-connecting-ip"),
    });
    if (analytics) return analytics;
    // Five-person people sample through treg (people-sample.mjs). Handled here,
    // in the Worker, so the treg token never leaves Cloudflare.
    try {
      const sample = await peopleSample(request, env);
      if (sample) return sample;
    } catch (error) {
      console.log(`people sample failed: ${error?.name ?? "error"}`);
      return Response.json(
        { ok: false, error: { code: "unavailable", message: "People samples are unavailable right now." } },
        { status: 500 },
      );
    }
    const api = await apiProxy(request, env);
    if (api) return api;
    const page = await prebuiltPage(request, env);
    if (page) return page;
    return handler.fetch(dropOwnOrigin(request), env, ctx);
  },

  async scheduled(_controller, env, ctx) {
    const clean = (value, fallback) => (String(value ?? "").trim() || fallback).replace(/\/+$/, "");
    const targets = [
      `${clean(env.BACKEND_URL, DEFAULT_BACKEND_URL)}/api/livez`,
      `${clean(env.AUTH_URL, DEFAULT_AUTH_URL)}/healthz`,
    ];
    for (const target of targets) {
      ctx.waitUntil(
        fetch(target, {
          headers: { "user-agent": "queryable-chatbot-keep-warm" },
          signal: AbortSignal.timeout(90_000),
        })
          .then((res) => console.log(`keep-warm ${target} ${res.status}`))
          .catch((err) => console.log(`keep-warm ${target} failed: ${err}`)),
      );
    }
  },
};

export default worker;
