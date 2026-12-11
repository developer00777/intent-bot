# Better Auth design

Status: **implemented and tested**. Code: `auth-service/` (Better Auth 1.7.29 with the official MongoDB
adapter), `backend/better_auth.py`, and the frontend sign-in, invite, verify and reset pages.
Verified by `auth-service/test/*.test.js`, `tests/test_better_auth_mode.py`, `tests/test_permissions.py`
and the live end-to-end run `scripts/e2e_better_auth.py` (see TESTING_REPORT.md).

Everything here follows the official documentation at https://www.better-auth.com/docs. There is no
other sign-in system in the repository: the old built-in username/password login was removed.

## What is switched on

| Better Auth feature | Docs page | Configuration |
|---|---|---|
| Email and password | `authentication/email-password` | `emailAndPassword.enabled`, 10–128 characters, scrypt hashing (the default) |
| Email verification | `concepts/email` | `requireEmailVerification`, `sendOnSignUp`, `sendOnSignIn`, `autoSignInAfterVerification`; on with `EMAIL_VERIFICATION=true` |
| Forgot / reset password | `authentication/email-password` | `sendResetPassword`, `resetPasswordTokenExpiresIn` (30 min), `revokeSessionsOnPasswordReset`, `onPasswordReset` |
| Change password | `authentication/email-password` | `POST /api/auth/change-password`, optionally revoking other sessions |
| Google sign-in | `authentication/google` | `socialProviders.google`; redirect `<FRONTEND_URL>/api/auth/callback/google` |
| Microsoft sign-in | `authentication/microsoft` | `socialProviders.microsoft` with a tenant id |
| Account linking | `concepts/users-accounts` | `accountLinking.enabled`, `allowDifferentEmails: false`, `requireLocalEmailVerified: true` |
| Sessions | `concepts/session-management` | 8 h absolute, no refresh, no cookie cache; list and revoke |
| Rate limiting | `concepts/rate-limit` | `storage: "database"`, custom rules per endpoint |
| Admin plugin | `plugins/admin` | five roles with access control; ban, role, sessions |
| Passkeys (optional) | `plugins/passkey` | only with `PASSKEYS=true` |

**Not installed:** the two-factor plugin and the email-OTP plugin. Better Auth documents both as
optional; this project uses neither, so a password (or Google) is the whole sign-in.

## Why a separate service

Better Auth is a TypeScript library; the backend is Python (FastAPI). Better Auth therefore runs as a
small Node 22 service (`auth-service/`, routing on `node:http`, no framework, no build step). It was not
placed inside the Cloudflare Worker that serves Next.js because a MongoDB driver on Workers is not a
proven combination for Better Auth's adapter.

```text
Browser ──(one origin)──► Next.js frontend
                             ├── /api/auth/*  ──rewrite──► auth-service (Better Auth, Node)  ──► MongoDB  <auth db>
                             └── /api/*       ──rewrite──► FastAPI backend                   ──► MongoDB  <app db>
FastAPI ──GET /internal/session (shared secret, cookie forwarded)──► auth-service
```

* The browser only talks to the frontend origin, so the session cookie is first-party, `httpOnly`,
  `SameSite=Lax`, and `Secure` on HTTPS.
* The backend never sees a password. It forwards the request's cookie to `GET /internal/session`
  (authenticated with `AUTH_INTERNAL_SECRET`, compared in constant time) and receives the user, role and
  session.
* A verified session is cached for `AUTH_SESSION_CACHE_SECONDS` (default 10 s). A suspension, role
  change, sign-out or password reset therefore applies within 10 seconds, and at once for the entries
  the backend clears itself after an admin action.
* If the auth service is down the backend answers **503 `auth_unavailable`**, never "signed in".
* Users are mirrored into the backend's `app_users` (email as `username`, no password hash), so per-user
  features (threads, artifacts, API keys, plans, project access, permission overrides) have one key.

