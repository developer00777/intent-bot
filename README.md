# Intent Bot

An agent-to-agent intent system over proprietary data. Other agents (or people) say what they need; Intent Bot works out the intent, runs a **guarded, read-only** query against the data, and shares only the insight, never the raw dataset, credentials or personal data.

It can be reached three ways, all through the same safety pipeline:

| Channel | Who talks to it | Endpoint |
|---|---|---|
| **A2U** (agent → user) | A person in the web chat | `POST /api/chat` |
| **MCP** (agent uses our tools) | Claude Desktop, Claude Code, any MCP client | `mcp_server/server.py` |
| **A2A** (agent ↔ agent) | A personal agent acting for a user | `/.well-known/agent-card.json`, `POST /a2a` |

**How data leakage is prevented:** every question goes through guardrails (prompt-injection and write-intent checks), API-key auth and project scoping, an allowlist validator (collections, fields, operators, row and time limits), read-only execution, and PII masking before anything leaves the server. Every agent call is logged in **Admin → Agent connections**. Details: [`docs/agent-connections.md`](docs/agent-connections.md) and [`docs/security/`](docs/security/).

> "How many companies are in India?" · "Large payroll prospects in India" · "Show attrition by department"

Answers come back as tables, charts and cards (rendered by **OpenUI**) for people, and as structured JSON / A2A artifacts for agents. API keys stay on the server; the browser never sees them.

---

## Features

- **Natural-language → MongoDB:** `find`, `count`, `distinct` and `aggregate` queries are generated from the live database schema.
- **Safe by design:** every generated query is validated (collections, fields, operators, allowed aggregation stages, time and row limits). Write operations are rejected, and PII is redacted.
- **Smart routing:** Jev (via OpenRouter) decides whether a question needs the database; a LangChain classifier is the fallback.
- **Rich answers:** streamed OpenUI components, with a query inspector that shows the exact query that ran.
- **Built-in tools:** insights dashboard, analytics lab, geo explorer, data catalog, usage stats, and voice input.
- **Projects:** the Data catalog groups datasets into projects (like chats inside a Claude project), with tags, categories, search and tag filters. Admins switch a project **on/off** and can limit it to selected members; the backend enforces both. Pick a project in the chat header and answers use only that project's active, authorised datasets.
- **Safe dataset uploads:** CSV, TSV, TXT, Excel (.xlsx) and JSON / JSON Lines. After the preview choose **Save** or **Use without saving** (queryable at once, deleted automatically after 24 hours unless you press **Keep** in the Data catalog). Every preview shows a data-quality report (empty/sparse columns, duplicates, identical columns, mixed units, broken characters). Text such as `1,000+`, `$1.26B` or `100K–300K` gets a numeric `_num` twin (the lower bound actually written; ambiguous money values stay empty). Rows go to a staging collection and are swapped in only after a complete write.
- **Opportunities:** suggests use cases from value-added fields (international payroll, pre-renewal campaigns, digital capability gaps, multi-site operations, fast growth, enterprise accounts, payments, CX, cloud migration), each with the field and value behind it. Match a customer profile (industry, location, size, revenue, growth) to rank accounts with a drop-out funnel. Missing data is reported as unknown or "needs data", never filled in. Ask "what opportunities are in this data?" in chat for the same, grounded answer; data answers also suggest next steps.
- **Analytics lab:** one lab for every project. Company data opens with a portfolio (opportunity constellation, account galaxy, radial ranking, countries × datasets chord, capability gaps, data health); every dataset has a deep dive (category sunburst, outcome rose, correlation web, distribution ridgelines, time spiral, record swarm). All animated, all computed from MongoDB.
- **Insights studio:** auto-built dashboards for any project or dataset, each chart with a one-line headline: 3D globe, dot matrix, nested circles, bubbles, distribution wave, range capsules, concentration ring, radial top list, capability rings, field-coverage honeycomb, plus animated trend, scatter, flow and comparison. Every chart has a table view and CSV export.
- **Artifacts library:** every chart, map, insight set and query an answer produces is saved. Browse and search them from **Artifacts** in the sidebar (Charts & insights · Maps · Queries), or open the current chat's artifacts from the workspace rail on the right.
- **Admin console:** for `admin` users, a sidebar **Admin console** with workspace KPIs and 14-day activity, user management (add users, change role/plan, disable, reset password, sign out), feedback review, an audit log of admin actions, and service health.
- **Accounts:** login and sign-up, saved conversations, plans with daily limits, and personal API keys (`qc-...`).
- **Feedback:** 👍 / 👎 on every answer, stored with the query and trace ID for debugging.
- **Result workspace:** under each database answer: KPI cards and next-step suggestions computed from the verified result, and a sortable, searchable, paginated results table with CSV export.
- **Five-person sample:** a side sheet that finds five matching people in an external directory (treg), called only from the Cloudflare Worker with the token as a secret, every call recorded for cost tracking. Off until set up: see [`docs/PEOPLE_SAMPLE.md`](docs/PEOPLE_SAMPLE.md).
- **Import mapping:** a drag-and-drop upload with progress, then a column patchbay that maps the file's columns onto the dataset's fields (or leaves them out) before anything is stored.
- **Production basics:** Docker Compose, health probes, request logs, GitHub Actions CI.

