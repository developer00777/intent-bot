"use client";

/**
 * Product analytics (PostHog). See docs/ANALYTICS.md for every event and property.
 *
 * Off unless NEXT_PUBLIC_POSTHOG_KEY is set at build time, so local builds and
 * tests send nothing. The key is a PostHog *project* token: it is meant to be
 * public (it can only send events). Never put a personal API key here.
 *
 * Privacy, enforced in this file rather than left to each call site:
 *  - Only event names listed in EVENTS are sent, and only flat values whose
 *    property names are not on the deny list (no question text, answers, file
 *    contents, file names, emails, passwords, codes, tokens or keys).
 *  - People are identified by a one-way hash of their account id plus their
 *    role; no name or email is sent. Person profiles are only created for
 *    signed-in people.
 *  - Query strings and #fragments are removed from every URL (reset and
 *    invite links carry one-time tokens there).
 *  - No autocapture of clicks or inputs. Session replay is off unless
 *    NEXT_PUBLIC_POSTHOG_REPLAY=true, and then masks every input and all text.
 *  - "Do Not Track" is respected, and a person can switch analytics off in
 *    Settings (stored in this browser).
 */

import type { PostHog } from "posthog-js";

export const EVENTS = [
  // Authentication
  "login_page_viewed", "login_success", "login_failed", "logout",
  "signup_success", "password_reset_requested", "password_reset_completed",
  "email_verification_sent", "email_verification_success", "email_verification_failed",
  // Chatbot
  "chatbot_opened", "chatbot_question_sent", "chatbot_response_received", "chatbot_error",
  // Files
  "file_upload_started", "file_upload_success", "file_upload_failed",
  "file_preview_opened", "file_downloaded",
  // Product areas
  "page_opened", "feature_used",
] as const;

export type AnalyticsEvent = (typeof EVENTS)[number];
type Value = string | number | boolean | null;
export type AnalyticsProps = Record<string, Value | undefined>;

const KEY = (process.env.NEXT_PUBLIC_POSTHOG_KEY ?? "").trim();
// Events go to this site's own /ingest relay (analytics-proxy.mjs), which
// forwards them to PostHog without cookies. The region is the relay's
// POSTHOG_HOST; this is only where the PostHog app itself lives (for links).
const API_HOST = "/ingest";
const UI_HOST = (process.env.NEXT_PUBLIC_POSTHOG_UI_HOST ?? "https://us.posthog.com").trim();
const ENVIRONMENT = (process.env.NEXT_PUBLIC_POSTHOG_ENV ?? "test").trim();
const REPLAY = process.env.NEXT_PUBLIC_POSTHOG_REPLAY === "true";
// Not "qc-..." / "queryable-...": those are cleared on sign-out, this choice belongs to the browser.
const OPT_OUT_KEY = "analytics-opt-out";
const LOGIN_KEY = "analytics-login-method";

/** Property names that are never sent, whatever a call site passes. */
const DENIED = /(e-?mail|password|passwd|otp|code|token|secret|key|question|prompt|answer|content|message|text|query|sql|file_?name|filename|name$|phone|address|cookie|session)/i;
const ALLOWED_EVENTS = new Set<string>(EVENTS);

let client: PostHog | null = null;
let loading: Promise<PostHog | null> | null = null;
let queue: [AnalyticsEvent, AnalyticsProps][] = [];

export function analyticsEnabled() {
  return Boolean(KEY) && typeof window !== "undefined";
}

export function analyticsOptedOut() {
  try {
    return window.localStorage.getItem(OPT_OUT_KEY) === "1";
  } catch {
    return false;
  }
}

