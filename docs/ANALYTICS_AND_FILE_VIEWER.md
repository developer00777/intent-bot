# Product analytics (PostHog), sidebar and file viewer

Branch `feature/enterprise-rbac-upgrade`. Not deployed.

## 1. Sidebar

| Before | Now | Why |
|---|---|---|
| Tools: Data explorer, Analytics lab, Insights studio, Automated insights, KPI monitors, Opportunities, Geo explorer | **Data**: My datasets / Data catalog, Data explorer. **Analytics**: Insights, Analytics lab | Seven tool entries become four, grouped by job |
| Insights studio, Automated insights, KPI monitors, Geo explorer (four items) | **Insights** with tabs Overview, Automated insights, KPI monitors, Maps | Same "pick a dataset, see what it says" flow |
| Opportunities page | Removed from the sidebar | Asking "what opportunities are in this data?" in chat still answers, with the evidence |
| Prompt library | Removed completely (page, API and permission) | The chat's welcome screen still suggests questions built from each dataset's columns (`GET /api/suggestions`) |
| My workspace section | Removed (its items moved to Data and Chat) | |

Removed: the Prompt library (its `/api/saved-questions` API and the `saved_questions:manage` permission; old records stay in `app_saved_questions`, hidden from chat) and the Opportunities page. The opportunities engine itself stays: chat, dashboards, the analytics lab and the agent API use it. The old route keys `auto-insights`, `monitors` and `geo` still exist and open the matching Insights tab. Pages were never in the URL, so no bookmarks existed to break. The admin section is unchanged.

Files: `components/app-sidebar.tsx`, `components/tools/insights-hub.tsx` (new), `components/cloud-chat.tsx`, `app/tools.css`.

## 2. File viewer and processing

### What was wrong
CSV/TXT files were split with `csv.Sniffer`. When it failed (uneven rows, a title line above the header, a tab file with short rows) it fell back to commas, so every row became **one cell**: the "one long line" users saw.

### Fix
* `detect_delimiter` tries comma, semicolon, tab and pipe on the first 200 lines and picks the one that splits the most lines into columns (quotes respected). A `.tsv` file is always tab.
* Title lines above the header (one filled cell while the table is 3+ columns wide) are skipped and reported.
* Every import now has a **processing report** (stored on the dataset): rows, columns, sheets, missing values, duplicate rows, detected types, every transformation made, and warnings. Only counted numbers; nothing estimated.

### Full-screen viewer
`GET /api/catalog/{name}/view?sheet=&page=&size=&sort=&desc=&q=` returns the **original file** as a grid, one page at a time (`backend/file_view.py`).

* Workbooks: every sheet (tabs), cells in their original rows and columns, number formats (dates, %, currency, thousands), formulas next to their results, merged cells, column widths, row heights, bold / italic / colours / alignment / wrap.
* CSV/TSV/TXT/JSON: one grid, header detected.
* Sort (numbers sort as numbers), search, page sizes 50–500; the header stays on top.
* Personal data masked exactly as in answers.
* Access: same rules as the dataset. A reader who may not download the original sees only the sheet that was imported.

Opened from **Open file** on the dataset card (Data catalog) and on the "is ready" card after an upload. UI: `components/file-viewer.tsx`, `app/file-viewer.css`. Full screen, zoom, column resize (mouse or arrow keys), sticky column letters and header row, keyboard and screen-reader labels.

PDF and images (`components/document-preview.tsx`): dropping one on the app opens a **preview only**, straight from the browser. It is not uploaded and cannot be queried. PDFs use the browser's PDF viewer (pages, zoom, search); images have fit-to-screen and zoom. Other file types get a message saying what is accepted.

### Three representations
1. **Original**: the uploaded bytes in GridFS, unchanged, downloadable (as before).
2. **Processed view**: `/view`, parsed from the original on demand.
3. **Standardized dataset**: the MongoDB collection the chatbot queries.

"Original vs standardized" on the dataset card compares 2 and 3.

### Format support

| Format | Upload and query | Viewer |
|---|---|---|
| CSV, TSV, TXT (delimited) | Yes | Yes |
| XLSX, XLSM | Yes (one sheet per dataset) | Yes, all sheets |
| JSON, JSONL, NDJSON | Yes | Yes |
| PDF, PNG, JPEG, GIF, WebP | No (refused with a message) | Local preview only |
| Old .xls, ZIP, other binary | No (refused with a message) | No |

### Known limits
* Workbooks over 3 MB are read in streaming mode: no merged cells, widths or heights.
* Theme / indexed colours, charts, images, comments, conditional formatting and frozen panes are not shown.
* Formulas show their last saved result; a workbook saved without results shows the formula.
* No OCR.
* Only ISO dates (2024-01-31) become dates in the standardized dataset; other date formats stay text.

## 3. PostHog

Off until a key is set. Nothing is sent from local builds or tests.

### Setup
1. Create two PostHog projects, **test** and **production** (US or EU cloud).
2. Frontend build (Cloudflare build variables or `.env.local`):
   * `NEXT_PUBLIC_POSTHOG_KEY`: the project token (`phc_...`). It is public by design.
   * `NEXT_PUBLIC_POSTHOG_ENV`: `test` or `production`.
   * optional `NEXT_PUBLIC_POSTHOG_UI_HOST`: `https://eu.posthog.com` for EU.
   * optional `NEXT_PUBLIC_POSTHOG_REPLAY=true`: session replay (all text and inputs masked).
