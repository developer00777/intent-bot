# Architecture

One application, one conversation flow, one backend, one sign-in service.

```text
Browser
  │  http://localhost:3000   (Next.js 16, openui_test/)
  │
  ├── /login /signup /forgot-password /verify-email /reset-password /invite
  │                          sign-in pages; they call /api/auth/* (Better Auth)
  │
  └── / ─────────────────── OpenUI AgentInterface inside the cinematic shell
        │                    • componentLibrary = openuiChatLibrary (official)
        │                    • llm     = fetchLLM(/api/chat, agUIAdapter)
        │                    • storage = restStorage(/api/threads)
        │                    • artifactRenderers = query inspector, routing card
        │                    • VoiceDock (Web Speech API) → useThread().processMessage
        │
        │   /api/auth/* ──► auth-service  http://127.0.0.1:4000  (Better Auth on MongoDB, auth-service/)
        │   /api/*      ──► FastAPI       (Next.js rewrites — the browser only talks to one origin)
        ▼
FastAPI  http://127.0.0.1:8000   (backend/)
  ├── /api/session       who is signed in + role + permissions  (backend/auth.py → auth-service /internal/session)
  ├── /api/admin/*       people, roles, invites, audit log, analytics  (backend/admin.py, admin_analytics.py)
  ├── /api/threads/*     per-user conversations   (backend/threads.py)
  ├── /api/chat          AG-UI SSE stream         (backend/chat_service.py)
  ├── /api/models        model allowlist
  ├── /api/metrics       p50/p95 latency, tokens, cost
  ├── /api/insights/overview  KPI tiles, chart panels, maps, headline insights
  ├── /api/analytics/lab      Sankey, network, chord, treemap, heatmap, regression, Pareto, forecast
  ├── /api/geo/datasets · /api/geo/explore   Geo explorer (read-only $group)
  ├── /api/catalog       collections, fields, PII-masked samples
  ├── /api/feedback/*    thumbs up/down per answer    (backend/feedback.py)
  ├── /api/health        public status (no secrets)
  ├── /api/livez · /api/readyz   liveness / readiness probes
  └── /ask               legacy plain-text answer (login required)

/api/chat request flow
  1. Guardrails ─────────── size, control chars, prompt-injection, write intent   (guardrails.py)
  2. Jev routing ────────── OpenRouter decisions API with the collection summary  (jev_router.py)
       └─ confidence < JEV_MIN_CONFIDENCE or error → LangChain classifier          (langchain_agent.is_database_question)
  3a. database_query
       ├─ LangChain query generation from the discovered schema                   (langchain_agent.generate_database_query)
       ├─ query_mongodb tool → allowlist validator → read-only MongoDB             (langchain_tools.py, validator.py, database_tool.py)
       │     maxTimeMS, row cap, PII masking, internal collections hidden
       ├─ one repair attempt with the real validator/DB error
       └─ count / empty results → deterministic OpenUI (no extra LLM call)
  3b. general_chat / browser_task
       └─ optional Graphiti/Neo4j context (GRAPHITI_ENABLED)                       (graphiti_context.py)
  4. OpenUI generation ──── OpenRouter (default) or Thesys OpenUI Gateway          (openui_engine.stream_openui)
       system prompt = openuiChatLibrary.prompt(...) generated from the frontend library
  5. Validation
       ├─ line sanitizer while streaming (unknown components, non-https URLs, HTML)
       ├─ official parser (@openuidev/lang-core createParser) in a Node sidecar  (openui_validator.py)
       ├─ grounding check: numbers must come from the MongoDB result
       ├─ one repair pass with the parser errors (Autofix-style)
       └─ still invalid → deterministic OpenUI view of the verified rows
  5b. Analysis ─────────── geo_map + data_insights tool calls, no LLM call         (geo.py, insights.py)
       ├─ countries/cities in the MongoDB rows (or named in the question/answer)
       │     → ISO ids + values → world map card in the chat (analysis-renderers.tsx)
       └─ grouped rows → leader share, concentration, spread, skew, trend, peak
  6. Streaming ─────────── AG-UI events: RUN_STARTED, TOOL_CALL_*, TEXT_MESSAGE_*, RUN_FINISHED
  7. Persistence ───────── thread messages saved per user in MongoDB (chat_threads)
  8. Observability ─────── trace per request → logs/requests.jsonl, /api/metrics, Langfuse (optional)
```