/** Remove query strings and fragments (one-time tokens live there). */
export function stripUrl(value: unknown): unknown {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value)) return value;
  try {
    const url = new URL(value);
    return `${url.origin}${url.pathname}`;
  } catch {
    return value.split(/[?#]/)[0];
  }
}

/** Keep only flat, allowed values. Exported for tests. */
export function cleanProps(props: AnalyticsProps = {}): Record<string, Value> {
  const out: Record<string, Value> = {};
  for (const [name, value] of Object.entries(props)) {
    if (value === undefined || DENIED.test(name)) continue;
    if (value !== null && !["string", "number", "boolean"].includes(typeof value)) continue;
    out[name] = typeof value === "string" ? value.slice(0, 120) : value;
  }
  return out;
}

const URL_PROPERTIES = ["$current_url", "$referrer", "$initial_referrer", "$initial_current_url", "$pathname"];

async function load(): Promise<PostHog | null> {
  if (!analyticsEnabled() || analyticsOptedOut()) return null;
  if (client) return client;
  if (!loading) {
    loading = import("posthog-js").then(({ default: posthog }) => {
      posthog.init(KEY, {
        api_host: API_HOST,
        ui_host: UI_HOST,
        defaults: "2026-08-30",
        person_profiles: "identified_only",
        autocapture: false,
        capture_pageview: false,
        capture_pageleave: false,
        capture_exceptions: false,
        disable_surveys: true,
        respect_dnt: true,
        save_referrer: false,
        mask_personal_data_properties: true,
        disable_session_recording: !REPLAY,
        session_recording: { maskAllInputs: true, maskTextSelector: "*" },
        before_send: (event) => {
          if (!event) return null;
          for (const name of URL_PROPERTIES) {
            if (event.properties?.[name] !== undefined) event.properties[name] = stripUrl(event.properties[name]);
          }
          const set = event.$set as Record<string, unknown> | undefined;
          for (const name of URL_PROPERTIES) {
            if (set?.[name] !== undefined) set[name] = stripUrl(set[name]);
          }
          return event;
        },
      });
      posthog.register({ environment: ENVIRONMENT, app: "queryable-chatbot" });
      client = posthog;
      const waiting = queue;
      queue = [];
      for (const [event, props] of waiting) posthog.capture(event, cleanProps(props));
      return posthog;
    }).catch(() => null);
  }
  return loading;
}

/** Send one product event (no-op when analytics is off). */
export function track(event: AnalyticsEvent, props: AnalyticsProps = {}) {
  if (!analyticsEnabled() || analyticsOptedOut() || !ALLOWED_EVENTS.has(event)) return;
  if (client) {
    client.capture(event, cleanProps(props));
    return;
  }
  if (queue.length < 50) queue.push([event, props]);
  void load();
}

async function hashed(value: string) {
  const bytes = new TextEncoder().encode(`queryable-chatbot:${value.trim().toLowerCase()}`);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest).slice(0, 16), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Link events to the signed-in person by a hash of their account id; role only, no name or email. */
export async function identify(accountId: string, role: string) {
  const posthog = await load();
  if (!posthog || !accountId) return;
  posthog.identify(await hashed(accountId), { role });
  const method = consumeLogin();
  if (method) track("login_success", { method });
}

/**
 * A sign-in ends with a full page load (or a trip to Google), so the success
 * is noted here and reported by the app once the person is identified.
 */
export function markLogin(method: "password" | "sso" | "passkey" | "signup" | "invite" | "email_link") {
  try {
    window.sessionStorage.setItem(LOGIN_KEY, method);
  } catch {
    // storage blocked
  }
}

export function clearLoginMark() {
  try {
    window.sessionStorage.removeItem(LOGIN_KEY);
  } catch {
    // storage blocked
  }
}

function consumeLogin(): string | null {
  try {
    const method = window.sessionStorage.getItem(LOGIN_KEY);
    if (method) window.sessionStorage.removeItem(LOGIN_KEY);
    return method;
  } catch {
    return null;
  }
}

/** On sign-out: forget the person in this browser. */
export function resetAnalytics() {
  client?.reset();
}

/** The Settings switch. Turning analytics off stops sending at once. */
export function setAnalyticsOptOut(off: boolean) {
  try {
    if (off) window.localStorage.setItem(OPT_OUT_KEY, "1");
    else window.localStorage.removeItem(OPT_OUT_KEY);
  } catch {
    // storage blocked: nothing to remember
  }
  if (off) client?.opt_out_capturing();
  else if (client) client.opt_in_capturing();
  else void load();
}

const PAGE_NAMES: Record<string, string> = {
  search: "search_chats", explorer: "data_explorer", lab: "analytics_lab", insights: "insights",
  catalog: "data_catalog", admin: "admin_console",
  connections: "agent_connections", agents: "agent_map", integrations: "integrations", settings: "settings",
};

/** One event per page change in the app (pages are not in the URL, so this replaces $pageview). */
export function trackPage(route: string | undefined, tab?: string) {
  const key = (route ?? "").replace(/^\/+/, "").split("/")[0];
  if (!key) {
    track("chatbot_opened");
    return;
  }
  track("page_opened", { page: PAGE_NAMES[key] ?? "other", tab: tab ?? null });
}
