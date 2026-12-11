// End-to-end tests for the auth service against a real MongoDB.
// Uses a throwaway database (intentbot_test_auth) that is dropped afterwards.

import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { createApp } from "../src/server.js";

const FRONTEND = "http://localhost:3999";
const INTERNAL = "test-internal-secret-0123456789abcdefghij";
const config = {
  port: 0,
  host: "127.0.0.1",
  secret: "test-better-auth-secret-0123456789abcdefghijkl",
  internalSecret: INTERNAL,
  mongodbUri: process.env.TEST_MONGODB_URI || "mongodb://127.0.0.1:27017",
  authDb: "intentbot_test_auth",
  frontendUrl: FRONTEND,
  secureCookies: false,
  sessionHours: 8,
  inviteHours: 72,
  resetLinkHours: 24,
  loginMaxFailures: 3,
  loginLockoutMinutes: 15,
};

let app;
let base;

before(async () => {
  app = await createApp(config);
  await app.db.dropDatabase();
  await app.onboarding.ensureIndexes();
  await new Promise((resolve) => app.server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${app.server.address().port}`;
});

after(async () => {
  await app.db.dropDatabase();
  await app.close();
});

function cookieFrom(response) {
  return response.headers.getSetCookie().map((c) => c.split(";")[0]).join("; ");
}

// Every test uses a distinct fake IP so Better Auth's per-IP limit (5/min on
// sign-in) does not interfere with the per-account lockout under test.
let ipCounter = 10;
function call(path, { method = "GET", body, cookie, internal = false, origin = FRONTEND, ip } = {}) {
  const headers = { "content-type": "application/json", origin, "x-forwarded-for": ip ?? `10.0.0.${ipCounter++}` };
  if (cookie) headers.cookie = cookie;
  if (internal) headers["x-internal-secret"] = INTERNAL;
  return fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
}

function tokenOf(url) {
  return new URL(url).hash.slice(1);
}

async function acceptInvite(name, role, email, password) {
  const invite = await app.onboarding.createInvite({ name, role, createdBy: "test" });
  const response = await call("/api/auth/onboarding/accept", {
    method: "POST",
    body: { token: tokenOf(invite.url), email, password },
  });
  return { invite, response };
}

let adminCookie;

test("first admin: invite link -> own email and password -> signed in", async () => {
  const invite = await app.onboarding.createInvite({ name: "Admin One", role: "manager", createdBy: "server-shell" });
  assert.match(invite.url, /^http:\/\/localhost:3999\/invite#[A-Za-z0-9_-]{43}$/);

  const inspect = await call("/api/auth/onboarding/invite", { method: "POST", body: { token: tokenOf(invite.url) } });
  assert.equal(inspect.status, 200);
  assert.deepEqual((await inspect.json()).role, "manager");

  const accept = await call("/api/auth/onboarding/accept", {
    method: "POST",
    body: { token: tokenOf(invite.url), email: "Admin.One@Example.com", password: "a-long-password-1" },
  });
  assert.equal(accept.status, 200);
  adminCookie = cookieFrom(accept);
  assert.match(adminCookie, /intentbot\.session_token=/);

  const session = await call("/internal/session", { cookie: adminCookie, internal: true });
  assert.equal(session.status, 200);
  const data = await session.json();
  assert.equal(data.user.email, "admin.one@example.com");
  assert.equal(data.user.role, "manager");
  assert.equal(data.user.name, "Admin One");
});

test("an invite link works only once", async () => {
  const { invite, response } = await acceptInvite("Once", "user", "once@example.com", "a-long-password-2");
  assert.equal(response.status, 200);
  const again = await call("/api/auth/onboarding/accept", {
    method: "POST",
    body: { token: tokenOf(invite.url), email: "twice@example.com", password: "a-long-password-2" },
  });
  assert.equal(again.status, 404);
});

test("invite to an email that already has an account is refused and the link stays usable", async () => {
  const invite = await app.onboarding.createInvite({ name: "Dup", role: "user", createdBy: "test" });
  const dup = await call("/api/auth/onboarding/accept", {
    method: "POST",
    body: { token: tokenOf(invite.url), email: "once@example.com", password: "a-long-password-3" },
  });
  assert.equal(dup.status, 409);
  const ok = await call("/api/auth/onboarding/accept", {
    method: "POST",
    body: { token: tokenOf(invite.url), email: "dup@example.com", password: "a-long-password-3" },
  });
  assert.equal(ok.status, 200);
});

test("weak password, bad email, foreign origin and bad token are refused", async () => {
  const invite = await app.onboarding.createInvite({ name: "V", role: "user", createdBy: "test" });
  const token = tokenOf(invite.url);
  const weak = await call("/api/auth/onboarding/accept", { method: "POST", body: { token, email: "v@example.com", password: "short" } });
  assert.equal(weak.status, 422);
  const badEmail = await call("/api/auth/onboarding/accept", { method: "POST", body: { token, email: "nope", password: "a-long-password-4" } });
  assert.equal(badEmail.status, 422);
  const cross = await call("/api/auth/onboarding/accept", {
    method: "POST", origin: "https://evil.example", body: { token, email: "v@example.com", password: "a-long-password-4" },
  });
  assert.equal(cross.status, 403);
  const badToken = await call("/api/auth/onboarding/invite", { method: "POST", body: { token: "x".repeat(43) } });
  assert.equal(badToken.status, 404);
});

test("expired invite is refused", async () => {
  const invite = await app.onboarding.createInvite({ name: "Late", role: "user", createdBy: "test" });
  await app.db.collection("qc_invitations").updateOne({ name: "Late" }, { $set: { expires_at: new Date(Date.now() - 1000) } });
  const response = await call("/api/auth/onboarding/accept", {
    method: "POST", body: { token: tokenOf(invite.url), email: "late@example.com", password: "a-long-password-5" },
  });
  assert.equal(response.status, 404);
});

test("public sign-up and direct admin endpoints are blocked", async () => {
  const signup = await call("/api/auth/sign-up/email", {
    method: "POST", body: { email: "x@example.com", password: "a-long-password-6", name: "X" },
  });
  assert.equal(signup.status, 404);
  const adminApi = await call("/api/auth/admin/list-users", { cookie: adminCookie });
  assert.equal(adminApi.status, 404);
});

test("sign in, sign out, wrong password", async () => {
  const good = await call("/api/auth/sign-in/email", {
    method: "POST", body: { email: "once@example.com", password: "a-long-password-2" },
  });
  assert.equal(good.status, 200);
  const cookie = cookieFrom(good);
  assert.equal((await call("/internal/session", { cookie, internal: true })).status, 200);

  const out = await call("/api/auth/sign-out", { method: "POST", cookie, body: {} });
  assert.equal(out.status, 200);
  assert.equal((await call("/internal/session", { cookie, internal: true })).status, 401);

  const bad = await call("/api/auth/sign-in/email", {
    method: "POST", body: { email: "once@example.com", password: "wrong-password-xx" },
  });
  assert.equal(bad.status, 401);
});

test("account locks after repeated failures from different addresses", async () => {
  await acceptInvite("Lock", "user", "lock@example.com", "a-long-password-7");
  for (let i = 0; i < config.loginMaxFailures; i += 1) {
    await call("/api/auth/sign-in/email", { method: "POST", body: { email: "lock@example.com", password: "nope-nope-nope" } });
  }
  const locked = await call("/api/auth/sign-in/email", {
    method: "POST", body: { email: "lock@example.com", password: "a-long-password-7" },
  });
  assert.equal(locked.status, 429);
});

test("internal endpoints need the shared secret", async () => {
  const response = await call("/internal/session", { cookie: adminCookie });
  assert.equal(response.status, 401);
});

test("admin: invites, roles, ban, sessions, reset link; non-admin is refused", async () => {
  const created = await call("/internal/invites", { method: "POST", cookie: adminCookie, internal: true, body: { name: "Manager M", role: "admin" } });
  assert.equal(created.status, 201);
  const invite = await created.json();
  const listed = await (await call("/internal/invites", { cookie: adminCookie, internal: true })).json();
  assert.ok(listed.invites.some((item) => item.id === invite.id && item.status === "pending"));

  const accept = await call("/api/auth/onboarding/accept", {
    method: "POST", body: { token: tokenOf(invite.url), email: "manager@example.com", password: "a-long-password-8" },
  });
  const managerCookie = cookieFrom(accept);
  const managerSession = await (await call("/internal/session", { cookie: managerCookie, internal: true })).json();
  assert.equal(managerSession.user.role, "admin");

  // An admin may list people but not hand out the admin role.
  assert.equal((await call("/internal/users", { cookie: managerCookie, internal: true })).status, 200);
  const denied = await call("/internal/users/role", {
    method: "POST", cookie: managerCookie, internal: true, body: { email: "once@example.com", role: "admin" },
  });
  assert.equal(denied.status, 403);

  const users = await (await call("/internal/users", { cookie: adminCookie, internal: true })).json();
  assert.ok(users.users.some((u) => u.email === "manager@example.com"));

  const role = await call("/internal/users/role", {
    method: "POST", cookie: adminCookie, internal: true, body: { email: "manager@example.com", role: "user" },
  });
  assert.equal(role.status, 200);
  assert.equal((await (await call("/internal/session", { cookie: managerCookie, internal: true })).json()).user.role, "user");

  const ban = await call("/internal/users/ban", { method: "POST", cookie: adminCookie, internal: true, body: { email: "manager@example.com" } });
  assert.equal(ban.status, 200);
  assert.equal((await call("/internal/session", { cookie: managerCookie, internal: true })).status, 401);
  const bannedLogin = await call("/api/auth/sign-in/email", {
    method: "POST", body: { email: "manager@example.com", password: "a-long-password-8" },
  });
  assert.notEqual(bannedLogin.status, 200);
  assert.equal((await call("/internal/users/unban", { method: "POST", cookie: adminCookie, internal: true, body: { email: "manager@example.com" } })).status, 200);

  // Reset link: new password works, old one and old sessions stop working.
  const before = await call("/api/auth/sign-in/email", { method: "POST", body: { email: "dup@example.com", password: "a-long-password-3" } });
  const oldCookie = cookieFrom(before);
  const link = await (await call("/internal/users/reset-link", { method: "POST", cookie: adminCookie, internal: true, body: { email: "dup@example.com" } })).json();
  assert.match(link.url, /\/reset-password#/);
  const peek = await call("/api/auth/onboarding/reset", { method: "POST", body: { token: tokenOf(link.url) } });
  assert.equal((await peek.json()).email, "dup@example.com");
  const reset = await call("/api/auth/onboarding/reset", { method: "POST", body: { token: tokenOf(link.url), password: "brand-new-password-9" } });
  assert.equal(reset.status, 200);
  assert.equal((await call("/internal/session", { cookie: oldCookie, internal: true })).status, 401);
  assert.equal((await call("/api/auth/sign-in/email", { method: "POST", body: { email: "dup@example.com", password: "a-long-password-3" } })).status, 401);
  assert.equal((await call("/api/auth/sign-in/email", { method: "POST", body: { email: "dup@example.com", password: "brand-new-password-9" } })).status, 200);
  const reuse = await call("/api/auth/onboarding/reset", { method: "POST", body: { token: tokenOf(link.url), password: "another-password-10" } });
  assert.equal(reuse.status, 404);

  const revoke = await call(`/internal/invites/${invite.id}`, { method: "DELETE", cookie: adminCookie, internal: true });
  assert.equal(revoke.status, 404); // already accepted: nothing open to revoke
});

test("security events are logged without secrets", async () => {
  const events = await app.db.collection("qc_auth_events").find({}).toArray();
  const actions = new Set(events.map((e) => e.action));
  for (const action of ["invite.create", "invite.accept", "login.success", "login.failed", "login.lockout", "user.role", "user.ban", "password_link.use"]) {
    assert.ok(actions.has(action), `missing ${action}`);
  }
  const text = JSON.stringify(events);
  assert.ok(!text.includes("a-long-password"), "password leaked into the event log");
});

test("change own password through Better Auth", async () => {
  const signIn = await call("/api/auth/sign-in/email", { method: "POST", body: { email: "once@example.com", password: "a-long-password-2" } });
  const cookie = cookieFrom(signIn);
  const change = await call("/api/auth/change-password", {
    method: "POST", cookie, body: { currentPassword: "a-long-password-2", newPassword: "changed-password-11", revokeOtherSessions: true },
  });
  assert.equal(change.status, 200);
  assert.equal((await call("/api/auth/sign-in/email", { method: "POST", body: { email: "once@example.com", password: "changed-password-11" } })).status, 200);
});
