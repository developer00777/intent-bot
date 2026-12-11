// HTTP entry point of the auth service.
//
//   /api/auth/*                    Better Auth (sign-in, sign-out, session, password change,
//                                  email verification, forgot / reset password, Google sign-in)
//   /api/auth/onboarding/*         invite and password links (public, single use)
//   /internal/*                    called only by the FastAPI backend, with AUTH_INTERNAL_SECRET
//   /healthz                       liveness + MongoDB ping
//
// The browser reaches /api/auth/* through the Next.js proxy on the same origin.
// /internal/* is not proxied by the frontend and also requires the shared secret.

import { createServer } from "node:http";
import { createHash, timingSafeEqual } from "node:crypto";
import { pathToFileURL } from "node:url";

import { MongoClient } from "mongodb";

import { createAuth, enabledProviders } from "./auth.js";
import { ADMIN_ROLES, CONSOLE_ROLES, DEFAULT_ROLE, LEGACY_ROLES, loadConfig, normalizeRole, PRIVILEGED_ROLES, ROLES, TOP_ROLE } from "./config.js";
import { checkBrevo, checkSmtp, createMailer } from "./mailer.js";
import { cleanName, Onboarding, OnboardingError, validateEmail, validatePassword } from "./onboarding.js";

const MAX_BODY = 64 * 1024;

const SECURITY_HEADERS = {
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
};

function json(res, status, body, extra = {}) {
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", ...SECURITY_HEADERS, ...extra });
  res.end(JSON.stringify(body));
}

function fail(res, status, code, message) {
  json(res, status, { error: { code, message } });
}

async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw new OnboardingError(413, "too_large", "Request body too large.");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

function parseJson(buffer) {
  if (!buffer.length) return {};
  try {
    const value = JSON.parse(buffer.toString("utf8"));
    return value && typeof value === "object" ? value : {};
  } catch {
    throw new OnboardingError(400, "bad_json", "Invalid JSON body.");
  }
}

function headersFrom(req) {
  const headers = new Headers();
  for (const [key, value] of Object.entries(req.headers)) {
    if (value === undefined) continue;
    if (Array.isArray(value)) value.forEach((item) => headers.append(key, item));
    else headers.set(key, value);
  }
  return headers;
}

function clientIp(req) {
  const cf = req.headers["cf-connecting-ip"];
  if (typeof cf === "string" && cf) return cf;
  const forwarded = req.headers["x-forwarded-for"];
  if (typeof forwarded === "string" && forwarded) return forwarded.split(",")[0].trim();
  return req.socket.remoteAddress ?? null;
}

async function sendWebResponse(res, response, extraHeaders = {}) {
  const headers = { ...SECURITY_HEADERS, ...extraHeaders };
  response.headers.forEach((value, key) => {
    if (key.toLowerCase() !== "set-cookie") headers[key] = value;
  });
  const cookies = response.headers.getSetCookie?.() ?? [];
  if (cookies.length) headers["set-cookie"] = cookies;
  res.writeHead(response.status, headers);
  res.end(Buffer.from(await response.arrayBuffer()));
}

function safeEqual(a, b) {
  const left = Buffer.from(String(a ?? ""));
  const right = Buffer.from(String(b ?? ""));
  return left.length === right.length && timingSafeEqual(left, right);
}

