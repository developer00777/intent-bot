# Production deployment checklist

Tick each item at go-live. Items marked ⏸ belong to the deferred GitHub / Cloudflare part.

## Before

- [ ] Branch `feature/production-readiness` reviewed and merged (⏸ push / PR)
- [ ] All checks green: backend `pytest`, `auth-service` `npm test`, frontend `typecheck`, `lint`, `build`
- [ ] New MongoDB databases chosen: app `intentbot_prod_app`, auth `intentbot_prod_auth` (never `queryable_chatbot`)
- [ ] MongoDB user for the app (readWrite on the app DB), auth (readWrite on the auth DB), optional read-only user
- [ ] Atlas network access restricted to the hosting provider
- [ ] Secrets generated and stored only in the host's secret store: `BETTER_AUTH_SECRET`, `AUTH_INTERNAL_SECRET`,
      `OPENROUTER_API_KEY`, optional `MCP_HTTP_TOKEN`, optional SSO client secrets
- [ ] `git ls-files` shows no `.env` file

## Configuration

- [ ] Backend: `APP_ENV=production`, `AUTH_SERVICE_URL`, `AUTH_INTERNAL_SECRET`,
      `MONGODB_URI`, `MONGODB_DB=intentbot_prod_app`, `FRONTEND_URL` (https), `SEED_SAMPLE_PROJECTS=false`
- [ ] Auth service: `SELF_SIGNUP` decided, working `BREVO_API_KEY` + `MAIL_FROM` (or `SMTP_*` where SMTP is allowed) for "Forgot password?"; `EMAIL_VERIFICATION` off unless wanted; first Manager
      created with `scripts/invite-admin.js` (never by registering first)
- [ ] Auth service: `MONGODB_URI`, `MONGODB_AUTH_DB=intentbot_prod_auth`, `MONGODB_APP_DB=intentbot_prod_app`,
      `FRONTEND_URL` (https), both secrets
- [ ] Frontend build: `BACKEND_URL`, `AUTH_URL` (⏸ Cloudflare build variables)
- [ ] Optional SSO: redirect URIs `<FRONTEND_URL>/api/auth/callback/google` and `/microsoft` registered;
      `MICROSOFT_TENANT_ID` set to your tenant

## Deploy

- [ ] `python -m scripts.init_production` then `--check` (all counts 0)
- [ ] Auth service `/healthz` = 200; backend `/api/livez` = 200 and starts without "Unsafe production settings"
- [ ] Frontend deployed (⏸ Cloudflare)
- [ ] `node scripts/invite-admin.js --name "<admin name>"` on the auth host; link opened over a private channel

## Verify (same checks as `scripts/e2e_better_auth.py`)

- [ ] `/` redirects to `/login` when signed out; `/api/auth/sign-up/email` = 404
- [ ] Admin accepts invite with own email, lands in the app; invite link cannot be reused
- [ ] Dataset library, conversations, projects, starter questions all empty
- [ ] Upload a small CSV; ask one question; answer and numbers correct
- [ ] Invite a test analyst: cannot see the admin's upload, cannot open Admin console (403)
- [ ] Password link works and signs the person out everywhere; sign-out works
- [ ] Remove the test analyst (disable) and the test dataset

## After

- [ ] Backups enabled (Atlas snapshots) and a restore tested
- [ ] Logs / health monitored; `qc_auth_events` and `audit_log` reviewed weekly
- [ ] Rotate `AUTH_INTERNAL_SECRET` and `BETTER_AUTH_SECRET` if ever exposed (rotating the latter signs everyone out)
