// Emailed links: verify your address, forgot / reset password, invitations
// bound to an address. Mail is captured in memory; nothing is sent.

import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { linkEmail } from "../src/mailer.js";
import { createApp } from "../src/server.js";

const FRONTEND = "http://localhost:3995";
const INTERNAL = "test-internal-secret-0123456789abcdefghij";
const outbox = [];
const config = {
  port: 0,
  host: "127.0.0.1",
  secret: "test-better-auth-secret-0123456789abcdefghijkl",
  internalSecret: INTERNAL,
  mongodbUri: process.env.TEST_MONGODB_URI || "mongodb://127.0.0.1:27017",
  authDb: "intentbot_test_auth_links",
  appDb: "intentbot_test_auth_links_app",
  frontendUrl: FRONTEND,
  secureCookies: false,
  sessionHours: 8,
  inviteHours: 72,
  resetLinkHours: 24,
  loginMaxFailures: 5,
  loginLockoutMinutes: 15,
  selfSignup: true,
  emailLinks: true,
  emailVerification: true,
  verificationMinutes: 60,
  passwordResetMinutes: 30,
  sendLink: async (message) => { outbox.push(message); },
};
const PASSWORD = "a-long-password-1";

let app;
let base;
let ip = 10;
let apiKeys;

before(async () => {
  app = await createApp(config);
  await app.db.dropDatabase();
  await app.onboarding.ensureIndexes();
  apiKeys = app.db.client.db(config.appDb).collection("app_api_keys");
  await apiKeys.deleteMany({});
  await new Promise((resolve) => app.server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${app.server.address().port}`;
});

after(async () => {
  await app.db.client.db(config.appDb).dropDatabase();
  await app.db.dropDatabase();
  await app.close();
});

function call(path, { method = "GET", body, cookie, internal = false, redirect = "manual" } = {}) {
  const headers = { "content-type": "application/json", origin: FRONTEND, "x-forwarded-for": `10.2.0.${ip++}` };
  if (cookie) headers.cookie = cookie;
  if (internal) headers["x-internal-secret"] = INTERNAL;
  return fetch(`${base}${path}`, { method, headers, redirect, body: body === undefined ? undefined : JSON.stringify(body) });
}

const cookieFrom = (response) => response.headers.getSetCookie().map((c) => c.split(";")[0]).join("; ");
// The link in the email points at the public site; in the test the service answers directly.
const local = (url) => { const u = new URL(url); return `${u.pathname}${u.search}`; };
const lastMail = (kind, to) => outbox.filter((m) => m.kind === kind && m.to === to).at(-1);
const signIn = (email, password) => call("/api/auth/sign-in/email", { method: "POST", body: { email, password } });
const actions = async () => new Set((await app.db.collection("qc_auth_events").find({}).toArray()).map((e) => e.action));

test("the sign-in page is told that reset by email and verification are on", async () => {
  const data = await (await call("/api/auth/onboarding/providers")).json();
  assert.equal(data.password_reset, true);
  assert.equal(data.email_verification, true);
});

test("sign-up sends a verification link and gives no session until it is used", async () => {
  const signUp = await call("/api/auth/sign-up/email", { method: "POST", body: { email: "new@example.com", password: PASSWORD, name: "New Person" } });
  assert.equal(signUp.status, 200);
  assert.ok(!cookieFrom(signUp).includes("session_token"), "an unverified sign-up must not be signed in");

  const mail = lastMail("verify", "new@example.com");
  assert.ok(mail, "no verification email was sent");
  assert.ok(mail.url.startsWith(`${FRONTEND}/api/auth/verify-email?token=`));

  // The right password is refused until the address is confirmed, and it is not counted as a guess.
  for (let attempt = 0; attempt < 7; attempt += 1) {
    const refused = await signIn("new@example.com", PASSWORD);
    assert.equal(refused.status, 403);
    assert.equal((await refused.json()).code, "EMAIL_NOT_VERIFIED");
  }
  assert.ok((await actions()).has("login.unverified"));
  assert.ok(!(await actions()).has("login.lockout"));
});

test("a tampered verification link is refused; the real one verifies and signs in, once", async () => {
  const mail = lastMail("verify", "new@example.com");
  const forged = await call(local(mail.url).replace(/token=[^&]+/, "token=not-a-real-token"));
  assert.notEqual(forged.headers.get("location")?.includes("error"), false);
  assert.equal((await app.db.collection("user").findOne({ email: "new@example.com" })).emailVerified, false);

  const verified = await call(local(mail.url));
  assert.equal(verified.status, 302);
  assert.ok(!String(verified.headers.get("location")).includes("error"));
  const cookie = cookieFrom(verified);
  assert.match(cookie, /intentbot\.session_token=/);
  const session = await (await call("/internal/session", { cookie, internal: true })).json();
  assert.equal(session.user.email, "new@example.com");
  assert.equal(session.user.email_verified, true);
  assert.equal(session.user.role, "user");
  assert.ok((await actions()).has("email.verified"));

  assert.equal((await signIn("new@example.com", PASSWORD)).status, 200);
});

test("the verification link can be sent again; unknown addresses get the same answer and no email", async () => {
  await call("/api/auth/sign-up/email", { method: "POST", body: { email: "slow@example.com", password: PASSWORD, name: "Slow" } });
  const before = outbox.length;
  const known = await call("/api/auth/send-verification-email", { method: "POST", body: { email: "slow@example.com", callbackURL: "/verify-email" } });
  const unknown = await call("/api/auth/send-verification-email", { method: "POST", body: { email: "nobody@example.com", callbackURL: "/verify-email" } });
  assert.equal(known.status, 200);
  assert.equal(unknown.status, known.status);
  assert.deepEqual(await unknown.json(), await known.json());
  assert.equal(outbox.length, before + 1);
  assert.equal(outbox.at(-1).to, "slow@example.com");
});

test("forgot password: same answer for any address, one email only for a real account", async () => {
  const before = outbox.length;
  const known = await call("/api/auth/request-password-reset", { method: "POST", body: { email: "new@example.com", redirectTo: "/reset-password" } });
  const unknown = await call("/api/auth/request-password-reset", { method: "POST", body: { email: "nobody@example.com", redirectTo: "/reset-password" } });
  assert.equal(known.status, 200);
  assert.equal(unknown.status, 200);
  assert.deepEqual(await unknown.json(), await known.json());
  assert.equal(outbox.length, before + 1);
  assert.equal(outbox.at(-1).kind, "reset");

  // A link to another site is refused (no open redirect in the email).
  const foreign = await call("/api/auth/request-password-reset", { method: "POST", body: { email: "new@example.com", redirectTo: "https://evil.example/steal" } });
  assert.notEqual(foreign.status, 200);
});

test("reset link: new password works once, ends sessions and revokes API keys", async () => {
  const old = cookieFrom(await signIn("new@example.com", PASSWORD));
  assert.equal((await call("/internal/session", { cookie: old, internal: true })).status, 200);
  await apiKeys.insertMany([
    { username: "new@example.com", key_hash: "a", revoked_at: null },
    { username: "other@example.com", key_hash: "b", revoked_at: null },
  ]);

  const mail = lastMail("reset", "new@example.com");
  const landing = await call(local(mail.url));
  assert.equal(landing.status, 302);
  const target = new URL(landing.headers.get("location"), FRONTEND);
  assert.equal(target.origin, FRONTEND);
  assert.equal(target.pathname, "/reset-password");
  const token = target.searchParams.get("token");
  assert.ok(token);

  const weak = await call("/api/auth/reset-password", { method: "POST", body: { token, newPassword: "short" } });
  assert.equal(weak.status, 400);
  const reset = await call("/api/auth/reset-password", { method: "POST", body: { token, newPassword: "brand-new-password-2" } });
  assert.equal(reset.status, 200);

  assert.equal((await call("/internal/session", { cookie: old, internal: true })).status, 401);
  assert.equal((await signIn("new@example.com", PASSWORD)).status, 401);
  assert.equal((await signIn("new@example.com", "brand-new-password-2")).status, 200);
  assert.ok((await apiKeys.findOne({ key_hash: "a" })).revoked_at instanceof Date);
  assert.equal((await apiKeys.findOne({ key_hash: "b" })).revoked_at, null);

  const again = await call("/api/auth/reset-password", { method: "POST", body: { token, newPassword: "another-password-3" } });
  assert.equal(again.status, 400);
  const guessed = await call("/api/auth/reset-password", { method: "POST", body: { token: "x".repeat(24), newPassword: "another-password-3" } });
  assert.equal(guessed.status, 400);

  const seen = await actions();
  assert.ok(seen.has("password.reset_requested") && seen.has("password.reset"));
  const text = JSON.stringify(await app.db.collection("qc_auth_events").find({}).toArray());
  assert.ok(!text.includes(token) && !text.includes("brand-new-password-2"), "a secret reached the event log");
});

test("an expired reset link is refused", async () => {
  await call("/api/auth/request-password-reset", { method: "POST", body: { email: "new@example.com", redirectTo: "/reset-password" } });
  await app.db.collection("verification").updateMany({}, { $set: { expiresAt: new Date(Date.now() - 1000) } });
  const landing = await call(local(lastMail("reset", "new@example.com").url));
  const target = new URL(landing.headers.get("location"), FRONTEND);
  assert.equal(target.searchParams.get("error"), "INVALID_TOKEN");
  assert.equal(target.searchParams.get("token"), null);
});

let adminCookie;

test("an invite for one address is emailed, only that address can accept, and it arrives verified", async () => {
  const root = await app.onboarding.createInvite({ name: "Root", role: "manager", email: "root@example.com", createdBy: "server-shell" });
  const accept = await call("/api/auth/onboarding/accept", {
    method: "POST", body: { token: new URL(root.url).hash.slice(1), email: "root@example.com", password: PASSWORD },
  });
  assert.equal(accept.status, 200);
  adminCookie = cookieFrom(accept);
  assert.match(adminCookie, /session_token=/);

  const created = await call("/internal/invites", {
    method: "POST", cookie: adminCookie, internal: true, body: { name: "Ana", role: "user", email: "Ana@Example.com" },
  });
  assert.equal(created.status, 201);
  const invite = await created.json();
  assert.equal(invite.email, "ana@example.com");
  assert.equal(invite.emailed, true);
  const mail = lastMail("invite", "ana@example.com");
  assert.equal(mail.url, invite.url);
  const token = new URL(invite.url).hash.slice(1);

  const inspected = await (await call("/api/auth/onboarding/invite", { method: "POST", body: { token } })).json();
  assert.equal(inspected.email, "ana@example.com");

  const wrong = await call("/api/auth/onboarding/accept", { method: "POST", body: { token, email: "mallory@example.com", password: PASSWORD } });
  assert.equal(wrong.status, 403);
  assert.equal(await app.db.collection("user").countDocuments({ email: "mallory@example.com" }), 0);

  const right = await call("/api/auth/onboarding/accept", { method: "POST", body: { token, email: "ana@example.com", password: PASSWORD } });
  assert.equal(right.status, 200);
  const session = await (await call("/internal/session", { cookie: cookieFrom(right), internal: true })).json();
  assert.equal(session.user.role, "user");
  assert.equal(session.user.email_verified, true);
});

test("an open invite link still needs the address confirmed before the first session", async () => {
  const invite = await app.onboarding.createInvite({ name: "Open", role: "user", createdBy: "test" });
  const accept = await call("/api/auth/onboarding/accept", {
    method: "POST", body: { token: new URL(invite.url).hash.slice(1), email: "open@example.com", password: PASSWORD },
  });
  assert.equal(accept.status, 200);
  assert.deepEqual(await accept.json(), { verify_email: true, email: "open@example.com" });
  assert.ok(!cookieFrom(accept).includes("session_token"));
  assert.equal((await signIn("open@example.com", PASSWORD)).status, 403);
  const verified = await call(local(lastMail("verify", "open@example.com").url));
  assert.match(cookieFrom(verified), /session_token=/);
});

test("email text: the link, how long it lasts, and escaped names", () => {
  const mail = linkEmail({ kind: "reset", name: "<b>Eve</b>", url: "https://app.example/reset?x=1&y=2", minutes: 30 });
  assert.match(mail.subject, /Reset your/);
  assert.ok(mail.text.includes("https://app.example/reset?x=1&y=2"));
  assert.ok(mail.text.includes("30 minutes"));
  assert.ok(!mail.html.includes("<b>Eve</b>"));
  assert.ok(mail.html.includes("&lt;b&gt;Eve&lt;/b&gt;"));
  assert.throws(() => linkEmail({ kind: "nope", url: "x", minutes: 1 }));
});
