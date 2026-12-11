// Settings: signing in is email + password only; email is for "forgot password"
// and invitations, unless EMAIL_VERIFICATION=true is set on purpose.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { loadConfig } from "../src/config.js";

const BASE = {
  BETTER_AUTH_SECRET: "test-better-auth-secret-0123456789abcdefghijkl",
  AUTH_INTERNAL_SECRET: "test-internal-secret-0123456789abcdefghij",
  MONGODB_URI: "mongodb://127.0.0.1:27017",
  MONGODB_AUTH_DB: "intentbot_test_config",
  MONGODB_APP_DB: "",
  FRONTEND_URL: "http://localhost:3000",
  BREVO_API_KEY: "xkeysib-test",
  MAIL_FROM: "Queryable <sender@example.com>",
};
const saved = { ...process.env };

function load(extra = {}) {
  for (const key of ["EMAIL_VERIFICATION", "SMTP_HOST", "SMTP_USER", "SMTP_PASS"]) delete process.env[key];
  Object.assign(process.env, BASE, extra);
  return loadConfig();
}

afterEach(() => {
  for (const key of Object.keys(process.env)) if (!(key in saved)) delete process.env[key];
  Object.assign(process.env, saved);
});

test("with email configured, sign-in sends no verification link unless asked to", () => {
  const config = load();
  assert.equal(config.emailVerification, false);
  // "Forgot password" still emails a link.
  assert.equal(config.emailLinks, true);
});

test("EMAIL_VERIFICATION=false and =true are honoured", () => {
  assert.equal(load({ EMAIL_VERIFICATION: "false" }).emailVerification, false);
  assert.equal(load({ EMAIL_VERIFICATION: "true" }).emailVerification, true);
});
