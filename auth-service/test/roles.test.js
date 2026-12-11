// Three roles (user, admin, manager): who may create, change, suspend and
// inspect whom; the one-time Manager bootstrap; sign-in activity for the admin console.

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { after, before, test } from "node:test";

import { normalizeRole, ROLES } from "../src/config.js";
import { createApp } from "../src/server.js";

const FRONTEND = "http://localhost:3996";
const INTERNAL = "test-internal-secret-0123456789abcdefghij";
const SECRET = "test-better-auth-secret-0123456789abcdefghijkl";
const MONGO = process.env.TEST_MONGODB_URI || "mongodb://127.0.0.1:27017";
const DB = "intentbot_test_auth_roles";
const config = {
  port: 0,
  host: "127.0.0.1",
  secret: SECRET,
  internalSecret: INTERNAL,
  mongodbUri: MONGO,
  authDb: DB,
  frontendUrl: FRONTEND,
  secureCookies: false,
  sessionHours: 8,
  inviteHours: 72,
  resetLinkHours: 24,
  loginMaxFailures: 10,
  loginLockoutMinutes: 15,
};
const PASSWORD = "a-long-password-1";

let app;
let base;
let ip = 10;
const cookies = {};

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

function call(path, { method = "GET", body, cookie, internal = true } = {}) {
  const headers = { "content-type": "application/json", origin: FRONTEND, "x-forwarded-for": `10.1.0.${ip++}` };
  if (cookie) headers.cookie = cookie;
  if (internal) headers["x-internal-secret"] = INTERNAL;
  return fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
}

function post(path, cookie, body) {
  return call(path, { method: "POST", cookie, body });
}

async function join(name, role, email, key = role) {
  const invite = await app.onboarding.createInvite({ name, role, createdBy: "test" });
  const response = await call("/api/auth/onboarding/accept", {
    method: "POST", internal: false, body: { token: new URL(invite.url).hash.slice(1), email, password: PASSWORD },
  });
  assert.equal(response.status, 200, `${email} could not join`);
  cookies[key] = response.headers.getSetCookie().map((c) => c.split(";")[0]).join("; ");
  return cookies[key];
}

async function roleOf(email) {
  return (await app.db.collection("user").findOne({ email })).role;
}

test("three roles exist, lowest to highest; old names map to the new ones", () => {
  assert.deepEqual(ROLES, ["user", "admin", "manager"]);
  assert.equal(normalizeRole("viewer"), "user");
  assert.equal(normalizeRole("analyst"), "user");
  assert.equal(normalizeRole("data_manager"), "admin");
  assert.equal(normalizeRole("super_admin"), "manager");
  assert.equal(normalizeRole("admin"), "admin");
  // An unknown or missing role never becomes a powerful one.
  assert.equal(normalizeRole("owner"), "user");
  assert.equal(normalizeRole(undefined), "user");
});

test("every role can be invited from the server shell and signs in with that role", async () => {
  for (const role of ROLES) {
    const cookie = await join(`Person ${role}`, role, `${role}@example.com`);
    const session = await (await call("/internal/session", { cookie })).json();
    assert.equal(session.user.role, role);
  }
  await join("Second User", "user", "other@example.com", "other");
});

test("registering never makes an administrator: sign-up is closed and takes no role", async () => {
  const response = await call("/api/auth/sign-up/email", {
    method: "POST", internal: false, body: { email: "first@example.com", password: PASSWORD, name: "First", role: "manager" },
  });
  assert.notEqual(response.status, 200);
  assert.equal(await app.db.collection("user").countDocuments({ email: "first@example.com" }), 0);
});

test("a user cannot reach the people endpoints", async () => {
  for (const key of ["user", "other"]) {
    assert.equal((await call("/internal/users", { cookie: cookies[key] })).status, 403);
    assert.equal((await call("/internal/invites", { cookie: cookies[key] })).status, 403);
    assert.equal((await post("/internal/events", cookies[key], {})).status, 403);
    assert.equal((await post("/internal/events/summary", cookies[key], { days: 7 })).status, 403);
    assert.equal((await post("/internal/invites", cookies[key], { name: "X", role: "user" })).status, 403);
    assert.equal((await post("/internal/users/role", cookies[key], { email: "other@example.com", role: "admin" })).status, 403);
  }
});

