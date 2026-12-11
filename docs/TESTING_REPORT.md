# Testing report

Date: 2026-12-08 · Branch: `feature/enterprise-rbac-upgrade` · Machine: Windows 11, Python 3.10 venv,
Node 22, MongoDB (local standalone).

## Results

| Suite | Command | Result |
|---|---|---|
| Backend (FastAPI) | `.venv/Scripts/python -m pytest` | **460 passed**, 0 failed |
| Auth service (Better Auth) | `cd auth-service && npm test` | **43 passed**, 0 failed |
| Frontend types | `cd openui_test && npm run typecheck` | **0 errors** |
| Frontend lint | `npm run lint` | **0 errors, 0 warnings** |
| Frontend production build | `npm run build` | **succeeded** |
| Live end-to-end | `python -m scripts.e2e_better_auth --admin-email <test address>` | **79 / 79 checks passed** |
| Authorization probes | `scripts/security_audit/authz_probe.py` | **27 OK**, 0 vulnerable |
| LLM / PII probes | `scripts/security_audit/llm_probe.py` | **17 OK**, 0 vulnerable |
| Dependency audit | `cd auth-service && npm audit --omit=dev` | 0 vulnerabilities |

Tests marked `live` (real OpenRouter calls) are excluded from the default pytest run.

## What the live end-to-end run proves

The real auth service, the real backend (`APP_ENV=production`) and a production frontend build run on
spare ports with two throwaway databases that are dropped afterwards. Every request goes through the
frontend's proxy, the way a browser does. Emailed links are read from the auth service's log because no
mail server is configured in the test.

* **Fresh start:** the sign-in page renders; a signed-out visitor is sent to `/login`; the sign-in
  options report email verification and forgot-password on, and no emailed-code step.
* **First Super Admin:** `invite-admin.js --email` prints a one-time link; a different email is refused
  (403); the right person sets a password and is signed in with an httpOnly cookie; the link cannot be
  reused; the backend sees them as `super_admin`.
* **Empty workspace:** no datasets, conversations, artifacts, starter questions or projects.
* **Data cards:** CSV and Excel uploads are imported; the original file downloads byte-for-byte; the
  original-vs-standardized view answers; a PDF renamed to `.csv` is refused with "no OCR"; an `.exe` is
  refused; the import history lists the completed and the failed job with the stage it stopped at.
* **Isolation:** an invited analyst cannot see or read the admin's private upload, open the admin
  console, create invites, open the agent map, or open the admin's conversation. The admin does not see
  the analyst's private upload either.
* **Roles:** the admin makes the analyst a Data Manager, who can then read the admin console but cannot
  change users.
* **Admin password link:** sets a new password, ends the old session, the new password works, a wrong
  one is refused.
* **Forgot password by email:** the answer is identical for a known and an unknown address; the emailed
  link lands on the reset page with a token; the token works once; the old password stops working.
* **Sign-up with email verification:** sign-up gives no session; signing in before confirming returns
  `EMAIL_NOT_VERIFIED`; the emailed link confirms the address and signs the person in as an Analyst
  with an empty workspace; a role sent with sign-up is ignored.
* **No second step:** the two-factor and emailed-code endpoints return 404.
* **Sign-out:** succeeds, and the backend rejects the session afterwards.

## Automated tests by area

| File | Tests | Covers |
|---|---|---|
| `tests/test_permissions.py` | 37 | role matrix over real routes, private uploads, Data Manager scope, Admin cannot touch administrators, nobody changes their own role, last Super Admin protected, forged roles ignored, permission overrides, refused actions audited |
| `tests/test_better_auth_mode.py` | 13 | session resolve and mirror, 401 / 503, caching, conversation isolation, invites, role guards, suspension revokes API keys, password-link audit |
| `tests/test_admin.py` | 7 | admin console endpoints |
| `tests/test_analytics.py` | 10 | admin analytics from stored events, periods, empty states, CSV export |
| `tests/test_data_pipeline.py` | 25 | format detection from file bytes, unsupported files refused, originals kept and shared by hash, staged jobs, failure stage, retry once, original vs standardized, private originals, viewers cannot upload or download, delete removes unused originals |
| `auth-service/test/auth.test.js` | | invites (create, accept, reuse, expiry, revoke), lockout, password links, internal secret, admin-only internal endpoints, suspension |
| `auth-service/test/roles.test.js` | | five roles, legacy role migration, escalation rules, sessions list, bootstrap script |
| `auth-service/test/email-links.test.js` | | email verification, forgot / reset password, no account enumeration, bound invites, API keys revoked on reset |
| `auth-service/test/signup.test.js` | | open sign-up: Analyst only, no role injection, duplicates and weak passwords refused |
| `auth-service/test/sso.test.js` | | providers listed only when configured, unknown provider refused, foreign callback refused |

The remaining backend tests (368) cover chat, query validation, guardrails, datasets, explorer,
analytics lab, monitors, agents, MCP and hardening, and pass unchanged.

## Not tested

* **Google and Microsoft sign-in against the real providers.** This needs your own OAuth client id and
  secret. The code paths are covered with test values; a real sign-in was not performed or simulated.
* **Real email delivery.** No working SMTP login was available. The emails' content and links are
  tested; delivery through a mail server is not.
* **Cloudflare and Render deployments.** Nothing was deployed.
* **Browser-level UI automation.** The end-to-end run covers the same flows at the HTTP level through
  the real frontend server; pages were not clicked through in a browser.
