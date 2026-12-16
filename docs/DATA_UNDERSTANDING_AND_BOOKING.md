# Data understanding, accurate answers and in-chat booking (2026-12-16)

## Root cause: why uploads were not understood

`backend/data_catalog._extract_table` assumed **one table per sheet whose header is the first
non-title row**. The HR export `hr_software_counts_20261203.csv` breaks every part of that:

| What the file has | What the old importer did |
|---|---|
| Row 1: generated names (`hr_hrms_software_users, column_2, column_3, …`) | Used them as the headers |
| Row 2: the real header (`Tech Installed, Companies, Contacts, …`) | Stored it as a data record, so every count column became text |
| Five independent tables side by side (software, industry, country, employee size, revenue), separated by empty columns | Merged them into one 556-row collection |
| Short tables (8–10 rows) next to a 555-row table | Padding rows became half-empty "records" |
| Helper columns `column_2_num … employee_size_breakdown_num` from an earlier export | Imported as more columns that repeat or misread others |

The query planner then saw fields called `column_2`, `industry_breakdown`, … with text values,
so "which country has the most companies" had no correct answer.

## What changed

* **`backend/table_structure.py` (new)**: reads the layout from cell evidence only (no column
  names hard-coded): generated header rows, side-by-side tables (empty-column separators),
  stacked tables (empty-row separators, optional one-cell title), repeated header rows inside the
  data, two-row headers (group label over sub-labels or years), helper twin columns, separator vs
  padding rows. A plain single table returns `None` and takes the unchanged old path.
* **`backend/data_catalog.py`**: every upload becomes **one structured dataset**. A sheet with
  several tables is combined into one table with the fields `table` (e.g. "Country breakdown"),
  `breakdown` (the label's original header, e.g. "Country"), `category` (e.g. "United States"),
  `category_number` (the number written in a label, lower bound: "51–200 Employees" → 51,
  "Over $5 Billion" → 5e9; only when some label holds one) and the measures under their
  standardized names (`companies`, `contacts`). The HR file becomes `hr_software_counts`
  with 591 records (555 + 10 + 10 + 8 + 8). Tables are never added together; `section=<id>`
  still imports one table alone. Preview returns the combined columns and rows, plus `sections`
  (each table as found: title, column range, header row, columns with original header and column
  letter, first rows with file row numbers) and `layout` (every skipped row/column and why). The
  dataset stores `tables` (title, breakdown, range, header row, rows) and `shape` (`summary`,
  partitioned by `table`); each record keeps its file row number and its table's column range.
* **Query planning (`backend/langchain_agent.py`)**: the planner is told the dataset holds separate
  summary tables: always `$match` one `table` before ranking or summing, match product names with a
  case-insensitive regex, never list company names from summary counts.
* **Charts (`drop_record_ids`)**: internal MongoDB record ids are removed from plain aggregation
  results, so charts are labelled by the real column instead of "6b2284f8…".
* **`backend/query_repair.py`**: a `find` that carries `$sort/$limit` stages is run as an
  aggregation (the stages used to be ignored, returning every row unsorted).
* **Answers (`backend/chat_service.py`)**: "which companies use X?" over a summary table adds a
  stated limitation (names are not in the data; the matching counts are shown).
* **Provenance (`backend/provenance.py`)**: each answer's source names the file, sheet, table and
  its column range.
* **Five-person sample**: the button now appears only when the person asks for a sample; for
  summary-only data the card explains why no sample can be drawn.
* **Upload UI**: a multi-table file shows a switch on the Preview step: "N tables found in the
  file" (layout notes, per-table columns with original header, type and column letter, first rows
  with file row numbers, quality) and "Structured result (one dataset)". The usual profile,
  mapping and validation steps then apply to the one dataset.

## Verified results (executed)

* `tests/test_table_structure.py` (11), `tests/test_meeting_booking.py` (12), new
  `test_query_repair` case; full backend suite green; frontend `tsc`, `eslint` and 54 unit tests
  green.
* Real file, real query planner (OpenRouter, local scratch database), compared with direct
  calculation from the CSV: one dataset of 591 records from 5 tables (555 / 10 / 10 / 8 / 8) and