3. Worker / Node server: `POSTHOG_HOST`: `https://us.i.posthog.com` or `https://eu.i.posthog.com`.
4. Backend (Render, intentbot-api): `POSTHOG_PROJECT_KEY` (same token), `POSTHOG_HOST`, `POSTHOG_ENV`.

Never use a PostHog **personal API key** (`phx_...`) in any of these.

### How events travel
The browser sends events to this site's own `/ingest/*` relay (`analytics-proxy.mjs`, used by the Cloudflare Worker and by `src/app/ingest/[...path]/route.ts`). The relay forwards them to PostHog **without cookies or authorization headers**. The Content-Security-Policy still allows only this origin. The backend posts its own events directly.

### Events

| Event | Where | Properties |
|---|---|---|
| `login_page_viewed` | sign-in page | `mode`, `expired` |
| `login_success` | after the app loads signed in | `method` (password, sso, passkey, signup, invite, email_link) |
| `login_failed` | sign-in page, SSO error page | `method`, `reason`, `status`, `provider` |
| `logout` | sign out | none |
| `signup_success` | sign-up | `verification_required` |
| `password_reset_requested` / `password_reset_completed` | forgot / reset pages | `link` (email or admin) |
| `email_verification_sent` / `_success` / `_failed` | sign-in, verify page | `resend`, `signed_in`, `reason` |
| `chatbot_opened` | returning to the chat view | none |
| `chatbot_question_sent` | each question | `source` |
| `chatbot_response_received` | stream finished | `duration_ms` |
| `chatbot_error` | network, HTTP or run error | `error_kind`, `status`, `duration_ms` |
| `file_upload_started` / `_success` / `_failed` | upload and batch upload | `format`, `size_kb`, `rows`, `mode`, `temporary`, `batch`, `status`, `duration_ms` |
| `file_processing_started` / `_completed` / `_failed` | backend import job | `format`, `size_kb`, `rows`, `columns`, `sheets`, `missing_values`, `duplicate_rows`, `stage`, `error_code`, `http_status`, `duration_ms`, `attempt` |
| `file_preview_opened` | file viewer, PDF/image preview | `format`, `sheets`, `rows`, `mode` |
| `file_downloaded` | viewer download | `format`, `source` |
| `page_opened` | every page change | `page` (data_catalog, insights, analytics_lab, ...), `tab` |

`otp_*` events from the brief do not exist: the app has no one-time-code sign-in. The email-verification and password-reset events cover those flows.

Every event also carries `environment` and `app`.

### Privacy controls (enforced in `lib/analytics.ts` and `backend/product_analytics.py`)
* Only the events above can be sent. Property names that look like personal or content data (email, password, code, token, key, question, prompt, answer, message, text, query, file name, name, phone, address, session) are dropped, and only flat values are kept.
* People are identified by a SHA-256 hash of their account id, with their role. No name or email is sent. Person profiles only for signed-in people.
* Query strings and fragments are removed from every URL (reset and invite tokens live there).
* No autocapture, no automatic pageviews, no surveys, no exception capture. "Do Not Track" is respected.
* Session replay is off unless enabled; when on, all inputs and text are masked.
* Settings → General → **Usage analytics** lets each person switch it off (stored in that browser).

### Dashboards to create in PostHog
Use PostHog's built-in insights, no custom code:
1. **Active users**: Trends, unique users, any event, daily and weekly.
2. **Sign-in health**: Trends, `login_success` vs `login_failed` broken down by `method` / `reason`.
3. **Chatbot usage**: Trends, `chatbot_question_sent` total and per user; `chatbot_response_received` average `duration_ms`; `chatbot_error` by `error_kind`.
4. **Questions per user**: Trends, `chatbot_question_sent`, math "average per user".
5. **File pipeline**: Trends, `file_processing_completed` vs `file_processing_failed`, failures by `stage` and `error_code`.
6. **Most used features**: Trends, `page_opened` broken down by `page` and `tab`.
7. **Funnel**: `login_success` → `file_upload_success` → `chatbot_question_sent` → `chatbot_response_received`.
8. **Errors and speed**: `chatbot_error` count, p95 `duration_ms` of responses and file processing.

## 4. Tests run

* `tests/test_file_view.py` (new, 32 tests): delimiters (uneven, title line, tab, decimal comma, quoted separators, pipe, `.tsv`), quoted commas, long text, missing values, report counts, CSV/TSV/JSON grids, 2,500-row paging, numeric sort and search, a multi-sheet workbook with dates, currency, %, formulas, merged cells, widths, heights and styles, personal-data masking, original bytes unchanged, access rules, refused files (corrupt xlsx, PDF, PNG, .xls, .docx, empty), over-limit and near-limit files, server events without names or contents.
* Whole backend suite, auth-service suite, frontend type check, lint and production build.
* Not done: a real-browser click-through with screenshots (no browser automation is installed here). Check the viewer by hand before deploying.

## 5. Deploy and roll back

Deploy only when approved. Order: backend (Render, intentbot-api) first, because the viewer needs `/view`, then the frontend (Cloudflare). Analytics stays off until the keys above are set.

Rollback: redeploy the previous commit of each service. No database migration was made. New datasets gain a `report` field, which older code ignores.