test("an admin manages users, and no admin or manager", async () => {
  const admin = cookies.admin;
  assert.equal((await call("/internal/users", { cookie: admin })).status, 200);
  assert.equal((await post("/internal/events", admin, {})).status, 200);
  // Allowed: users.
  assert.equal((await post("/internal/users/role", admin, { email: "other@example.com", role: "user" })).status, 200);
  assert.equal((await post("/internal/invites", admin, { name: "New User", role: "user" })).status, 201);

  // Refused: handing out admin or manager, in a role change or an invite.
  for (const role of ["admin", "manager"]) {
    assert.equal((await post("/internal/users/role", admin, { email: "user@example.com", role })).status, 403);
    assert.equal((await post("/internal/invites", admin, { name: "Sneaky", role })).status, 403);
  }
  assert.equal(await roleOf("user@example.com"), "user");

  // Refused: touching a manager in any way.
  for (const [path, body] of [
    ["/internal/users/role", { email: "manager@example.com", role: "user" }],
    ["/internal/users/ban", { email: "manager@example.com" }],
    ["/internal/users/revoke-sessions", { email: "manager@example.com" }],
    ["/internal/users/reset-link", { email: "manager@example.com" }],
    ["/internal/users/sessions", { email: "manager@example.com" }],
  ]) {
    assert.equal((await post(path, admin, body)).status, 403, `${path} on a manager should be refused`);
  }
  assert.equal(await roleOf("manager@example.com"), "manager");
  assert.equal((await call("/internal/session", { cookie: cookies.manager })).status, 200);
  // Two-step sign-in was removed: its admin reset endpoint no longer exists.
  assert.equal((await post("/internal/users/reset-mfa", admin, { email: "user@example.com" })).status, 404);

  // Refused: changing their own account (no self-promotion, no self-lockout).
  assert.equal((await post("/internal/users/role", admin, { email: "admin@example.com", role: "manager" })).status, 400);
  assert.equal((await post("/internal/users/ban", admin, { email: "admin@example.com" })).status, 400);
  assert.equal(await roleOf("admin@example.com"), "admin");

  // Unknown roles are refused for everyone.
  assert.equal((await post("/internal/users/role", admin, { email: "user@example.com", role: "owner" })).status, 422);
});

test("a manager has full access: appoints and manages admins and managers", async () => {
  const root = cookies.manager;
  assert.equal((await post("/internal/users/role", root, { email: "user@example.com", role: "admin" })).status, 200);
  assert.equal(await roleOf("user@example.com"), "admin");
  assert.equal((await post("/internal/users/role", root, { email: "user@example.com", role: "user" })).status, 200);
  const invite = await post("/internal/invites", root, { name: "Second Manager", role: "manager" });
  assert.equal(invite.status, 201);
  assert.equal((await invite.json()).role, "manager");
  assert.equal((await post("/internal/users/sessions", root, { email: "admin@example.com" })).status, 200);
  assert.equal((await post("/internal/users/role", root, { email: "manager@example.com", role: "user" })).status, 400);
});

test("people list: last sign-in, signed-in devices and verification, never a secret", async () => {
  const response = await call("/internal/users", { cookie: cookies.admin });
  const text = await response.text();
  const { users } = JSON.parse(text);
  const user = users.find((u) => u.email === "user@example.com");
  assert.equal(user.role, "user");
  assert.equal(user.email_verified, false);
  assert.ok(user.active_sessions >= 1);
  assert.ok(!Number.isNaN(Date.parse(user.last_login_at)));
  assert.ok(!/password|token|secret/i.test(text), "the people list must not carry credentials");
});

test("signed-in devices of one person are listed without the session token", async () => {
  const response = await post("/internal/users/sessions", cookies.admin, { email: "user@example.com" });
  assert.equal(response.status, 200);
  const { sessions } = await response.json();
  assert.ok(sessions.length >= 1);
  const stored = await app.db.collection("session").find({}).toArray();
  for (const session of sessions) {
    assert.deepEqual(Object.keys(session).sort(), ["created_at", "expires_at", "id", "ip", "user_agent"]);
    assert.ok(!stored.some((row) => row.token === session.id), "the session token left the service");
  }
  // Signing the person out ends them all.
  assert.equal((await post("/internal/users/revoke-sessions", cookies.admin, { email: "user@example.com" })).status, 200);
  assert.equal((await call("/internal/session", { cookie: cookies.user })).status, 401);
  assert.equal((await (await post("/internal/users/sessions", cookies.admin, { email: "user@example.com" })).json()).sessions.length, 0);
});