export async function createApp(baseConfig = loadConfig()) {
  const config = { ...baseConfig };
  const client = new MongoClient(config.mongodbUri, { serverSelectionTimeoutMS: 5000 });
  await client.connect();
  const db = client.db(config.authDb);
  const onboarding = new Onboarding(db, config);
  const mailer = createMailer(config);

  // Personal API keys live in the backend's database. A new password must stop
  // keys created under the old one, also when the reset happened here by email.
  async function revokeApiKeys(email) {
    if (!config.appDb) return 0;
    try {
      const result = await client.db(config.appDb).collection("app_api_keys")
        .updateMany({ username: email, revoked_at: null }, { $set: { revoked_at: new Date() } });
      return result.modifiedCount;
    } catch (error) {
      console.error("could not revoke API keys after a password reset:", error?.message ?? error);
      return 0;
    }
  }
  // Called by Better Auth (see auth.js) after a password reset / a verified address.
  config.onPasswordReset = async (user) => {
    await onboarding.clearFailures(user.email);
    const keys = await revokeApiKeys(user.email);
    await onboarding.record("password.reset", { email: user.email, details: { api_keys_revoked: keys } });
  };
  config.onEmailVerified = async (user) => {
    await onboarding.record("email.verified", { email: user.email });
  };
  // Transactions need a replica set or sharded cluster (MongoDB Atlas always is).
  // A standalone server (local development) gets no transactions.
  const hello = await client.db("admin").command({ hello: 1 });
  const transactions = Boolean(hello.setName || hello.msg === "isdbgrid");
  const auth = createAuth(config, db, transactions ? client : undefined);
  await onboarding.ensureIndexes();
  const authContext = await auth.$context;
  // Three roles (user, admin, manager): rename the roles of the earlier five-role model.
  for (const [from, to] of Object.entries(LEGACY_ROLES)) {
    await db.collection("user").updateMany({ role: from }, { $set: { role: to } });
  }
  await onboarding.migrateRoles();
  // Two-step sign-in was removed (standard Better Auth email + password flow).
  // Clear the flag left on accounts by the earlier version; Better Auth without the
  // two-factor plugin ignores it, but the admin console should not show it.
  await db.collection("user").updateMany({ twoFactorEnabled: { $exists: true } }, { $unset: { twoFactorEnabled: "" } });

  // Same-origin check for the public onboarding POSTs (Better Auth does its
  // own for its endpoints).
  function originAllowed(req) {
    const origin = req.headers.origin;
    return !origin || origin.replace(/\/+$/, "") === config.frontendUrl;
  }

  async function sessionFor(headers) {
    const result = await auth.api.getSession({ headers });
    if (!result?.user || result.user.banned) return null;
    return result;
  }

  async function requireAdminSession(headers, allowed = ADMIN_ROLES) {
    const result = await sessionFor(headers);
    if (!result) throw new OnboardingError(401, "unauthenticated", "Sign in again.");
    if (!allowed.includes(normalizeRole(result.user.role))) {
      throw new OnboardingError(403, "forbidden", "Administrators only.");
    }
    return result;
  }

  // Admins and managers are only created, changed, suspended, reset or signed
  // out by a manager. The backend applies the same rule before it calls us;
  // this is the second lock.
  function requireManagerFor(actor, role, what) {
    if (PRIVILEGED_ROLES.includes(normalizeRole(role)) && normalizeRole(actor.role) !== TOP_ROLE) {
      throw new OnboardingError(403, "forbidden", `Only a manager can ${what}.`);
    }
  }

  async function userByEmail(email) {
    const found = await authContext.internalAdapter.findUserByEmail(validateEmail(email));
    if (!found?.user) throw new OnboardingError(404, "not_found", "User not found.");
    return found.user;
  }

  function publicUser(user) {
    return {
      id: user.id,
      email: user.email,
      name: user.name,
      role: normalizeRole(user.role || DEFAULT_ROLE),
      banned: Boolean(user.banned),
      email_verified: Boolean(user.emailVerified),
      created_at: user.createdAt ? new Date(user.createdAt).toISOString() : null,
    };
  }

  // ---------------- /internal (backend only) ----------------

  async function handleInternal(req, res, url) {
    if (!safeEqual(req.headers["x-internal-secret"], config.internalSecret)) {
      return fail(res, 401, "unauthorized", "Missing or wrong internal secret.");
    }
    const headers = headersFrom(req);
    headers.delete("x-internal-secret");
    const path = url.pathname;
    const body = req.method === "POST" ? parseJson(await readBody(req)) : {};

    if (path === "/internal/session" && req.method === "GET") {
      const result = await sessionFor(headers);
      if (!result) return fail(res, 401, "unauthenticated", "No valid session.");
      return json(res, 200, {
        user: publicUser(result.user),
        session: { id: result.session.id, expires_at: new Date(result.session.expiresAt).toISOString() },
      });
    }

    if (path === "/internal/invites" && req.method === "GET") {
      await requireAdminSession(headers, CONSOLE_ROLES);
      return json(res, 200, { invites: await onboarding.listInvites() });
    }

    if (path === "/internal/invites" && req.method === "POST") {
      const { user } = await requireAdminSession(headers);
      requireManagerFor(user, body.role, "invite an admin or a manager");
      const invite = await onboarding.createInvite({ name: body.name, role: body.role, email: body.email || null, createdBy: user.email });
      // An invite that names an address is emailed to it when mail can be sent.
      let emailed = false;
      if (invite.email && config.emailLinks) {
        try {
          await mailer.link({ kind: "invite", to: invite.email, name: invite.name, url: invite.url, minutes: config.inviteHours * 60 });
          emailed = true;
        } catch (error) {
          console.error("invite email failed:", error?.message ?? error);
        }
      }
      return json(res, 201, { ...invite, emailed });
    }

    if (path === "/internal/events" && req.method === "POST") {
      await requireAdminSession(headers, CONSOLE_ROLES);
      return json(res, 200, await onboarding.listEvents({
        page: body.page, pageSize: body.page_size, email: body.email, action: body.action,
        dateFrom: body.date_from, dateTo: body.date_to,
      }));
    }

    if (path === "/internal/events/summary" && req.method === "POST") {
      await requireAdminSession(headers, CONSOLE_ROLES);
      return json(res, 200, await onboarding.summarizeEvents(body.days));
    }

    const inviteMatch = path.match(/^\/internal\/invites\/([a-f0-9]{24})$/);
    if (inviteMatch && req.method === "DELETE") {
      const { user } = await requireAdminSession(headers);
      await onboarding.revokeInvite(inviteMatch[1], user.email);
      return json(res, 200, { ok: true });
    }

    if (path === "/internal/users" && req.method === "GET") {
      await requireAdminSession(headers, CONSOLE_ROLES);
      const result = await auth.api.listUsers({ headers, query: { limit: 500, sortBy: "createdAt", sortDirection: "desc" } });
      // Last sign-in and signed-in devices per person, counted in MongoDB.
      const now = new Date();
      const sessionStats = new Map();
      for (const row of await db.collection("session").aggregate([{ $group: {
        _id: "$userId",
        last: { $max: "$createdAt" },
        active: { $sum: { $cond: [{ $gt: ["$expiresAt", now] }, 1, 0] } },
      } }]).toArray()) {
        sessionStats.set(String(row._id), row);
      }
      const lastLogins = new Map();
      for (const row of await onboarding.events.aggregate([
        { $match: { action: { $in: ["login.success", "login.passkey", "login.sso", "invite.accept"] }, email: { $ne: null } } },
        { $group: { _id: "$email", last: { $max: "$at" } } },
      ]).toArray()) {
        lastLogins.set(row._id, row.last);
      }
      const passkeys = new Map();
      for (const row of !config.passkeys ? [] : await db.collection("passkey").aggregate([{ $group: { _id: "$userId", n: { $sum: 1 } } }]).toArray()) {
        passkeys.set(String(row._id), row.n);
      }
      return json(res, 200, {
        users: (result?.users ?? []).map((u) => {
          const stats = sessionStats.get(String(u.id));
          const last = [lastLogins.get(u.email), stats?.last].filter(Boolean).map((d) => new Date(d).getTime());
          return {
            ...publicUser(u),
            passkeys: passkeys.get(String(u.id)) ?? 0,
            active_sessions: stats?.active ?? 0,
            last_login_at: last.length ? new Date(Math.max(...last)).toISOString() : null,
          };
        }),
      });
    }

    const userAction = path.match(/^\/internal\/users\/(role|ban|unban|revoke-sessions|reset-link|sessions)$/);
    if (userAction && req.method === "POST") {
      const { user: admin } = await requireAdminSession(headers);
      const target = await userByEmail(body.email);
      const action = userAction[1];
      const ip = clientIp(req);
      const own = target.id === admin.id;

      if (action === "sessions") {
        // Signed-in devices of one person. The token never leaves this service.
        if (!own) requireManagerFor(admin, target.role, "see an admin's or a manager's sessions");
        const now = Date.now();
        const sessions = (await authContext.internalAdapter.listSessions(target.id))
          .filter((s) => new Date(s.expiresAt).getTime() > now)
          .map((s) => ({
            id: createHash("sha256").update(String(s.token)).digest("hex").slice(0, 12),
            created_at: s.createdAt ? new Date(s.createdAt).toISOString() : null,
            expires_at: s.expiresAt ? new Date(s.expiresAt).toISOString() : null,
            ip: s.ipAddress || null,
            user_agent: s.userAgent ? String(s.userAgent).slice(0, 200) : null,
          }));
        return json(res, 200, { sessions });
      }

      if (own) throw new OnboardingError(400, "self_change", "You can't change your own account here.");
      requireManagerFor(admin, target.role, "change an admin's or a manager's account");

      if (action === "role") {
        if (!ROLES.includes(body.role)) throw new OnboardingError(422, "invalid_role", "Unknown role.");
        requireManagerFor(admin, body.role, "assign the admin and manager roles");
        await auth.api.setRole({ headers, body: { userId: target.id, role: body.role } });
        await onboarding.record("user.role", { email: target.email, actor: admin.email, ip, details: { from: normalizeRole(target.role), role: body.role } });
        return json(res, 200, { ok: true });
      }
      if (action === "ban") {
        await auth.api.banUser({ headers, body: { userId: target.id, banReason: cleanName(body.reason) || undefined } });
        await onboarding.record("user.ban", { email: target.email, actor: admin.email, ip });
        return json(res, 200, { ok: true });
      }
      if (action === "unban") {
        await auth.api.unbanUser({ headers, body: { userId: target.id } });
        await onboarding.record("user.unban", { email: target.email, actor: admin.email, ip });
        return json(res, 200, { ok: true });
      }
      if (action === "revoke-sessions") {
        await auth.api.revokeUserSessions({ headers, body: { userId: target.id } });
        await onboarding.record("user.sessions_revoke", { email: target.email, actor: admin.email, ip });
        return json(res, 200, { ok: true });
      }
      // reset-link
      return json(res, 201, await onboarding.createResetLink({ userId: target.id, email: target.email, createdBy: admin.email }));
    }

    return fail(res, 404, "not_found", "Unknown internal endpoint.");
  }

  // ---------------- /api/auth/onboarding (public) ----------------

  async function handleOnboarding(req, res, url) {
    const path = url.pathname.replace(/^\/api\/auth\/onboarding/, "");
    const ip = clientIp(req);
    if (req.method === "POST" && !originAllowed(req)) {
      return fail(res, 403, "forbidden_origin", "Cross-site request blocked.");
    }

    if (path === "/providers" && req.method === "GET") {
      // Public: which "Continue with ..." buttons the sign-in page shows.
      return json(res, 200, {
        providers: enabledProviders(config),
        self_signup: Boolean(config.selfSignup),
        passkeys: Boolean(config.passkeys),
        // "Forgot password?" by email, and whether a new address must be confirmed first.
        password_reset: Boolean(config.emailLinks),
        email_verification: Boolean(config.emailVerification),
      });
    }

    if (path === "/password" && (req.method === "GET" || req.method === "POST")) {
      // Settings -> Security: does this account have a password? People who
      // joined with an emailed code have none and may set one here (needed for
      // the authenticator app). Changing an existing one goes through
      // Better Auth's /change-password, which asks for the current password.
      const headers = headersFrom(req);
      const current = await sessionFor(headers);
      if (!current) throw new OnboardingError(401, "unauthenticated", "Sign in again.");
      const account = await authContext.internalAdapter.findCredentialAccount(current.user.id);
      if (req.method === "GET") return json(res, 200, { has_password: Boolean(account?.password) });
      const body = parseJson(await readBody(req));
      const newPassword = validatePassword(body.password);
      if (account?.password) throw new OnboardingError(409, "password_set", "You already have a password. Use Change password.");
      await auth.api.setPassword({ body: { newPassword }, headers });
      await onboarding.record("user.password_set", { email: current.user.email, ip });
      return json(res, 200, { has_password: true });
    }

    if (path === "/invite" && req.method === "POST") {
      // Inspect: token in the body, never in the URL.
      const body = parseJson(await readBody(req));
      return json(res, 200, await onboarding.inspectInvite(body.token));
    }

    if (path === "/accept" && req.method === "POST") {
      const body = parseJson(await readBody(req));
      const email = validateEmail(body.email);
      const password = validatePassword(body.password);
      const invite = await onboarding.claimInvite(body.token, email);
      const name = cleanName(body.name) || invite.name;
      // An invite emailed to this exact address proves the person owns the inbox.
      const proven = Boolean(invite.email) && invite.email === email;
      try {
        await auth.api.createUser({ body: { email, password, name, role: invite.role, data: proven ? { emailVerified: true } : undefined } });
      } catch (error) {
        await onboarding.releaseInvite(invite._id);
        const message = String(error?.body?.message ?? error?.message ?? "");
        if (/already exists/i.test(message)) {
          throw new OnboardingError(409, "email_taken", "An account with this email already exists. Sign in instead.");
        }
        throw error;
      }
      await onboarding.record("invite.accept", { email, ip, details: { role: invite.role } });
      if (config.emailVerification && !proven) {
        // The address is not proven yet: send the verification link instead of signing in.
        await auth.api.sendVerificationEmail({ body: { email, callbackURL: "/verify-email" } });
        return json(res, 200, { verify_email: true, email });
      }
      // Sign the new user in straight away.
      const response = await auth.api.signInEmail({
        body: { email, password },
        headers: headersFrom(req),
        asResponse: true,
      });
      return sendWebResponse(res, response);
    }

    if (path === "/reset" && req.method === "POST") {
      const body = parseJson(await readBody(req));
      if (body.password === undefined) {
        return json(res, 200, await onboarding.inspectResetLink(body.token));
      }
      const password = validatePassword(body.password);
      const link = await onboarding.claimResetLink(body.token);
      try {
        const hash = await authContext.password.hash(password);
        const accounts = await authContext.internalAdapter.findAccounts(link.user_id);
        if (accounts.some((account) => account.providerId === "credential")) {
          await authContext.internalAdapter.updatePassword(link.user_id, hash);
        } else {
          await authContext.internalAdapter.linkAccount({
            userId: link.user_id,
            providerId: "credential",
            accountId: link.user_id,
            password: hash,
          });
        }
        // Every existing session of this person ends.
        await authContext.internalAdapter.deleteUserSessions(link.user_id);
        await onboarding.clearFailures(link.email);
      } catch (error) {
        await onboarding.releaseResetLink(link._id);
        throw error;
      }
      await onboarding.record("password_link.use", { email: link.email, ip });
      return json(res, 200, { ok: true, email: link.email });
    }

    return fail(res, 404, "not_found", "Unknown onboarding endpoint.");
  }

  // ---------------- Better Auth ----------------

  // Endpoints the browser must not call directly. Account administration goes
  // through the backend (/api/admin/*), which forwards to /internal/*.
  const BLOCKED = [/^\/api\/auth\/admin\//, /^\/api\/auth\/delete-user/,
    /^\/api\/auth\/forget-password\//,
    /^\/api\/auth\/change-email/,
    // "Forgot password" by email needs a way to send the link.
    ...(config.emailLinks ? [] : [/^\/api\/auth\/request-password-reset/, /^\/api\/auth\/reset-password/]),
    ...(config.selfSignup ? [] : [/^\/api\/auth\/sign-up\//])];

  async function handleBetterAuth(req, res, url) {
    if (BLOCKED.some((pattern) => pattern.test(url.pathname))) {
      return fail(res, 404, "not_found", "Not found.");
    }
    const body = req.method === "GET" || req.method === "HEAD" ? undefined : await readBody(req);
    const signIn = url.pathname === "/api/auth/sign-in/email" && req.method === "POST";
    const signUp = url.pathname === "/api/auth/sign-up/email" && req.method === "POST";
    let email = null;
    const resetRequest = url.pathname === "/api/auth/request-password-reset" && req.method === "POST";
    if (signIn || signUp || resetRequest) {
      try {
        email = String(parseJson(body).email ?? "").trim().toLowerCase() || null;
      } catch {
        email = null;
      }
    }
    if (signIn) {
      if (email) {
        const locked = await onboarding.lockedFor(email);
        if (locked) {
          await onboarding.record("login.locked", { email, ip: clientIp(req) });
          return json(res, 429, {
            code: "ACCOUNT_LOCKED",
            message: `Too many failed attempts. Try again in ${Math.ceil(locked / 60)} minute(s).`,
          }, { "retry-after": String(locked) });
        }
      }
    }

    const request = new Request(new URL(url.pathname + url.search, config.frontendUrl), {
      method: req.method,
      headers: headersFrom(req),
      body: body && body.length ? body : undefined,
    });
    const response = await auth.handler(request);

    if (signIn && email) {
      if (response.status === 200) {
        await onboarding.clearFailures(email);
        await onboarding.record("login.success", { email, ip: clientIp(req) });
      } else if (response.status === 401 || response.status === 403) {
        let code = null;
        try {
          code = (await response.clone().json())?.code ?? null;
        } catch {
          code = null;
        }
        if (code === "EMAIL_NOT_VERIFIED") {
          // The password was right; the address is not proven yet. Not a guess: no lockout.
          await onboarding.record("login.unverified", { email, ip: clientIp(req) });
        } else {
          const nowLocked = await onboarding.registerFailure(email);
          await onboarding.record(nowLocked ? "login.lockout" : "login.failed", { email, ip: clientIp(req) });
        }
      }
    }
    if (resetRequest && email) {
      // Recorded whether or not the address has an account (the answer is the same either way).
      await onboarding.record("password.reset_requested", { email, ip: clientIp(req) });
    }
    const social = url.pathname.match(/^\/api\/auth\/callback\/([a-z0-9-]+)$/);
    if (social && (response.headers.getSetCookie?.() ?? []).some((cookie) => cookie.includes("session_token="))) {
      await onboarding.record("login.sso", { ip: clientIp(req), details: { provider: social[1] } });
    }
    if (response.status === 200 && url.pathname === "/api/auth/passkey/verify-authentication") {
      await onboarding.record("login.passkey", { ip: clientIp(req) });
    }
    if (url.pathname === "/api/auth/sign-up/email" && response.status === 200) {
      await onboarding.record("signup", { email: email ?? null, ip: clientIp(req) });
    }
    if (url.pathname === "/api/auth/sign-out") {
      await onboarding.record("logout", { ip: clientIp(req) });
    }
    return sendWebResponse(res, response);
  }

  async function handle(req, res) {
    const url = new URL(req.url ?? "/", "http://internal");
    try {
      if (url.pathname === "/healthz") {
        await db.command({ ping: 1 });
        return json(res, 200, { ok: true });
      }
      if (url.pathname.startsWith("/internal/")) return await handleInternal(req, res, url);
      if (url.pathname.startsWith("/api/auth/onboarding/")) return await handleOnboarding(req, res, url);
      if (url.pathname.startsWith("/api/auth/")) return await handleBetterAuth(req, res, url);
      return fail(res, 404, "not_found", "Not found.");
    } catch (error) {
      if (error instanceof OnboardingError) return fail(res, error.status, error.code, error.message);
      // Better Auth APIError (thrown by auth.api.* calls)
      const status = Number(error?.statusCode ?? error?.status) || 0;
      if (status >= 400 && status < 500) {
        return fail(res, status, error?.body?.code ?? "request_failed", error?.body?.message ?? "Request refused.");
      }
      console.error("auth-service error:", error);
      return fail(res, 500, "internal_error", "Something went wrong.");
    }
  }

  const server = createServer((req, res) => {
    handle(req, res);
  });

  return {
    server,
    auth,
    db,
    onboarding,
    config,
    async close() {
      await new Promise((resolve) => server.close(resolve));
      await client.close();
    },
  };
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const config = loadConfig();
  const mailVia = config.brevo ? "Brevo" : "SMTP";
  const smtpProblem = config.brevo ? await checkBrevo(config.brevo) : config.smtp ? await checkSmtp(config.smtp) : null;
  if (smtpProblem) {
    if (config.emailVerification && config.emailVerificationExplicit) {
      // The operator asked for verification: keep it, and say loudly why links don't arrive.
      console.warn(`[email] ${mailVia} check failed (${smtpProblem}). EMAIL_VERIFICATION=true, so new addresses cannot be confirmed until the email settings are fixed.`);
    } else {
      // Mail cannot be sent: don't offer flows that depend on it, so nobody waits for a link
      // that never comes. Administrators can still issue password links (Admin console).
      config.emailVerification = false;
      config.emailLinks = false;
      console.warn(`[email] ${mailVia} check failed (${smtpProblem}).`);
      console.warn("[email] Email verification and \"Forgot password?\" emails are off until the email settings are fixed and the service restarts.");
    }
  } else if (config.brevo || config.smtp) console.log(`[email] sending through ${mailVia}`);
  const app = await createApp(config);
  app.server.listen(config.port, config.host, () => {
    console.log(`auth-service listening on http://${config.host}:${config.port}`);
  });
  const stop = async () => {
    await app.close();
    process.exit(0);
  };
  process.on("SIGTERM", stop);
  process.on("SIGINT", stop);
}
