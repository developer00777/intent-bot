// SELF_SIGNUP=true: anyone can create an account; it is always a standard
// user with nothing but their own (empty) workspace.

import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { createApp } from "../src/server.js";

const FRONTEND = "http://localhost:3997";
const INTERNAL = "test-internal-secret-0123456789abcdefghij";
const base_config = {
  port: 0,
  host: "127.0.0.1",
  secret: "test-better-auth-secret-0123456789abcdefghijkl",
  internalSecret: INTERNAL,
  mongodbUri: process.env.TEST_MONGODB_URI || "mongodb://127.0.0.1:27017",
  authDb: "intentbot_test_auth_signup",
  frontendUrl: FRONTEND,
  secureCookies: false,
  sessionHours: 8,
  inviteHours: 72,
  resetLinkHours: 24,
  loginMaxFailures: 10,
  loginLockoutMinutes: 15,
  selfSignup: true,
};

let app;
let base;
let ip = 10;

before(async () => {
  app = await createApp(base_config);
  await app.db.dropDatabase();
  await app.onboarding.ensureIndexes();
  await new Promise((resolve) => app.server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${app.server.address().port}`;
});

after(async () => {
  await app.db.dropDatabase();
  await app.close();
});

function call(path, { method = "GET", body, cookie, internal = false, origin = FRONTEND } = {}) {
  const headers = { "content-type": "application/json", origin, "x-forwarded-for": `10.2.0.${ip++}` };
  if (cookie) headers.cookie = cookie;
  if (internal) headers["x-internal-secret"] = INTERNAL;
  return fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
}
const cookieFrom = (r) => r.headers.getSetCookie().map((c) => c.split(";")[0]).join("; ");

test("the sign-in page is told that sign-up is open", async () => {
  const body = await (await call("/api/auth/onboarding/providers")).json();
  assert.equal(body.self_signup, true);
  assert.equal(body.passkeys, false);
  assert.deepEqual(body.providers, []);
});

test("anyone can create an account and is signed in as a standard user", async () => {
  const response = await call("/api/auth/sign-up/email", {
    method: "POST", body: { name: "Sam", email: "Sam@Example.test", password: "long-enough-pass" },
  });
  assert.equal(response.status, 200);
  const cookie = cookieFrom(response);
  const session = await (await call("/internal/session", { internal: true, cookie })).json();
  assert.equal(session.user.email, "sam@example.test");
  assert.equal(session.user.role, "user");
  assert.ok(await app.onboarding.events.findOne({ action: "signup", email: "sam@example.test" }));
});

test("sign-up cannot choose a role, reuse an email, use a weak password or come from another site", async () => {
  const role = await call("/api/auth/sign-up/email", {
    method: "POST", body: { name: "Eve", email: "eve@example.test", password: "long-enough-pass", role: "admin" },
  });
  if (role.status === 200) {
    const session = await (await call("/internal/session", { internal: true, cookie: cookieFrom(role) })).json();
    assert.equal(session.user.role, "user");
  } else {
    assert.equal(role.status, 400);
  }
  const again = await call("/api/auth/sign-up/email", {
    method: "POST", body: { name: "Sam 2", email: "sam@example.test", password: "another-long-pass" },
  });
  assert.notEqual(again.status, 200);
  const weak = await call("/api/auth/sign-up/email", {
    method: "POST", body: { name: "Wes", email: "wes@example.test", password: "short" },
  });
  assert.equal(weak.status, 400);
  const foreign = await call("/api/auth/sign-up/email", {
    method: "POST", origin: "https://evil.example", body: { name: "X", email: "x@example.test", password: "long-enough-pass" },
  });
  assert.equal(foreign.status, 403);
});

test("admin endpoints stay blocked even with open sign-up", async () => {
  const response = await call("/api/auth/admin/list-users");
  assert.equal(response.status, 404);
});

test("passkeys are off unless PASSKEYS=true", async () => {
  const response = await call("/api/auth/passkey/generate-authenticate-options");
  assert.equal(response.status, 404);
});
