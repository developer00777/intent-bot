// Environment for the auth service. Nothing here is ever sent to a browser.

function required(name) {
  const value = process.env[name];
  if (!value || !value.trim()) {
    throw new Error(`${name} is required (see auth-service/.env.example)`);
  }
  return value.trim();
}

function int(name, fallback) {
  const value = Number.parseInt(process.env[name] ?? "", 10);
  return Number.isFinite(value) ? value : fallback;
}

// Single sign-on (OAuth 2.0 / OpenID Connect). A provider is offered only when
// both its client id and secret are set. Redirect URI to register with the
// provider: <FRONTEND_URL>/api/auth/callback/<google|microsoft>
function socialConfig() {
  const google = process.env.GOOGLE_CLIENT_ID?.trim() && process.env.GOOGLE_CLIENT_SECRET?.trim()
    ? { clientId: process.env.GOOGLE_CLIENT_ID.trim(), clientSecret: process.env.GOOGLE_CLIENT_SECRET.trim() }
    : null;
  const microsoft = process.env.MICROSOFT_CLIENT_ID?.trim() && process.env.MICROSOFT_CLIENT_SECRET?.trim()
    ? {
      clientId: process.env.MICROSOFT_CLIENT_ID.trim(),
      clientSecret: process.env.MICROSOFT_CLIENT_SECRET.trim(),
      // Your company's Entra ID tenant id. "common"/"organizations" let any
      // Microsoft account through the provider (sign-in is still limited to invited people).
      tenantId: process.env.MICROSOFT_TENANT_ID?.trim() || "organizations",
    }
    : null;
  return { google, microsoft };
}

function smtpConfig() {
  const host = process.env.SMTP_HOST?.trim();
  const user = process.env.SMTP_USER?.trim();
  const pass = process.env.SMTP_PASS?.replace(/\s+/g, "");
  if (!host || !user || !pass) return null;
  return {
    host,
    port: Number.parseInt(process.env.SMTP_PORT ?? "587", 10) || 587,
    user,
    pass,
    from: process.env.MAIL_FROM?.trim() || `Queryable Chatbot <${user}>`,
  };
}

// Brevo (https://www.brevo.com): email sent over HTTPS, for hosts that block
// SMTP (Render's free plan does). MAIL_FROM must be a sender verified in Brevo.
function brevoConfig() {
  const apiKey = process.env.BREVO_API_KEY?.trim();
  if (!apiKey) return null;
  const from = parseSender(process.env.MAIL_FROM);
  if (!from) {
    throw new Error("BREVO_API_KEY needs MAIL_FROM, a sender verified in Brevo, e.g. Intent Bot <you@gmail.com>");
  }
  return { apiKey, from };
}

/** "Name <a@b.c>" or "a@b.c" -> { name, email }, or null. */
export function parseSender(value) {
  const text = String(value ?? "").trim();
  const match = text.match(/^(?:"?([^"<]*?)"?\s*)?<([^<>\s]+@[^<>\s]+)>$/) ?? text.match(/^()([^<>\s]+@[^<>\s]+)$/);
  if (!match) return null;
  return { name: match[1]?.trim() || "Intent Bot", email: match[2] };
}

