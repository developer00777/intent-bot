# Security review

Scope: authentication, authorization, data isolation, injection, secrets, MCP/A2A, deployment config.
Every fix below has an automated test (see TESTING_REPORT.md).

## Authentication

| Control | Implementation |
|---|---|
| No public sign-up | Better Auth `disableSignUp`; `/api/auth/sign-up/*` → 404; SSO `disableSignUp`; backend local signup/login → 404 in Better Auth mode |
| Password policy | 10–128 characters (Better Auth hashing, scrypt) |
| Brute force | per-IP rate limit (5 / 60 s, stored in MongoDB) + per-account lockout (10 failures → 15 min) |
| Sessions | httpOnly, SameSite=Lax, `__Secure-` prefix + Secure on HTTPS; 8 h absolute; revoked on password reset, ban, admin revoke |
| Invite / reset links | 256-bit random, SHA-256 at rest, single use (atomic), 72 h / 24 h, in URL fragment |
| Service-to-service | `AUTH_INTERNAL_SECRET` (32+ chars), constant-time compare; `/internal/*` never proxied to browsers (frontend only rewrites `/api/auth/*`) |
| Open redirect | Better Auth `trustedOrigins` = frontend only; test `foreign callback URL is refused` |
| CSRF | auth service checks Origin on onboarding POSTs; backend checks Origin on state-changing requests, now including `/ask` and `/a2a` |
| SSO account takeover | linking only to an existing account with the same verified email; Microsoft trusted only with a specific tenant |
| Auth service down | backend returns 503, never treats the user as signed in |
| Second factor | none by design: the standard Better Auth email + password flow with email verification; optional passkeys (WebAuthn, user verification required, bound to the site) with `PASSKEYS=true` |
| Concurrent users | per-request dataset scope in a context variable (copied into worker threads); caches keyed by scope; lab cache made atomic (a race could pair one user's scope with another's result) |

## Authorization and isolation (fixed in this work)

| Issue | Severity | Fix |
|---|---|---|
| Agent map listed every collection and counts to any signed-in user | High | `require_manager`; only collections the user may read (`backend/agents.py`) |
| A2A `tasks/get` returned other users' tasks | High | tasks stored with owner; others get "Task not found" (`backend/a2a.py`) |
| Analytics / insights secondary queries bypassed PII masking, read-only client and time limit | High | `read_db`, `maxTimeMS`, unsafe-operator check, `redact_pii`; PII fields excluded from breakdowns and geo |
| Admin uploads visible to everyone by default | Medium | every upload private by default |
| `__staging` collections and `app_*`/`system.*` could appear as datasets | Medium | `is_internal_collection` in `backend/db.py`; `__staging` names refused |
| Upload name collision revealed another user's private dataset | Low | neutral 409 `name_unavailable` |
| Explorer search/filter/sort on PII columns leaked values by inference | Medium | refused for masked viewers (400 `pii_filter`) |
| Deleted datasets left monitors, edits and caches behind | Low | shared `_remove_dataset` cleans them and clears caches |
| Opportunity intent matched ordinary questions | Low | stricter regex |

## Injection

* **Database queries:** model-written queries pass the existing validator (read-only stages, operator
  allowlist, collection scope), run on the read-only client with `maxTimeMS`.
* **Prompt injection via data:** prompts state data is untrusted and never instructions.
* **Generated UI:** remote image URLs, markdown images and `<img>` refused; only `data:image/*;base64`;
  links only from code-built citations with safe URLs; web text made plain.
* **MCP UI:** HTML escaped, no external loads, iframe `sandbox="allow-scripts"` without same-origin,
  message source and type checks.

## Secrets and configuration

* No secrets in source; `.env*` ignored except examples; examples contain empty values.
* `APP_ENV=production` refuses to start with local auth, sign-up on, a dev/test database name, sample
  seeding, or a short internal secret.
* MCP HTTP requires a 32+ char bearer token.
* `npm audit` for `auth-service`: 0 vulnerabilities.

## Residual risks / recommendations

* Invite and reset links are shared manually; whoever holds the link before it is used can claim it.
  Share over a private channel; links are short-lived and revocable.
* Session changes take up to 10 s to reach the backend (cache).
* Use a MongoDB user with only the `read` role for `MONGODB_READONLY_URI` in production.
* Put the auth service and backend behind HTTPS only; do not expose `/internal/*` publicly
  (Render private networking or an allowlist is recommended).
* Penetration testing by a third party has not been performed.