- **Agent connections (A2U · MCP · A2A):** besides the chat (agent to user), other agents can use the data as MCP tools (`mcp_server/`) or talk to it as a peer over the A2A protocol (`/.well-known/agent-card.json`, `/a2a`). Every agent call is logged and shown in **Admin → Agent connections**. See [`docs/agent-connections.md`](docs/agent-connections.md).

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript, OpenUI, D3, three.js (`openui_test/`) |
| Backend | Python 3.10, FastAPI, LangChain (`backend/`) |
| LLM | Gemini 2.5 Flash via **OpenRouter** (configurable) |
| Routing | Jev (OpenRouter decisions API) |
| Database | MongoDB 7 |
| Optional | Graphiti + Neo4j knowledge graph, Langfuse tracing, Thesys OpenUI gateway |

## How it works

```text
Browser ──► Next.js (localhost:3000) ──/api/* proxy──► FastAPI (127.0.0.1:8000)
                                                         │
             1. Guardrails      size, prompt-injection and write-intent checks
             2. Jev routing     database question or general chat?
             3. LangChain       generate a MongoDB query from the discovered schema
             4. Validator       allowlist collections / fields / operators
             5. MongoDB         run it read-only, with timeout and row limit
             6. OpenUI          stream the answer as UI components
```

See [`docs/architecture.md`](docs/architecture.md) for the full endpoint list and request flow.

---

## Quick start (local)

### 1. Prerequisites