export function loadConfig() {
  const secret = required("BETTER_AUTH_SECRET");
  if (secret.length < 32) {
    throw new Error("BETTER_AUTH_SECRET must be at least 32 characters (use: openssl rand -base64 32)");
  }
  const internalSecret = required("AUTH_INTERNAL_SECRET");
  if (internalSecret.length < 32) {
    throw new Error("AUTH_INTERNAL_SECRET must be at least 32 characters");
  }
  const appDb = process.env.MONGODB_APP_DB?.trim() || "";
  const authDb = required("MONGODB_AUTH_DB");
  if (appDb && appDb === authDb) {
    throw new Error("MONGODB_AUTH_DB must differ from the application database");
  }

  const frontendUrl = required("FRONTEND_URL").replace(/\/+$/, "");
  const config = {
    port: int("PORT", 4000),
    host: process.env.HOST?.trim() || "0.0.0.0",
    secret,
    internalSecret,
    mongodbUri: required("MONGODB_URI"),
    authDb,
    // The backend's database. When set, a password reset here also revokes
    // the person's personal API keys there (app_api_keys).
    appDb,
    // The browser reaches this service through the frontend's /api/auth/* proxy,
    // so the public base URL is the frontend's own origin.
    frontendUrl,
    secureCookies: process.env.COOKIE_SECURE
      ? ["1", "true", "yes", "on"].includes(process.env.COOKIE_SECURE.toLowerCase())
      : frontendUrl.startsWith("https://"),
    sessionHours: int("SESSION_HOURS", 8),
    inviteHours: int("INVITE_HOURS", 72),
    resetLinkHours: int("RESET_LINK_HOURS", 24),
    loginMaxFailures: int("LOGIN_MAX_FAILURES_PER_ACCOUNT", 10),
    loginLockoutMinutes: int("LOGIN_LOCKOUT_MINUTES", 15),
    social: socialConfig(),
    // PASSKEYS=true: "Sign in with a passkey" and Settings -> Passkeys. Off by default.
    passkeys: ["1", "true", "yes", "on"].includes(String(process.env.PASSKEYS ?? "").trim().toLowerCase()),
    smtp: smtpConfig(),
    // Preferred over SMTP when both are set.
    brevo: brevoConfig(),
    // SELF_SIGNUP=true: anyone may create an account (email + password or
    // single sign-on) and starts as a standard user with an empty workspace.
    // false (default): accounts only come from admin invite links.
    selfSignup: ["1", "true", "yes", "on"].includes(String(process.env.SELF_SIGNUP ?? "").trim().toLowerCase()),
    // Minutes an emailed verification or password-reset link stays valid.
    verificationMinutes: int("VERIFICATION_LINK_MINUTES", 60),
    passwordResetMinutes: int("PASSWORD_RESET_MINUTES", 30),
  };
  // Emailed links (verify your address, forgot password, invitations) need a
  // way to send mail. Outside production, without SMTP, they are printed in
  // this service's console so the flows can be tried locally.
  const canSend = Boolean(config.brevo || config.smtp);
  config.emailLinks = canSend || process.env.NODE_ENV !== "production";
  // EMAIL_VERIFICATION=true: a password sign-in is refused until the person has
  // clicked a link sent to their address. Default: off, so signing in is just
  // email + password. Accounts come from invite links an admin hands out, and
  // email is used for "forgot password" (and invitations) only.
  const verification = String(process.env.EMAIL_VERIFICATION ?? "").trim().toLowerCase();
  config.emailVerification = ["1", "true", "yes", "on"].includes(verification);
  // Set by the operator (true) or only implied by SMTP being configured (false).
  config.emailVerificationExplicit = Boolean(verification);
  if (config.emailVerification && !config.emailLinks) {
    throw new Error("EMAIL_VERIFICATION=true needs BREVO_API_KEY + MAIL_FROM, or SMTP_HOST, SMTP_USER and SMTP_PASS, to send the links.");
  }
  return config;
}

// Lowest to highest. What a role may do in the application is decided by the
// backend (backend/permissions.py); this service stores the role and enforces
// who may assign it. Keep the names in step with ROLES there (a backend test checks).
export const ROLES = ["user", "admin", "manager"];
export const DEFAULT_ROLE = "user";
// Roles of the earlier five-role model; stored values are migrated at start.
export const LEGACY_ROLES = { viewer: "user", analyst: "user", data_manager: "admin", super_admin: "manager" };
// May read the admin console (people, invites, sign-in activity).
export const CONSOLE_ROLES = ["admin", "manager"];
// May invite, change, suspend and reset accounts below admin.
export const ADMIN_ROLES = ["admin", "manager"];
// Admins and managers: only a manager may create, change, suspend or reset them.
export const PRIVILEGED_ROLES = ["admin", "manager"];
// Full control, including other admins and managers.
export const TOP_ROLE = "manager";

export function normalizeRole(role) {
  const name = LEGACY_ROLES[role] ?? role;
  return ROLES.includes(name) ? name : "user";
}
export const COOKIE_PREFIX = "intentbot";
export const MIN_PASSWORD = 10;
export const MAX_PASSWORD = 128;
