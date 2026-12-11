// Email through Brevo's HTTPS API (used where SMTP is blocked, e.g. Render free plan).
import assert from "node:assert/strict";
import { test } from "node:test";

import { parseSender } from "../src/config.js";
import { checkBrevo, createMailer } from "../src/mailer.js";

const brevo = { apiKey: "xkeysib-test", from: { name: "Intent Bot", email: "sender@example.com" } };

function fakeFetch(status = 201, calls = []) {
  return async (url, init = {}) => {
    calls.push({ url, init });
    return { ok: status >= 200 && status < 300, status, text: async () => "denied" };
  };
}

test("MAIL_FROM is read with or without a display name", () => {
  assert.deepEqual(parseSender("Intent Bot <me@gmail.com>"), { name: "Intent Bot", email: "me@gmail.com" });
  assert.deepEqual(parseSender("\"My App\" <me@gmail.com>"), { name: "My App", email: "me@gmail.com" });
  assert.deepEqual(parseSender("me@gmail.com"), { name: "Intent Bot", email: "me@gmail.com" });
  assert.equal(parseSender(""), null);
  assert.equal(parseSender("not an address"), null);
});

test("a link email is sent to Brevo with the key, sender and both bodies", async () => {
  const calls = [];
  const mailer = createMailer({ brevo, fetch: fakeFetch(201, calls) });
  await mailer.link({ kind: "verify", to: "user@example.com", name: "Ana", url: "https://site/verify?t=1", minutes: 60 });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.brevo.com/v3/smtp/email");
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers["api-key"], "xkeysib-test");
  const body = JSON.parse(calls[0].init.body);
  assert.deepEqual(body.sender, brevo.from);
  assert.deepEqual(body.to, [{ email: "user@example.com", name: "Ana" }]);
  assert.match(body.subject, /Confirm your email/);
  assert.ok(body.textContent.includes("https://site/verify?t=1"));
  assert.ok(body.htmlContent.includes("https://site/verify?t=1"));
});

test("a refused email raises an error instead of failing silently", async () => {
  const mailer = createMailer({ brevo, fetch: fakeFetch(401) });
  await assert.rejects(
    mailer.link({ kind: "reset", to: "user@example.com", url: "https://site/reset", minutes: 30 }),
    /Brevo refused the email \(401\)/,
  );
});

test("Brevo is preferred over SMTP when both are set", async () => {
  const calls = [];
  const mailer = createMailer({ brevo, smtp: { host: "smtp.invalid", port: 587, user: "u", pass: "p", from: "u" }, fetch: fakeFetch(201, calls) });
  await mailer.link({ kind: "invite", to: "new@example.com", url: "https://site/invite", minutes: 60 });
  assert.equal(calls.length, 1);
});

test("the start-up key check reports a bad key", async () => {
  assert.equal(await checkBrevo(brevo, fakeFetch(200)), null);
  assert.match(await checkBrevo(brevo, fakeFetch(401)), /401/);
});