test("sign-in activity: searchable, paginated, summarised per day", async () => {
  const failed = await call("/api/auth/sign-in/email", {
    method: "POST", internal: false, body: { email: "other@example.com", password: "not-the-password" },
  });
  assert.equal(failed.status, 401);

  const page = await (await post("/internal/events", cookies.admin, { page: 1, page_size: 5 })).json();
  assert.equal(page.events.length, 5);
  assert.equal(page.page_size, 5);
  assert.ok(page.total > 5 && page.pages > 1);
  assert.ok(page.actions.includes("invite.accept") && page.actions.includes("user.role"));
  assert.ok(Date.parse(page.events[0].at) >= Date.parse(page.events[4].at), "newest first");

  const byPerson = await (await post("/internal/events", cookies.admin, { email: "Other@Example.com", action: "login.failed" })).json();
  assert.equal(byPerson.total, 1);
  assert.equal(byPerson.events[0].email, "other@example.com");
  const roles = await (await post("/internal/events", cookies.admin, { action: "user." })).json();
  assert.ok(roles.total >= 3 && roles.events.every((event) => event.action.startsWith("user.")));
  const change = roles.events.find((event) => event.action === "user.role" && event.details.role === "admin");
  assert.equal(change.details.from, "user");
  assert.equal(change.actor, "manager@example.com");
  const future = await (await post("/internal/events", cookies.admin, { date_from: "2999-01-01" })).json();
  assert.equal(future.total, 0);

  const summary = await (await post("/internal/events/summary", cookies.admin, { days: 7 })).json();
  assert.equal(summary.series.length, 7);
  assert.equal(summary.signups, ROLES.length + 1);
  assert.equal(summary.failed, 1);
  assert.equal(summary.series.reduce((sum, day) => sum + day.signups, 0), summary.signups);
  assert.ok(!JSON.stringify(page).includes(PASSWORD));
});

test("starting the service renames roles of the five-role model", async () => {
  const people = app.db.collection("user");
  await people.updateOne({ email: "other@example.com" }, { $set: { role: "analyst" } });
  await people.updateOne({ email: "admin@example.com" }, { $set: { role: "data_manager" } });
  await people.updateOne({ email: "manager@example.com" }, { $set: { role: "super_admin" } });
  const again = await createApp(config);
  try {
    assert.equal(await roleOf("other@example.com"), "user");
    assert.equal(await roleOf("admin@example.com"), "admin");
    assert.equal(await roleOf("manager@example.com"), "manager");
  } finally {
    await again.close();
  }
});

function bootstrap(...args) {
  const script = fileURLToPath(new URL("../scripts/bootstrap-manager.js", import.meta.url));
  return spawnSync(process.execPath, [script, ...args], {
    encoding: "utf8",
    env: {
      ...process.env,
      BETTER_AUTH_SECRET: SECRET,
      AUTH_INTERNAL_SECRET: INTERNAL,
      MONGODB_URI: MONGO,
      MONGODB_AUTH_DB: DB,
      MONGODB_APP_DB: "",
      FRONTEND_URL: FRONTEND,
    },
  });
}

test("bootstrap command: promotes an existing account once, from the server shell only", async () => {
  // Already has a manager: refused.
  const refused = bootstrap("--email", "user@example.com");
  assert.equal(refused.status, 1, refused.stderr);
  assert.equal(await roleOf("user@example.com"), "user");

  // Unknown account and missing argument.
  assert.equal(bootstrap("--email", "nobody@example.com").status, 1);
  assert.equal(bootstrap().status, 2);

  // A not-yet-migrated "super_admin" record counts as a manager too.
  await app.db.collection("user").updateMany({ role: "manager" }, { $set: { role: "super_admin" } });
  assert.equal(bootstrap("--email", "user@example.com").status, 1);

  // A workspace without a manager.
  await app.db.collection("user").updateMany({ role: "super_admin" }, { $set: { role: "admin" } });
  const promoted = bootstrap("--email", "User@Example.com");
  assert.equal(promoted.status, 0, promoted.stderr);
  assert.equal(await roleOf("user@example.com"), "manager");
  const event = await app.db.collection("qc_auth_events").findOne({ action: "user.role", actor: "server-shell" });
  assert.equal(event.email, "user@example.com");
  assert.equal(event.details.bootstrap, true);

  // Running it again changes nothing and is not an error.
  assert.equal(bootstrap("--email", "user@example.com").status, 0);
  assert.equal(await app.db.collection("user").countDocuments({ role: "manager" }), 1);
});