| Question | Chatbot answer | Direct calculation |
|---|---|---|
| Which annual revenue segment has the most companies? | $1M–$10M, 131,079 | same |
| Which HR software has the most companies? | Indeed for Employers, 55,772 | same |
| Which industry has the highest adoption? | Professional & Business Services, 144,186 | same |
| Which country has the most companies? | United States, 340,804 | same |
| Which employee-size segment has the most companies? | 51–200 Employees, 144,186 | same |
| Which companies use Workday? | 16 Workday products with counts + "names are not available" | same 16 rows |

The real CSV stays out of git (`.gitignore`); its test skips when the file is absent.

## In-chat meeting booking (`backend/meeting_booking.py`, `booking-card.tsx`)

Opens only for an explicit request (book/schedule a meeting or call, a demo, talk to the team).
Slots = working hours − bookings made here − the host's real upcoming Zoom meetings; no slots
when Zoom cannot be read. A unique index on the slot prevents double booking; the slot is
rechecked right before reserving; a booking is confirmed only after Zoom returns 201 with a join
link (otherwise the reservation is released). Cancel deletes the Zoom meeting; reschedule moves
it; `GET /api/bookings/{id}/ics` gives a calendar event. Work e-mail required (configurable).

**Before it works live** (tests use a fake Zoom): the Zoom app variables are already set on Render
(`ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`, `ZOOM_REDIRECT_URI`). A manager connects the team Zoom
account once under **Admin > Team Zoom account** (the role is recorded at connection; an older
connection must be made again), or `BOOKING_HOST_USERNAME` names the host. Set `BOOKING_TIMEZONE`
and the working hours (`.env.example`, `render.yaml`). The Meetings item is no longer in the
sidebar for everyone; booking happens only in the chat, when asked for. Google Calendar free/busy is **not** implemented (no credentials);
add it as another entry in `BUSY_SOURCES`.

## JEV

Investigated `backend/jev_router.py`: JEV (OpenRouter decisions API, one `choice` question) is used
for **question routing** only, now with the dataset summary in its state. It has no column-mapping
or header API in this code base. Layout detection and validation are deterministic by design (no
file contents are sent to an LLM provider during import); column meanings keep using
`backend/semantic_mapping.py` (evidence + confidence, person review).

## Not done / remaining

* Live Zoom booking needs the settings above; live Google Calendar is not built.
* MCP (later milestone): `mcp_server/` already exists; not changed in this round.

## Update 2026-12-16 (final): one structured dataset per upload, data cards, clean start page

The first design (`table/breakdown/category`) and a second one (one dataset per table) were both
rejected. The user's rule: **every upload becomes ONE properly structured dataset with all its rows
and columns**.

* **Import**: a plain table keeps all its rows and columns. A sheet with several tables becomes one
  long table `Type | Name | <counts>` (`data_catalog._long_table`): the HR file is `hr_software_counts`,
  591 rows, e.g. `Tech Installed | Workday | 13,380 | 87,565`, `Country | United States | 340,804 |
  2,230,245`. `tables` lists each Type with its column range and row count; shape = summary partitioned
  by `type`. Verified: every one of the 591 stored rows equals the file.
* **Planner**: always `$match` one `type` before ranking/summing, return type, name and counts.
* **Sidebar**: no dataset list (datasets are listed only inside the Data explorer).
* **Data explorer**: full window width/height, flat dataset list. A multi-table file opens as one
  **Sheet** laid out like the raw file (each Type's columns side by side, clean headers, typed numbers;
  `GET /api/explorer/{name}/sheet`); it has no long Type/Name row list. Plain files keep the Data grid.
* **Start page**: only the greeting and the chat box.
* **Answers (Enlyft-style data card, `analytics._summary_card`)**: share of the total within the row's
  Type, rank, top-3 concentration, #1 vs #2, contacts per company, a headline, and share-of-total
  panels for the other Types. The same numbers go to the answer writer (`verified_context`): bold direct
  answer, Key insights bullets, compact table.