- **Python 3.10+**
- **Node.js 20+** and npm
- **MongoDB 7** running on `localhost:27017` ([download](https://www.mongodb.com/try/download/community)), or use Docker (below)
- An **OpenRouter API key**: free sign-up at <https://openrouter.ai/keys>

### 2. Clone and configure

```bash
git clone https://github.com/Champ-Deep/Intent-Bot.git
cd Intent-Bot
cp .env.example .env          # Windows PowerShell: copy .env.example .env
```

Open `.env` and set your key; everything else has working defaults:

```dotenv
OPENROUTER_API_KEY=sk-or-v1-...
```

> 🔒 `.env` is git-ignored. Never commit real keys.

### 3. Install the backend

```bash
python -m venv .venv
# Windows:      .\.venv\Scripts\Activate.ps1
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements-dev.txt
```

### 4. Data

There is no built-in data. Each person uploads their own CSV or Excel datacards in the app (drag a file onto the page, or *Data catalog → Upload*) and asks questions about them.

### 5. Run the app

**Terminal 1: sign-in service (Better Auth)**

```bash
cd auth-service
npm install
cp .env.example .env      # set BETTER_AUTH_SECRET and AUTH_INTERNAL_SECRET (openssl rand -base64 32, one each)
node --env-file=.env src/server.js
```

Put the same `AUTH_INTERNAL_SECRET` in the root `.env`, with `AUTH_SERVICE_URL=http://127.0.0.1:4000`.

**Terminal 2: backend**

```bash
uvicorn backend.main:app --reload
```

**Terminal 3: frontend**

```bash
cd openui_test
npm install
npm run dev
```

Open **<http://localhost:3000>** and sign in. With `SELF_SIGNUP=true` in `auth-service/.env` anyone can click **Create account** (they become a User with an empty private workspace); otherwise accounts come from invite links.

> **Windows shortcut:** `powershell -ExecutionPolicy Bypass -File start.ps1` starts MongoDB, the sign-in service, the backend and the frontend, then opens the browser. `start-fresh.ps1` does the same on new empty databases and creates `auth-service\.env` with fresh secrets. If MongoDB will not start, run `scripts\start-mongodb.ps1` once as administrator.

**The first Manager** (full access) is never "whoever registers first". Create it from the server shell:

```bash
cd auth-service
# a one-time invite link (the person chooses their own password)
node --env-file=.env scripts/invite-admin.js --name "Your Name" --email you@company.com
# or promote an account that already exists
node --env-file=.env scripts/bootstrap-manager.js --email you@company.com
```

There are three roles: **User**, **Admin** and **Manager** (full access). Admins and Managers see **Admin console** in the sidebar (people, roles, analytics, audit log). Roles are described in [`docs/USER_ROLES_AND_PERMISSIONS.md`](docs/USER_ROLES_AND_PERMISSIONS.md), sign-in setup (Google, email) in [`docs/SIGN_IN_SETUP_AND_USAGE.md`](docs/SIGN_IN_SETUP_AND_USAGE.md). To fill the Artifacts library from conversations saved before it existed, run `python -m scripts.backfill_artifacts` once (`--dry-run` shows what it would add).

---

## Run with Docker

```bash
cp .env.example .env              # set OPENROUTER_API_KEY
docker compose up --build -d      # MongoDB + backend + frontend
```

MongoDB is published on `127.0.0.1:27017` (set `MONGO_PORT` in `.env` if that port is taken). Then open <http://localhost:3000>. To create the first Manager inside the containers:

```bash
docker compose exec auth node scripts/invite-admin.js --name "Your Name" --email you@company.com
```

For production keep `SELF_SIGNUP=false` unless you want open registration, set up Brevo or `SMTP_*` so "Forgot password?" can email its link, put HTTPS in front (cookies are then `Secure` automatically), and set `MONGODB_READONLY_URI` to a MongoDB user with only the `read` role so model-generated queries cannot write even in theory. See [`docs/security/SECURITY_AUDIT_REPORT.md`](docs/security/SECURITY_AUDIT_REPORT.md).

---

## Deploy (Cloudflare + Render + MongoDB Atlas)

| Part | Where | Config |
|---|---|---|
| Database | MongoDB Atlas (free M0) | connection string → `MONGODB_URI` |
| Backend (FastAPI) | Render (free, Docker) | [`render.yaml`](render.yaml) |
| Frontend (Next.js) | Cloudflare Workers via OpenNext | [`openui_test/wrangler.jsonc`](openui_test/wrangler.jsonc) |

1. **Atlas:** create a free cluster, a database user, and allow network access from `0.0.0.0/0`. No data needs loading: people upload their own datacards.
2. **Render:** Dashboard → New → Blueprint → pick this repo. Fill in `MONGODB_URI`, `OPENROUTER_API_KEY` and `FRONTEND_URL` (the Cloudflare URL from step 3; update it after the first deploy).
3. **Cloudflare:** the GitHub workflow does not deploy automatically; run **Actions → Deploy to Cloudflare → Run workflow** after adding the `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` secrets. Alternatively, with **Git builds**: connect this repo to a Worker named `intent-bot` (the `name` in both `wrangler.jsonc` files must match the Worker name in the dashboard) with Root directory `/`, no build command, and deploy command `npx wrangler deploy`. The root [`wrangler.jsonc`](wrangler.jsonc) builds `openui_test/` with OpenNext and deploys it. The `/api/*` rewrite is fixed at build time, so add a build variable `BACKEND_URL` set to your Render URL (it defaults to `https://intentbot-api.onrender.com`).

   **Or deploy from your machine:**
   ```bash
   cd openui_test
   npx wrangler login
   BACKEND_URL=https://intentbot-api.onrender.com npm run cf:deploy
   ```

The free Render service sleeps after ~15 minutes idle; the first request afterwards takes 30–60 s.

**Book a meeting (Zoom Scheduler):** set `NEXT_PUBLIC_ZOOM_SCHEDULER_URL` to your Zoom Scheduler booking link (for example `https://scheduler.zoom.us/your-name`) as a build variable, or in `openui_test/.env.production` for a deploy from your machine. The sidebar then shows **Book a meeting**, which opens the link in a new tab. It is read at build time and only `https://` zoom.us links are accepted; without it the button stays hidden.

**"The AI service has run out of credits":** general questions use OpenRouter. When the account has no credits left, OpenRouter answers 402 and the chat says so; add credits at openrouter.ai/settings/credits. Data questions need the model too (it writes the query), so they pause as well.

---

## Sample datasets

| Collection | Rows | Source |
|---|---:|---|
| `span_companies` | 500 | Synthetic company / HR-tech spend data (`data/span_companies.csv`) |
| `ibm_hr_employees` | 1,470 | [IBM HR Analytics Attrition (Kaggle)](https://www.kaggle.com/datasets/pavansubhasht/ibm-hr-analytics-attrition-dataset) |
| `customers`, `orders`, `order_items`, `products`, `sales_cleaned` | 50–2,000 each | Kaggle e-commerce sample (`data/kaggle_ecommerce/`) |

**Using your own data:** load any collection into the same database and the chatbot discovers its schema automatically. To restrict what it may query, set `QUERYABLE_COLLECTIONS=coll_a,coll_b` in `.env`.

### Example questions

- How many companies are in India?
- Which country has the highest total HR tech spend?
- Average spend by deployment type
- What is the attrition rate by department?
- Top 5 products by revenue

---

## Configuration

All settings live in `.env` and are documented in [`.env.example`](.env.example). The ones you are most likely to change:

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | — | **Required.** Used for routing, query generation and answers |
| `MONGODB_URI` | `mongodb://localhost:27017` | MongoDB connection |
| `MONGODB_DB` | `queryable_chatbot` | Database name |
| `AGENT_MODEL` / `OPENUI_MODEL` | `google/gemini-2.5-flash` | Any OpenRouter model ID |
| `QUERYABLE_COLLECTIONS` | *(all)* | Allowlist of collections the bot may read |
| `JEV_ENABLED` | `true` | Use Jev for routing (falls back to LangChain) |
| `AUTH_SERVICE_URL` | `http://127.0.0.1:4000` | Where the backend reaches the Better Auth service |
| `AUTH_INTERNAL_SECRET` | — | **Required.** Shared with `auth-service/.env`; 32+ random characters |
| `SELF_SERVICE_PLANS` | `false` | Let users pick their own plan (demo only; otherwise admins assign plans) |
| `CHAT_REQUESTS_PER_MINUTE` | `20` | Chat / ask requests per user per minute (`0` = no limit) |
| `LOGIN_MAX_FAILURES_PER_ACCOUNT` | `10` | Set in `auth-service/.env`: failed sign-ins for one email before it is locked for `LOGIN_LOCKOUT_MINUTES` (15) |
| `MONGODB_READONLY_URI` | — | Read-only MongoDB user for model-generated queries and schema sampling |
| `GRAPHITI_ENABLED` | `false` | Add Graphiti/Neo4j context (needs Neo4j + `pip install graphiti-core neo4j`) |
| `LANGFUSE_*` | — | Optional tracing |

The frontend needs no keys. `openui_test/.env.example` only sets `BACKEND_URL`, which defaults to `http://127.0.0.1:8000`.

---

## API

The interactive docs are at **<http://127.0.0.1:8000/docs>** while the backend runs. Main endpoints:

| Endpoint | Purpose |
|---|---|
| `POST /api/chat` | Streaming chat (AG-UI / SSE), used by the UI |
| `POST /ask` | Simple JSON question → answer |
| `/api/auth/*` | Login, logout, sign-up, current user |
| `/api/threads/*` | Saved conversations |
| `/api/account/*` | Plan, usage, personal API keys |
| `/api/feedback/*` | Answer ratings |
| `/api/artifacts/*` | Saved artifacts (list, search, open, rename, delete) |
| `/api/admin/*` | Admin console: overview, users, audit log (admins only) |
| `/api/insights/overview`, `/api/analytics/lab`, `/api/geo/*`, `/api/catalog` | Dashboard tools |
| `/api/projects/*`, `/api/catalog-meta/{name}` | Projects: list, create, on/off, access, datasets, tags (admin writes) |
| `/api/dashboard?project=&collection=` | Auto-built charts for a project or dataset |
| `/api/opportunities`, `/api/opportunities/match` | Use cases with evidence; customer-profile matching |
| `/api/livez`, `/api/readyz`, `/api/health` | Health probes (public, no configuration details) |
| `/api/health/details` | Provider and integration status (signed-in users) |

You can call the API with a personal key from **Settings → API keys**:

```bash
curl http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer qc-..." \
  -H "Content-Type: application/json" \
  -d '{"question": "How many companies are in India?"}'
```

---

## Testing

```bash
python -m pytest                  # backend tests, need MongoDB running
cd openui_test
npm run typecheck && npm run lint # frontend
npm run test:unit                 # Worker (people sample), criteria and mapping rules
```

The tests use a separate `queryable_chatbot_test` database and mock every LLM call, so they need **no API key** and never touch your data. Tests marked `live` (real OpenRouter calls) are skipped by default; run them with `python -m pytest -m live`.

`python evaluate_golden_set.py` runs a small golden-question set against the real model and writes `evaluation_results.json`.

GitHub Actions (`.github/workflows/ci.yml`) runs the backend tests, the frontend typecheck, lint and build, a security scan, and both Docker image builds on every push. The Cloudflare deploy workflow is manual only.

---

## Project structure

```text
Intent-Bot/
├── backend/                 FastAPI app (incl. agent API and A2A endpoint)
│   ├── main.py              app entry point and routes
│   ├── chat_service.py      /api/chat streaming flow
│   ├── langchain_agent.py   routing + query generation
│   ├── jev_router.py        Jev routing
│   ├── schema_discovery.py  reads collection schemas
│   ├── validator.py         query safety checks
│   ├── database_tool.py     runs validated queries
│   ├── guardrails.py        input checks, PII redaction
│   ├── openui_engine.py     OpenUI answer generation
│   ├── auth.py, account.py, threads.py, feedback.py
│   ├── artifacts.py         saved charts/maps/queries (Artifacts library)
│   ├── admin.py             admin console API
│   ├── insights.py, analytics.py, geo.py
│   ├── projects.py          projects, on/off, access control, tags
│   ├── profiling.py         field roles + one record per account
│   ├── dashboard.py         auto-built project/dataset charts
│   ├── opportunities.py     use cases, evidence, customer-profile matching
│   └── openui/              OpenUI component library + system prompt
├── openui_test/             Next.js frontend
│   ├── src/app/             pages (chat, login, signup)
│   ├── src/components/      chat UI, charts, tools, globe
│   └── scripts/             OpenUI validator (also used by the backend)
├── mcp_server/              MCP server exposing the data tools to other agents
├── auth-service/            Better Auth sign-in service (Node): accounts, sessions, roles, invites
├── scripts/                 data importers, production setup, security probes, benchmarks
├── tests/                   pytest suite
├── data/                    sample CSV datasets
├── docs/architecture.md
├── Dockerfile, docker-compose.yml
├── requirements.txt, requirements-dev.txt
├── start.ps1                Windows one-command launcher
└── .env.example
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "MongoDB is not reachable" | Start MongoDB (`net start MongoDB` on Windows, or `docker compose up -d mongo`) |
| Answer says "Check OPENROUTER_API_KEY", or `/api/readyz` returns 503 | Set `OPENROUTER_API_KEY` in `.env` and restart the backend |
| The bot says there is no data | Run the three `scripts.import_*` commands |
| Frontend shows network errors | Make sure the backend is running on `127.0.0.1:8000` |
| Port 27017 already in use (Docker) | Set `MONGO_PORT=27018` in `.env` |

## Production setup (invite-only accounts, fresh data)

Every environment uses the Better Auth service in `auth-service/` (email + password sign-in with
emailed password reset, optional Google or Microsoft sign-in, invite links, three roles: User, Admin
and Manager). Production starts on new, empty databases. Start here:

* `docs/FRESH_DEPLOYMENT_AND_DATA_RESET.md` – step by step, plus `scripts/init_production.py` and `scripts/reset_app_data.py`
* `docs/BETTER_AUTH_DESIGN.md`, `docs/USER_ROLES_AND_PERMISSIONS.md`, `docs/SECURITY_REVIEW.md`
* `docs/PRODUCTION_DEPLOYMENT_CHECKLIST.md`, `docs/TESTING_REPORT.md`

Try the whole flow locally (MongoDB on localhost; uses two throwaway databases and drops them afterwards):

```bash
python -m scripts.e2e_better_auth --admin-email you@company.com
```