## Where each existing component lives

| Component | File(s) | Role in the flow |
|---|---|---|
| FastAPI | `backend/main.py` | Single backend; chat, threads, data, admin, metrics |
| Better Auth | `auth-service/src/auth.js`, `server.js`, `backend/better_auth.py` | Accounts, passwords, sessions, Google sign-in, invites; the backend verifies each session with it |
| Permissions | `backend/permissions.py` | Five roles, `resource:action` permissions, per-user overrides; every route declares what it needs |
| Jev | `backend/jev_router.py` | Primary router (now schema-aware, with timeout) |
| LangChain | `backend/langchain_agent.py`, `langchain_tools.py` | Fallback router, query generation, `query_mongodb` tool |
| Query validation | `backend/validator.py` | Allowlist of operations, stages, operators, collections, fields |
| MongoDB | `backend/db.py`, `backend/database_tool.py`, `backend/schema_discovery.py` | Shared client, read-only execution, schema cache |
| OpenRouter | `backend/openui_engine.py`, `langchain_agent.py` | All LLM calls |
| OpenUI | `openui_test/src/components/cloud-chat.tsx`, `backend/openui_engine.py`, `backend/openui_validator.py` | Rendering, generation, validation |
| Graphiti/Neo4j | `backend/graphiti_service.py`, `backend/graphiti_context.py` | Optional context (disabled by default) |
| Geo & insights | `backend/geo.py`, `backend/insights.py`, `openui_test/src/components/world-map.tsx`, `analysis-renderers.tsx`, `tools/*` | Map + insight cards in chat; Insights, Data catalog, Data explorer, Analytics lab, Search pages (sidebar routes in `app-sidebar.tsx`) |
| Analytics lab | `backend/analytics.py`, `openui_test/src/components/lab/*`, `tools/analytics-lab-page.tsx`, `app/lab.css` | Animated relationship views and statistics in a single-green theme; one click focuses every chart on a country, industry, tool or deployment |
| Evaluation | `evaluate_golden_set.py`, `scripts/live_chat_probe.py`, `scripts/benchmark_openui_models.py` | Golden Set, pass@1/pass^3, live probes |

## Removed duplication

* The Next.js API routes that called Thesys directly with `THESYS_API_KEY`
  (`/api/chat`, `/api/frontend-token`, `/api/queryable`) were moved to
  `openui_test/legacy/` (excluded from the build). FastAPI is the only backend.
* OpenUI Cloud thread storage (shared `DEMO_USER_ID`) was replaced by per-user
  storage in MongoDB through OpenUI's `restStorage` adapter.
* FastAPI `/` redirects to the Next.js app. The old HTML chat (`backend/static/`) was removed.

## Data intelligence layer (hybrid lanes, provenance, insights)

```text
/api/chat
  route (Jev / LangChain)  ->  lane_planner.plan()          backend/lane_planner.py
     internal  -> database_answer (validated MongoDB query)
                    value_check: filter values must exist in the data      backend/value_check.py
                      ("wheat" -> "Wheat" fixed; a value that matches nothing is explained, never answered as 0)
                    provenance: dataset, version, file, sheet, columns,     backend/provenance.py
                      filters, calculation, trust = verified
     external  -> web_research.research()                    backend/web_research.py
                    search (tavily | brave | openrouter | duckduckgo) -> SSRF-safe page reads
                    -> LLM synthesis -> guardrail: every finding cites a source and every
                       number must appear in a cited source, else it is dropped
                    -> "web_research" tool card, trust = external
     hybrid    -> internal answer first, then the external card (separate sections)
```

