# Fresh deployment and data reset

Goal: production starts **empty**, with no old chats, prompts, datasets, results or sample projects,
in databases that are separate from development. The development database (`queryable_chatbot`) is
never touched, deleted or migrated.

## What makes a deployment fresh

| Item | How it is kept out of production |
|---|---|
| Old datasets (SPAN, IBM HR, e-commerce samples) | production uses a new database (`intentbot_prod_app`); import scripts are never run against it; nothing is migrated |
| Sample projects | `SEED_SAMPLE_PROJECTS=false` (default) – the API no longer creates demo projects at startup |
| Old chats, artifacts, feedback, saved questions | live in the old database only |
| Starter questions | generated from the datasets the user can read; with an empty library there are none |
| Hard-coded dataset wording in the UI and agents (SPAN, India, payroll …) | replaced with generic text; classic dashboards appear only when such a dataset exists |
| Browser leftovers | sign-out clears the app's `localStorage` keys (`qc-*`, `queryable-*`), except the theme |
| Old accounts | auth lives in a new database (`intentbot_prod_auth`); the first account is created from an invite link |

Safety net: with `APP_ENV=production` the backend **refuses to start** when `MONGODB_DB` is a
development/test name, `SEED_SAMPLE_PROJECTS` is on, or `AUTH_INTERNAL_SECRET` is shorter than 32
characters (`backend/config.py` `production_problems`).

## Steps (any MongoDB, e.g. a new Atlas cluster or database)

1. **Choose names.** App: `intentbot_prod_app`. Auth: `intentbot_prod_auth`. They must differ.
2. **Create secrets** (do not commit them):
   ```bash
   openssl rand -base64 32   # BETTER_AUTH_SECRET (auth service only)
   openssl rand -base64 32   # AUTH_INTERNAL_SECRET (auth service AND backend, same value)
   ```
3. **Initialise the app database** (only creates indexes; safe to re-run; refuses dev/test names):
   ```bash
   MONGODB_URI=<uri> MONGODB_DB=intentbot_prod_app python -m scripts.init_production
   MONGODB_URI=<uri> MONGODB_DB=intentbot_prod_app python -m scripts.init_production --check
   ```
   `--check` prints the collection counts, which should all be 0.
4. **Start the auth service** with `MONGODB_AUTH_DB=intentbot_prod_auth`, `MONGODB_APP_DB=intentbot_prod_app`,
   `FRONTEND_URL`, both secrets. It creates its indexes on start.
5. **Start the backend** with `APP_ENV=production`, `MONGODB_DB=intentbot_prod_app`,
   `AUTH_SERVICE_URL`, `AUTH_INTERNAL_SECRET`,
   `OPENROUTER_API_KEY`, `FRONTEND_URL`.
6. **Build the frontend** with `BACKEND_URL` and `AUTH_URL`.
7. **First Manager:** on the auth service host
   `node scripts/invite-admin.js --name "Full Name" --email you@company.com`, open the printed link and choose a password.
8. **Verify:** dataset library empty, no conversations, no projects, Admin console → Users shows one admin.

`render.yaml` and `docker-compose.yml` already contain this layout. `scripts/e2e_better_auth.py`
performs steps 3–8 automatically against two throwaway databases and checks every item above.

## Resetting application data later

`scripts/reset_app_data.py` empties the application data of one database but keeps every account:

```bash
MONGODB_DB=intentbot_prod_app python -m scripts.reset_app_data                          # dry run: shows what would go
MONGODB_DB=intentbot_prod_app python -m scripts.reset_app_data --execute --confirm intentbot_prod_app
```

* Removes conversations, artifacts, ratings, saved questions, monitors, usage counters, agent query log,
  projects, catalog metadata, dataset edits/versions and **only datasets uploaded through the app**.
* Keeps users, sessions, API keys, security log and audit log. Collections that were not uploaded through
  the app are listed, never deleted.
* Dry run by default; deleting requires the database name twice; `queryable_chatbot` (development) and
  MongoDB system databases are refused outright.

This is irreversible: take an Atlas snapshot or `mongodump` first.

## Local development keeps working

Development uses the same Better Auth service (`start.ps1` starts it). Only the database names differ:
`start.ps1` uses your development databases, `start-fresh.ps1` uses `intentbot_app` and `intentbot_auth`.