## Account lifecycle

1. **First Manager** (full access). From the server shell only:
   `node --env-file=.env scripts/invite-admin.js --name "Full Name" --email you@company.com`, or
   `scripts/bootstrap-manager.js --email ...` for an existing account. Registering first gives no
   privileges.
2. **Invite.** *Admin console → People → Invite*: a name, a role the inviter may assign, and optionally
   the person's email (the link is then emailed and only works for that address).
3. **Accept.** The person opens `/invite#<token>`, confirms their email and chooses a password. An invite
   bound to their address proves the inbox, so the account starts verified and signed in. Otherwise,
   with verification on, they get a verification email first.
4. **Open sign-up** (`SELF_SIGNUP=true`). "Create account" and Google may create accounts. New accounts
   are always `analyst`; a role sent by the client is ignored. Five sign-ups per IP address per hour.
5. **Forgot password.** `POST /api/auth/request-password-reset` emails a single-use link; the answer is
   identical for unknown addresses. Without mail, an admin issues a password link instead.

Link security (invites and admin-issued password links):

| Property | Invite | Password link |
|---|---|---|
| Token | 32 random bytes, base64url | same |
| Stored | SHA-256 only | SHA-256 only |
| Lifetime | 72 h (`INVITE_HOURS`) | 24 h (`RESET_LINK_HOURS`) |
| Use | once (atomic claim); released again if account creation fails | once; older links for the same person are invalidated |
| In URL | fragment (`#token`), never sent to servers or logs | same |
| Revocable | yes, *Invites → Revoke* | expires |

## Sign-in protections

* Per-account lockout on top of Better Auth: 10 wrong passwords → locked 15 minutes (`qc_login_failures`).
  A sign-in refused only because the email is unverified does not count as a wrong password.
* Better Auth rate limits, stored in MongoDB: sign-in 5/min, sign-up 5/hour, reset request 5/hour,
  verification email 5/hour, change password 5/min.
* Google signs in existing accounts only, unless `SELF_SIGNUP=true`. Its identity is linked to a password
  account only when the email is the same and already verified here.
* A password reset ends every session and revokes the person's API keys.
* Every sign-in, failure, lockout, reset request, verification and admin action is recorded
  (`qc_auth_events`, kept 90 days) and shown in *Admin console → Audit log*.

## Endpoints closed on purpose

| Endpoint | Why |
|---|---|
| `/api/auth/admin/*` | admin actions go through the backend (`/api/admin/*`), which checks permissions and audits them |
| `/api/auth/sign-up/*` when `SELF_SIGNUP=false` | invite-only |
| `/api/auth/request-password-reset`, `/reset-password` when mail cannot be sent | nobody waits for a link that cannot arrive |
| `/api/auth/delete-user`, `/change-email` | the email is the key application data is stored under |
| impersonation | not granted to any role |

## Data stores

| Database | Collections | Owner |
|---|---|---|
| `MONGODB_AUTH_DB` | `user`, `session`, `account`, `verification`, `rateLimit`, `passkey` (Better Auth); `qc_invitations`, `qc_password_links`, `qc_login_failures`, `qc_auth_events` | auth-service |
| `MONGODB_DB` | `app_users` mirror and all application data | backend |

The auth service refuses to start if both names are the same.

## Configuration

`auth-service/.env.example` lists every variable. Required: `BETTER_AUTH_SECRET` and
`AUTH_INTERNAL_SECRET` (32+ characters each, `openssl rand -base64 32`; the second has the same value on
the backend), `MONGODB_URI`, `MONGODB_AUTH_DB`, `FRONTEND_URL`. Backend: `AUTH_SERVICE_URL`,
`AUTH_INTERNAL_SECRET`. Frontend build: `AUTH_URL`.

Setup and day-to-day use: SIGN_IN_SETUP_AND_USAGE.md. Roles: USER_ROLES_AND_PERMISSIONS.md.