| Feature | Backend | Frontend |
|---|---|---|
| Lane planner (internal / external / hybrid) | `lane_planner.py`, `chat_service.py` | routing chip shows the lane (`query-inspector.tsx`) |
| External research with citations | `web_research.py`, `POST /api/research`, `GET /api/research/status` | `research-card.tsx` |
| Provenance / trust labels | `provenance.py` (in the `query_mongodb` result) | Sources panel in the query inspector |
| Filter-value check | `value_check.py` | value fixes in the tool result |
| Dataset versions, duplicate imports | `data_catalog.py` (`app_dataset_versions`, `GET /api/catalog/{name}/versions`, `allow_duplicate`) | "Import anyway" in uploads |
| Automated insights (any dataset) | `auto_insights.py`, `GET /api/insights/auto` | `tools/auto-insights-page.tsx` |
| KPI monitors and alerts | `monitors.py` (`/api/monitors`, background loop) | `tools/monitors-page.tsx` |
| Dataset-generated starter questions | `suggestions.py` (`/api/suggestions`) | Chat welcome screen |

Nothing in these modules names a dataset or column: they read the discovered
schema, so any uploaded CSV/Excel/JSON dataset works without code changes
(`tests/test_any_dataset.py` uploads an unseen dataset and checks every path).

## Sign-in, roles and audit

```text
Browser ── cookie ──► Next.js ── /api/auth/* ──► auth-service (Better Auth)  ──► MongoDB <auth db>
                              └─ /api/*      ──► FastAPI
                                                   1. cookie → auth-service /internal/session (shared secret, 10 s cache)
                                                   2. role + overrides → effective permissions   backend/permissions.py
                                                   3. route dependency  permissions.require("datasets:create")
                                                   4. audit.record(...)                          backend/audit.py → audit_log
```

| Concern | Where | Notes |
|---|---|---|
| Authentication | `auth-service/` | Email + password, email verification, forgot/reset password, Google / Microsoft, optional passkeys. No two-step verification. See BETTER_AUTH_DESIGN.md |
| Authorization | `backend/permissions.py` | Viewer < Analyst < Data Manager < Admin < Super Admin. Checked on the server for every route; the interface only hides controls. See USER_ROLES_AND_PERMISSIONS.md |
| First Manager | `auth-service/scripts/invite-admin.js`, `bootstrap-manager.js` | Server shell only; registering first gives nothing |
| Admin console | `backend/admin.py`, `openui_test/src/components/tools/admin-page.tsx`, `admin-insights.tsx` | People, roles matrix, invites, sessions, permission overrides, audit log, analytics, system status |
| Audit log | `backend/audit.py` (`audit_log`, kept 400 days) + auth-service `qc_auth_events` (90 days) | Who did what to what, outcome (success / failure / denied), IP; filter, paginate, export CSV |
| Admin analytics | `backend/admin_analytics.py` (`GET /api/admin/analytics`, `/export`) | Computed from stored events (`app_query_events`, threads, audit log); empty states when there is no data, never invented numbers |

## Data card processing

```text
POST /api/catalog/upload
  store original ── GridFS bucket app_dataset_files (byte-for-byte, SHA-256, stored once per content)
  job           ── app_import_jobs: uploaded → validating → processing → extracting → standardizing → saving → completed | failed
     validating     format from the file's bytes, not its name      backend/data_pipeline.py detect_format
     processing     read CSV / TSV / TXT / XLSX / XLSM / JSON / JSON Lines
     extracting     find the header row and the table
     standardizing  clean column names, typed values
     saving         write the dataset collection + a version record (file, sheet, rows, who)
```

| Feature | Backend | Frontend |
|---|---|---|
| Originals kept unchanged | `data_pipeline.store_original`, `GET /api/catalog/{name}/original[?version=N]` | "Download original" in the dataset card |
| Original vs standardized | `GET /api/catalog/{name}/compare` (PII masked on both sides) | "Original vs standardized" in the dataset card |
| Import history, failure stage, retry | `GET /api/catalog/jobs`, `POST /api/catalog/jobs/{id}/retry` | "Imports" on a card and "Recent imports" in the catalog (`tools/data-file-panel.tsx`) |
| Duplicates | same SHA-256 → refused unless `allow_duplicate` | "Import anyway" |
| Unsupported files | PDF, images, `.xls`, Word and ZIP are refused with the reason; no OCR is claimed | error message from the server |

Not in this repository: a Zoom Scheduler integration and a contact-sampling feature. Neither exists in
the code, so none was added or simulated.
