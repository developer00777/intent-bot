"""Data catalog admin API: browse collections and add datasets from Excel/CSV.

Anyone holding ``datasets:create`` (analysts and up) drops an ``.xlsx`` or ``.csv`` file, sees a preview of
the detected columns and types, and imports it as a new MongoDB collection.
Every upload is **private** by default (owner and admins only), whoever
uploads it, administrators included; sharing with everyone is an explicit
choice (``visibility`` field, on upload or later); only the owner or an admin
may replace, append to, edit or delete a dataset, and only admins put
datasets into projects. The chatbot picks it up on the next question: schema
discovery is cleared after every import, and uploaded collections are always
queryable, even when ``QUERYABLE_COLLECTIONS`` restricts the sample data.

    GET    /api/catalog                     -> collections, fields, samples, dataset metadata
    POST   /api/catalog/preview             -> parse a file, return columns/types/first rows (no write)
    POST   /api/catalog/upload              -> import a file as a collection
    PATCH  /api/catalog/{name}              -> label / description / visibility (owner or admin)
    DELETE /api/catalog/{name}              -> drop an uploaded dataset (owner or admin)
    GET    /api/catalog/jobs                -> processing history (own; every job for dataset managers)
    POST   /api/catalog/jobs/{id}/retry     -> run a failed import again from the stored original
    GET    /api/catalog/{name}/original     -> download the file exactly as it was uploaded
    GET    /api/catalog/{name}/compare      -> original cells next to the standardized records
    GET    /api/catalog/{name}/view         -> the original file as a spreadsheet grid (sheets, pages)
    GET    /api/catalog/{name}/mapping      -> semantic field mapping (see backend/semantic_mapping.py)

Every stored record keeps a reference to the row it came from (worksheet row
for Excel, line for CSV, record number for JSON) in ``app_dataset_rows``, so
provenance can point at real source rows instead of inventing them.

Every import keeps the uploaded file unchanged and is tracked as a job with
timed stages (see ``backend/data_pipeline.py``). The real format is read from
the file's bytes; PDFs, images and old .xls files are refused, not guessed at.

Uploads can target one project (``project`` form field) and carry tags.
Every preview includes a data-quality report (empty and sparse columns,
duplicate rows and accounts, identical columns, values with mixed units,
broken characters, unrecognised countries). Text columns that hold numbers
written for people ("1,000+", "$1.26B", "100K-300K", "4.3/5") also get a
numeric twin ``<column>_num`` holding the **lower bound** that is actually
written; values without a number, or money without a unit, stay empty
rather than being guessed. Yes/No columns with notes ("Yes (Dine-in)") get
a boolean twin ``<column>_flag``. The original text is always kept.

Deleting a dataset also removes what pointed at it (cell edits, monitors,
version history, project membership, catalog tags) and clears the caches.
A name that is taken by a dataset the uploader cannot see is reported as
"not available", never as "belongs to another user".

Every import, edit and delete is written to the admin audit log. Only
collections created by an upload can be replaced or deleted from here; the
sample collections are protected.
"""

import csv
import hashlib
import io
import json
import logging
import os
import re
import zipfile
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from backend import data_pipeline, permissions, semantic_mapping, table_structure
from backend import product_analytics
from backend.admin import _audit
from backend.config import INTERNAL_COLLECTIONS
from backend import projects as project_store
from backend.db import business_collection_names, db, disabled_collections, invalidate_project_cache
from backend.geo import lookup as geo_lookup
from backend.guardrails import redact_pii
from backend.schema_discovery import clear_schema_cache, get_schema

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/catalog", tags=["catalog"])

datasets = db["app_datasets"]
# One record per import: version history, source file and content hash.
versions = db["app_dataset_versions"]
# One record per stored row: {_id: record id, d: dataset, v: version, r: source row, s: sheet}.
source_rows = db["app_dataset_rows"]

MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_ROWS = 250_000  # a 15 MB file holds at most a few hundred thousand rows
MAX_COLUMNS = 300
PREVIEW_ROWS = 8
WORKSPACE_ROWS = 200  # rows sent to the full-screen import workspace (spreadsheet preview)
BATCH = 1000
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
ALLOWED_SUFFIXES = (".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".json", ".jsonl", ".ndjson")
TEMPORARY_HOURS = 24  # "Use without saving" uploads are dropped after this
VISIBILITIES = ("private", "everyone")
DEFAULT_VISIBILITY = "private"  # for every uploader, administrators included
NAME_UNAVAILABLE = "That dataset name is not available. Pick another name."
MAX_USER_DATASETS = int(os.getenv("MAX_USER_DATASETS", "25"))  # per non-admin user

TRUE_WORDS = {"true", "yes", "y"}
FALSE_WORDS = {"false", "no", "n"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")
INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def ensure_indexes():
    datasets.create_index("name", unique=True)
    versions.create_index([("name", 1), ("version", -1)])
    versions.create_index("content_sha256")
    source_rows.create_index([("d", 1), ("r", 1)])
    semantic_mapping.ensure_indexes()
    data_pipeline.ensure_indexes()
    purge_expired()


def purge_expired(now=None):
    """Drop "use without saving" uploads whose time is up. Returns their names."""

    now = now or datetime.now(timezone.utc)
    gone = []
    for doc in datasets.find({"temporary": True, "expires_at": {"$lte": now}}, {"name": 1}):
        _remove_dataset(doc["name"], invalidate=False)
        gone.append(doc["name"])
    if gone:
        invalidate_caches()
    return gone


def invalidate_caches():
    """Forget everything derived from the set of datasets (after an import or delete)."""

    invalidate_project_cache()
    clear_schema_cache()
    try:  # local import: chat_service imports this module
        from backend import chat_service

        chat_service._QUERY_CACHE.clear()
    except Exception:  # noqa: BLE001 - caches expire on their own anyway
        pass


def _remove_dataset(name, invalidate=True):
    """Drop an uploaded dataset and every record that refers to it."""

    db[name].drop()
    db[f"{name}__staging"].drop()
    datasets.delete_one({"name": name})
    # Stored originals go with the dataset, unless another dataset was loaded from the same file.
    file_ids = set(versions.distinct("file_id", {"name": name})) | set(
        data_pipeline.import_jobs.distinct("file_id", {"dataset": name}))
    versions.delete_many({"name": name})
    source_rows.delete_many({"d": name})
    semantic_mapping.remove(name)
    data_pipeline.import_jobs.delete_many({"dataset": name})
    data_pipeline.release_originals(
        file_ids, lambda file_id: bool(versions.find_one({"file_id": file_id}, {"_id": 1})
                                       or data_pipeline.import_jobs.find_one({"file_id": file_id}, {"_id": 1})))
    project_store.projects.update_many({}, {"$pull": {"datasets": name}})
    project_store.catalog_meta.delete_one({"_id": name})
    # Orphans: cell-edit history (explorer) and monitors (alerts) on this dataset.
    db["app_dataset_edits"].delete_many({"dataset": name})
    db["app_monitors"].delete_many({"collection": name})
    if invalidate:
        invalidate_caches()


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# --------------------------------------------------
# Parsing
# --------------------------------------------------

def snake(text, fallback):
    """'Annual Revenue ($)' -> 'annual_revenue'. Field names the query agent can use."""

    text = re.sub(r"^\s*#\s*(?=of\b)", "number ", str(text or ""), flags=re.I)  # '# of companies'
    text = re.sub(r"^\s*#\s*$", "number", text)
    value = re.sub(r"[^0-9a-zA-Z]+", "_", text.strip()).strip("_").lower()
    if not value:
        value = fallback
    if value[0].isdigit():
        value = f"c_{value}"
    return value[:64]


# Import mapping (the upload's "patchbay"): file column -> field name, or "" to skip.
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_MAPPED_COLUMNS = 500


def parse_column_map(raw):
    """Validate the upload's ``column_map`` form value: a JSON object
    {detected column: target field name, or "" to leave the column out}."""

    if raw in (None, "", {}):
        return None
    try:
        mapping = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise _bad("bad_mapping", "The column mapping is not valid JSON.") from None
    if not isinstance(mapping, dict) or len(mapping) > MAX_MAPPED_COLUMNS:
        raise _bad("bad_mapping", "The column mapping must be an object of column -> field.")
    clean = {}
    for source, target in mapping.items():
        if not isinstance(source, str) or not source or len(source) > 64:
            raise _bad("bad_mapping", "Every mapped column needs its detected name.")
        if target is None:
            target = ""
        if not isinstance(target, str):
            raise _bad("bad_mapping", f"The field for '{source}' must be text.")
        target = target.strip().lower()
        if target and not FIELD_NAME.match(target):
            raise _bad("bad_mapping", f"'{target}' is not a valid field name: use lowercase letters, digits "
                                      "and _, starting with a letter (up to 64 characters).")
        clean[source] = target
    return clean or None


def apply_column_map(parsed, mapping):
    """Rename or leave out columns as the person mapped them.

    Only the stored rows change: the uploaded file itself is kept unchanged
    (data_pipeline.store_original), so the original values stay available.
    A derived twin (e.g. revenue_num) follows its source column: it is left
    out with it, unless it is mapped itself.
    """

    if not mapping:
        return parsed
    known = {column["name"] for column in parsed["columns"]}
    unknown = sorted(set(mapping) - known)
    if unknown:
        raise _bad("bad_mapping", f"Unknown column in the mapping: {', '.join(unknown[:5])}.")
    final = {}
    for column in parsed["columns"]:
        name = column["name"]
        source = column.get("derived_from")
        if name in mapping:
            target = mapping[name]
        elif source and mapping.get(source) == "":
            target = ""
        else:
            target = name
        if target:
            final[name] = target
    if not final:
        raise _bad("bad_mapping", "The mapping leaves out every column. Keep at least one.")
    targets = list(final.values())
    duplicates = sorted({t for t in targets if targets.count(t) > 1})
    if duplicates:
        raise _bad("bad_mapping", f"Two columns are mapped to the same field: {', '.join(duplicates[:5])}.")

    columns = []
    for column in parsed["columns"]:
        if column["name"] not in final:
            continue
        renamed = {**column, "name": final[column["name"]]}
        if column.get("derived_from") in final:
            renamed["derived_from"] = final[column["derived_from"]]
        columns.append(renamed)
    documents, rows, kept_ranges = [], [], []
    numbers = parsed.get("source_rows") or [None] * len(parsed["documents"])
    ranges = parsed.get("source_ranges") or [None] * len(parsed["documents"])
    for doc, number, span in zip(parsed["documents"], numbers, ranges):
        mapped = {final[key]: value for key, value in doc.items() if key in final}
        if mapped:
            documents.append(mapped)
            rows.append(number)
            kept_ranges.append(span)
    report = dict(parsed.get("report") or {})
    report["column_map"] = {source: target or None for source, target in mapping.items()}
    return {**parsed, "columns": columns, "documents": documents, "source_rows": rows, "report": report,
            "source_ranges": kept_ranges if parsed.get("source_ranges") else None}


def dataset_name(filename):
    stem = re.sub(r"\.[^.]+$", "", filename or "")
    name = snake(stem, "dataset")
    # '0000_Sample_Tech_CRM' -> 'sample_tech_crm' (a leading number code is not part of the name).
    trimmed = re.sub(r"^(c_)?[0-9_]+", "", name)
    if len(trimmed) >= 2:
        name = trimmed
    if not name[0].isalpha():
        name = f"d_{name}"
    if len(name) < 2:
        name = f"{name}_data"
    return name[:48]


def _headers(raw):
    seen = {}
    out = []
    for index, header in enumerate(raw, start=1):
        name = snake(header, f"column_{index}")
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        out.append(name)
    return out


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ") if value.time() != time(0) else value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode(content):
    """UTF-8, UTF-16 with a byte-order mark (Excel "Unicode text"), or Windows-1252."""

    return data_pipeline.text_of(content)


DELIMITERS = (",", ";", "\t", "|")
DELIMITER_NAMES = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
_SNIFF_LINES = 200


def detect_delimiter(text, suffix=""):
    """The column separator of a delimited text file.

    Each candidate is tried on the first lines (quotes respected) and the one
    that splits the most lines into several cells wins; ties go to the one
    whose rows agree most on their width. Unlike ``csv.Sniffer`` this still
    works when rows are uneven or a title line sits above the header, the two
    cases that used to leave every row as one long cell. A ``.tsv`` file that
    contains tabs is always read as tab-separated.
    """

    sample = []
    for line in io.StringIO(text):
        if line.strip():
            sample.append(line)
            if len(sample) >= _SNIFF_LINES:
                break
    if not sample:
        return ","
    if suffix == ".tsv" and any("\t" in line for line in sample):
        return "\t"
    best, best_score = ",", (0, 0, 0)
    for order, delimiter in enumerate(DELIMITERS):
        try:
            widths = [len(row) for row in csv.reader(io.StringIO("".join(sample)), delimiter=delimiter) if row]
        except csv.Error:
            continue
        split = [w for w in widths if w > 1]
        if not split:
            continue
        agree = max(split.count(w) for w in set(split))
        score = (len(split), agree, -order)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def _read_csv(content, suffix=""):
    text = _decode(content)
    delimiter = detect_delimiter(text, suffix)
    # Stream rows and stop early, so an oversized file is rejected without
    # building millions of rows or columns in memory first.
    rows = []
    try:
        for row in csv.reader(io.StringIO(text), delimiter=delimiter):
            if len(row) > MAX_COLUMNS:
                raise _bad("too_wide", f"Files with up to {MAX_COLUMNS} columns are supported.")
            rows.append(row)
            if len(rows) > MAX_ROWS + 50:
                break
    except csv.Error as error:
        raise _bad("bad_file", "The file could not be read as delimited text.") from error
    return rows, delimiter


def _flatten_record(record, prefix=""):
    """{"a": {"b": 1}} -> {"a_b": 1}; lists are kept as readable text."""

    out = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(_flatten_record(value, f"{name}_"))
        elif isinstance(value, list):
            out[name] = ", ".join(str(v) for v in value if v is not None)
        else:
            out[name] = value
    return out


def _read_json(content):
    """JSON array of objects, a {"data": [...]} style wrapper, or JSON Lines -> header + rows."""

    text = _decode(content).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            records = parsed
        elif isinstance(parsed, dict):
            lists = [v for v in parsed.values() if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
            records = lists[0] if lists else [parsed]
        else:
            records = []
    except json.JSONDecodeError:
        records = []
        for number, line in enumerate(text.splitlines(), start=1):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError as error:
                    raise _bad("bad_file", f"Line {number} is not valid JSON.") from error
    records = [_flatten_record(r) for r in records if isinstance(r, dict)]
    if not records:
        raise _bad("bad_file", "The JSON file needs a list of objects (one object per row).")
    header = []
    for record in records[: MAX_ROWS + 1]:
        for key in record:
            if key not in header:
                header.append(key)
    rows = [header]
    for record in records[: MAX_ROWS + 1]:
        rows.append([_cell_text(record.get(key)) for key in header])
    return rows


MAX_UNPACKED_BYTES = 250 * 1024 * 1024  # an .xlsx is a ZIP: refuse "zip bombs"


def _check_unpacked_size(content):
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total = sum(item.file_size for item in archive.infolist())
    except zipfile.BadZipFile as error:
        raise _bad("bad_file", "The Excel file could not be read. Save it as .xlsx and try again.") from error
    if total > MAX_UNPACKED_BYTES:
        raise _bad("too_large", "This workbook expands to more data than the importer accepts.", 413)


def _read_xlsx(content, sheet=None):
    try:
        from openpyxl import load_workbook
    except ImportError as error:  # pragma: no cover - dependency missing
        raise _bad("unsupported", "Excel support is not installed on the server (openpyxl).", 500) from error
    _check_unpacked_size(content)
    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as error:  # noqa: BLE001 - any corrupt workbook
        raise _bad("bad_file", "The Excel file could not be read. Save it as .xlsx and try again.") from error
    try:
        names = book.sheetnames
        if sheet and sheet not in names:
            raise _bad("bad_sheet", f"Sheet '{sheet}' was not found. Sheets: {', '.join(names)}.")
        target = book[sheet] if sheet else None
        if target is None:
            # First sheet with data.
            for name in names:
                if book[name].max_row and book[name].max_row > 1:
                    target = book[name]
                    break
            target = target or book[names[0]]
        rows = []
        # Bound the read: a workbook can declare a huge sheet size (A1:XFD1048576)
        # that openpyxl would otherwise pad every row out to.
        for row in target.iter_rows(max_row=MAX_ROWS + 51, max_col=MAX_COLUMNS + 1, values_only=True):
            rows.append([_cell_text(value) for value in row])
            if len(rows) > MAX_ROWS + 50:
                break
        return rows, names, target.title
    finally:
        book.close()


def _infer(values):
    """Column type from its non-empty text values: int, float, bool, date or str."""

    present = [v for v in values if v != ""]
    if not present:
        return "str"
    if any(len(v) > 1 and v[0] == "0" and v[1].isdigit() for v in present):
        return "str"  # codes and zip codes keep their leading zeros
    if all(INT_RE.match(v.replace(",", "")) for v in present):
        return "int"
    if all(FLOAT_RE.match(v.replace(",", "")) for v in present):
        return "float"
    if all(v.lower() in TRUE_WORDS | FALSE_WORDS for v in present):
        return "bool"
    if all(DATE_RE.match(v) for v in present):
        return "date"
    return "str"


def _convert(value, kind):
    if value == "":
        return None
    try:
        if kind == "int":
            number = int(value.replace(",", ""))
            return number if abs(number) < 2**63 else float(number)
        if kind == "float":
            return float(value.replace(",", ""))
    except ValueError:
        return value
    if kind == "bool":
        return value.lower() in TRUE_WORDS
    return value  # dates stay ISO text: sortable and safe in every response


# --------------------------------------------------
# Numbers written for people, and data quality
# --------------------------------------------------

_DASHES = "‒–—―�"
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6,
          "b": 1e9, "bn": 1e9, "billion": 1e9, "t": 1e12, "tn": 1e12, "trillion": 1e12}
_UNIT = r"(?P<unit>thousand|million|billion|trillion|mn|bn|tn|k|m|b|t)?"
_AMOUNT = re.compile(
    r"^\s*(?:approx\.?|about|~|est\.?)?\s*(?P<cur>\$|usd\s*|us\$)?\s*"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*" + _UNIT + r"(?![a-z])\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_RANGE_SECOND = re.compile(
    r"^(?:-|to)\s*(?:\$|usd\s*)?\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(thousand|million|billion|trillion|mn|bn|tn|k|m|b|t)?(?![a-z])",
    re.IGNORECASE,
)
_SCALE_WORD = re.compile(r"^\+?\s*(thousand|million|billion|trillion)\b", re.IGNORECASE)
_MONEY_FIELD = re.compile(r"(usd|asset|deposit|revenue|income|equity|spend|sales|turnover|profit|capital)", re.I)
_SKIP_DERIVE = re.compile(r"(^id$|_id$|^id_|rssd|fdic|ncua|charter|certificate|phone|zip|postal|code$)", re.I)
_YESNO = re.compile(r"^(yes|no)\b", re.IGNORECASE)
_AT_LEAST = re.compile(r"^\s*(over|above|more\s+than|greater\s+than|at\s+least|minimum|min\.?)\s+", re.IGNORECASE)


def _normalise_text(value):
    text = str(value)
    for dash in _DASHES:
        text = text.replace(dash, "-")
    return text.strip()


def parse_amount(value, money=False):
    """(lower_bound, has_unit) for text such as '1,000+', '$4.0B-5.0B', '4.3/5'.

    Returns (None, False) when the text does not start with a number. A range
    gives its lower bound and '+' means 'at least', so the number actually
    written is used. In money columns a bare number with neither '$' nor a
    scale ('4627': dollars? millions?) is ambiguous and returns None.
    """

    text = _normalise_text(value)
    # 'Over $5 Billion' / 'More than 10,000': the number written is the lower bound, like '10,000+'.
    # 'Under $1 Million' has no lower bound written, so it stays empty rather than guessed.
    text = _AT_LEAST.sub("", text)
    match = _AMOUNT.match(text)
    if not match:
        return None, False
    number = float(match.group("num").replace(",", ""))
    unit = (match.group("unit") or "").lower()
    rest = (match.group("rest") or "").strip()
    if rest.startswith("/"):  # '4.3/5' rating: keep the score
        return number, True
    if not unit and "," not in match.group("num") and number < 1000:
        # '$40-60M': the scale is written once, after the range. Not for
        # '500,000-1M', where the first number is already complete.
        second = _RANGE_SECOND.match(rest)
        if second and second.group(1):
            unit = second.group(1).lower()
    if not unit:
        word = _SCALE_WORD.match(rest)  # '1 Million+ clients'
        if word:
            unit = word.group(1).lower()
    if money and not unit and not match.group("cur"):
        return None, False
    return number * _SCALE.get(unit, 1.0), bool(unit or match.group("cur"))


def _derive(columns, types, grid):
    """Numeric (``_num``) and yes/no (``_flag``) twins for human-written text columns.

    Returns (derived, skipped): ``skipped`` lists money columns whose units are
    too mixed to read safely, so the quality report can say so.
    """

    derived, skipped = [], []
    names = set(columns)
    for index, (name, kind) in enumerate(zip(columns, types)):
        if kind != "str" or _SKIP_DERIVE.search(name):
            continue
        values = [row[index] for row in grid if row[index] != ""]
        if len(values) < 3:
            continue
        if all(_YESNO.match(v) for v in values):
            target = f"{name}_flag"
            if target not in names:
                derived.append({
                    "name": target, "source": name, "type": "bool",
                    "values": [(_YESNO.match(row[index]).group(1).lower() == "yes") if row[index] else None
                               for row in grid],
                })
            continue
        money = bool(_MONEY_FIELD.search(name))
        parsed = [parse_amount(v, money)[0] for v in values]
        readable = sum(1 for number in parsed if number is not None)
        if readable < max(3, 0.6 * len(values)):
            if money and readable >= 3:
                bare = [v for v, number in zip(values, parsed) if number is None]
                skipped.append({"source": name, "readable": readable, "total": len(values),
                                "examples": list(dict.fromkeys(bare))[:3]})
            continue
        target = f"{name}_num"
        if target in names:
            continue
        out, unparsed = [], []
        for row in grid:
            if row[index] == "":
                out.append(None)
                continue
            number = parse_amount(row[index], money)[0]
            out.append(number)
            if number is None:
                unparsed.append(row[index])
        derived.append({"name": target, "source": name, "type": "float", "values": out, "unparsed": unparsed})
    return derived, skipped


def quality_report(columns, grid, derived, skipped=()):
    """Data-quality findings for a parsed sheet. Reports only: nothing is changed or dropped."""

    rows = len(grid)
    if not rows:
        return {"rows": 0, "completeness": 0, "score": 0, "issues": []}
    issues = []
    names = [c["name"] for c in columns]
    fill = {c["name"]: c["filled"] for c in columns}

    empty = [n for n in names if fill[n] == 0]
    if empty:
        issues.append({"level": "warning", "code": "empty_columns", "columns": empty,
                       "message": f"{len(empty)} column(s) have no values and are not stored: {', '.join(empty)}."})
    sparse = [n for n in names if 0 < fill[n] < rows * 0.5]
    if sparse:
        issues.append({"level": "info", "code": "sparse_columns", "columns": sparse,
                       "message": "Under half filled: " + ", ".join(f"{n} ({fill[n] / rows:.0%})" for n in sparse)
                       + ". Accounts without a value are left out of anything that uses that field."})

    id_cols = {n for n in names if n in {"id", "s_no", "sr_no", "no"}}
    keyed = [tuple(v for n, v in zip(names, row) if n not in id_cols) for row in grid]
    dupes = rows - len(set(keyed))
    if dupes:
        issues.append({"level": "warning", "code": "duplicate_rows",
                       "message": f"{dupes} row(s) repeat another row exactly (ignoring the ID column)."})

    name_col = next((n for n in names if re.search(r"(company|account|organi[sz]ation|business)_?name|^name$", n)), None)
    country_col = next((n for n in names if n == "country" or n.endswith("_country")), None)
    if name_col:
        i = names.index(name_col)
        j = names.index(country_col) if country_col else None
        keys = [(row[i].strip().lower(), row[j].strip().lower() if j is not None else "") for row in grid if row[i]]
        repeated = len(keys) - len(set(keys))
        if repeated:
            issues.append({"level": "info", "code": "repeated_accounts", "columns": [name_col],
                           "message": f"{repeated} row(s) repeat a company already listed in the same country "
                                      f"({len(set(keys))} distinct accounts). Insights count each account once."})
    if country_col:
        j = names.index(country_col)
        unknown = sorted({row[j] for row in grid if row[j] and not geo_lookup(row[j])})
        if unknown:
            issues.append({"level": "info", "code": "unknown_countries", "columns": [country_col],
                           "message": "Not recognised as countries (left off maps): " + ", ".join(unknown[:8]) + "."})

    for a in range(len(names)):
        for b in range(a + 1, len(names)):
            if fill[names[a]] and fill[names[a]] == fill[names[b]] and all(row[a] == row[b] for row in grid):
                issues.append({"level": "warning", "code": "identical_columns", "columns": [names[a], names[b]],
                               "message": f"'{names[b]}' is an exact copy of '{names[a]}'. Check the source sheet; "
                                          f"'{names[b]}' should not be relied on."})

    broken = sum(1 for row in grid for v in row if "�" in v)
    if broken:
        issues.append({"level": "info", "code": "broken_characters",
                       "message": f"{broken} value(s) contain a broken character (�), most likely a dash in a "
                                  "range such as '100K�300K'. It is read as a dash for numbers; the text is kept."})

    for d in derived:
        unparsed = d.get("unparsed") or []
        if unparsed:
            sample = ", ".join(f"'{v}'" for v in list(dict.fromkeys(unparsed))[:4])
            issues.append({"level": "warning", "code": "mixed_units", "columns": [d["source"]],
                           "message": f"{len(unparsed)} value(s) in '{d['source']}' have no usable number or no unit "
                                      f"(e.g. {sample}). '{d['name']}' stays empty for them instead of guessing."})
    for item in skipped:
        sample = ", ".join(f"'{v}'" for v in item["examples"])
        issues.append({"level": "warning", "code": "ambiguous_units", "columns": [item["source"]],
                       "message": f"'{item['source']}' mixes values with a unit and bare numbers (e.g. {sample}): "
                                  f"only {item['readable']} of {item['total']} can be read safely, so no numeric "
                                  "field was created. Confirm the unit (dollars or millions) in the source."})
    if derived:
        issues.append({"level": "info", "code": "derived_fields", "columns": [d["name"] for d in derived],
                       "message": "Added for ranking and filtering: "
                                  + ", ".join(f"{d['name']} ← {d['source']}" for d in derived)
                                  + ". Numbers are the lower bound written in the text ('1,000+' → 1000)."})

    used = [n for n in names if fill[n]]
    completeness = sum(fill[n] for n in used) / (rows * len(used)) if used else 0
    warnings = sum(1 for issue in issues if issue["level"] == "warning")
    return {"rows": rows, "completeness": round(completeness, 3),
            "score": max(0, round(100 * completeness) - 5 * warnings), "issues": issues,
            "duplicate_rows": dupes, "missing_values": rows * len(names) - sum(fill.values())}


def processing_report(table, columns, original, types, derived, quality, stored_rows):
    """What was read and every change made on the way to the stored dataset.

    Counts only: each number here is calculated from the file, nothing is
    estimated. ``operations`` lists the transformations so a reader can tell
    original values from standardized ones.
    """

    operations = []
    for entry in (table.get("structure") or {}).get("log") or []:
        operations.append({"code": f"layout_{entry['code']}", "message": entry["message"]})
    unnamed = table.get("unnamed_columns") or []
    if unnamed:
        empty = [n["column"] for n in unnamed if n["kind"] == "empty"]
        marks = [n for n in unnamed if n["kind"] == "notes"]
        if empty:
            operations.append({"code": "empty_columns", "message":
                               f"Left out empty column(s) without a header: {', '.join(empty)}."})
        if marks:
            operations.append({"code": "note_columns", "message":
                               "Left out column(s) without a header that hold only a few scattered notes, not data: "
                               + "; ".join(f"{n['column']} ({', '.join(repr(v) for v in n['values'])})" for n in marks)
                               + ". The original file keeps them."})
    if table.get("totals"):
        where = "; ".join(f"row {t['row']}" for t in table["totals"][:8])
        operations.append({"code": "total_rows", "message":
                           f"Left out {len(table['totals'])} 'Total' row(s) ({where}): each equals the sum of the rows "
                           "above it, so keeping it would double every sum and rank first in every answer."})
    if table.get("stray"):
        where = "; ".join(f"row {s['row']}: {', '.join(repr(v) for v in s['values'])}" for s in table["stray"])
        operations.append({"code": "stray_cells", "message":
                           f"Left out stray cell(s) below the table, separated from it by empty rows ({where}). "
                           "They are not records; the original file keeps them."})
    if table.get("tables"):
        kinds = ", ".join(f"{t['type']} ({t['rows']})" for t in table["tables"])
        operations.append({"code": "combined", "message":
                           f"The {len(table['tables'])} tables are stored as one dataset with the columns Type, Name "
                           f"and their counts: {kinds}. 'Type' says which table a row belongs to; tables are never "
                           "added together."})
    if table.get("section") and len((table.get("structure") or {}).get("sections") or []) > 1:
        chosen = table["section"]
        padding = (f" {chosen['padding_rows']} empty row(s) below it belong to longer tables beside it and are "
                   "not records.") if chosen.get("padding_rows") else ""
        operations.append({"code": "section", "message":
                           f"This dataset is the table '{chosen['title']}' (columns {chosen['range']}, header on "
                           f"row {chosen['header_row']}, {chosen['rows']} record(s)).{padding}"})
    if table.get("delimiter"):
        operations.append({"code": "delimiter", "message":
                           f"Read as {DELIMITER_NAMES.get(table['delimiter'], 'delimited')}-separated text."})
    if table.get("title_rows"):
        shown = "; ".join(f"'{t[:60]}'" for t in table["title_rows"][:3])
        operations.append({"code": "title_rows", "count": len(table["title_rows"]), "message":
                           f"Skipped {len(table['title_rows'])} title line(s) above the header: {shown}."})
    if table.get("blank_rows"):
        operations.append({"code": "blank_rows", "count": table["blank_rows"],
                           "message": f"Left out {table['blank_rows']} completely empty row(s)."})
    renamed = [{"from": o, "to": n} for o, n in zip(original, columns) if o != n]
    if renamed:
        operations.append({"code": "column_names", "count": len(renamed), "changes": renamed[:MAX_COLUMNS],
                           "message": f"Standardized {len(renamed)} column name(s) for querying "
                                      "(lowercase, underscores). The original headers are kept for display."})
    typed = {kind: types.count(kind) for kind in ("int", "float", "bool", "date") if types.count(kind)}
    if typed:
        words = {"int": "whole numbers", "float": "decimal numbers", "bool": "yes/no", "date": "dates"}
        operations.append({"code": "types", "message": "Stored as typed values: "
                           + ", ".join(f"{count} column(s) as {words[kind]}" for kind, count in typed.items())
                           + ". Thousands separators are removed from numbers."})
    operations.append({"code": "whitespace", "message": "Trimmed spaces around every value."})
    if quality.get("missing_values"):
        operations.append({"code": "empty_values", "count": quality["missing_values"],
                           "message": f"{quality['missing_values']} empty cell(s) are stored as missing, not as text."})
    if derived:
        operations.append({"code": "derived", "count": len(derived), "message": "Added helper column(s): "
                           + ", ".join(f"{d['name']} (from {d['source']})" for d in derived) + "."})
    return {
        "sheet": table.get("sheet"),
        "sheets": len(table.get("sheets") or []) or None,
        "rows": stored_rows,
        "columns": len(columns),
        "missing_values": quality.get("missing_values", 0),
        "duplicate_rows": quality.get("duplicate_rows", 0),
        "types": {kind: types.count(kind) for kind in sorted(set(types))},
        "operations": operations,
        "warnings": [i["message"] for i in quality.get("issues", []) if i.get("level") == "warning"],
        "section": table.get("section"),
    }


def parse_upload(filename, content, sheet=None, section=None):
    """Turn file bytes into (columns, types, documents, sheet info).

    ``section``: which independent table of the sheet to read, when the sheet
    holds several (see ``backend/table_structure.py``); the first by default.
    """

    return _standardize(_extract_table(_read_file(filename, content, sheet), section))


def _read_file(filename, content, sheet=None):
    """Processing stage: the raw cell grid of the file (or of one worksheet)."""

    suffix = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in (filename or "") else ""
    if suffix not in ALLOWED_SUFFIXES:
        if suffix == ".xls":
            raise _bad("unsupported", "Old .xls files are not supported. Save the file as .xlsx or .csv.")
        raise _bad("unsupported", "Upload a CSV, TSV, TXT, Excel (.xlsx) or JSON file.")
    if not content:
        raise _bad("bad_file", "The file is empty.")
    if len(content) > MAX_FILE_BYTES:
        raise _bad("too_large", f"Files up to {MAX_FILE_BYTES // (1024 * 1024)} MB are supported.", 413)

    sheets, sheet_used, delimiter = [], None, None
    if suffix in {".csv", ".tsv", ".txt"}:
        rows, delimiter = _read_csv(content, suffix)
    elif suffix in {".json", ".jsonl", ".ndjson"}:
        rows = _read_json(content)
    else:
        rows, sheets, sheet_used = _read_xlsx(content, sheet)
    # How a row number points back into the file: worksheet row, text line, or JSON record.
    row_kind = "record" if suffix in {".json", ".jsonl", ".ndjson"} else "line" if delimiter else "row"
    return {"rows": rows, "sheets": sheets, "sheet": sheet_used, "delimiter": delimiter, "row_kind": row_kind}


TITLE_SCAN_ROWS = 10


def _title_rows(rows):
    """How many leading rows are a title or note above the real header.

    A report export often starts with "Sales report 2024" on its own line. Such
    rows have a single filled cell while the table below is at least three
    columns wide. They are skipped (and reported), never guessed at otherwise.
    """

    # Width up to the last filled cell: Excel rows arrive padded to the read limit,
    # which would otherwise make every real header look "narrow".
    width = max((max((i for i, cell in enumerate(row) if cell != ""), default=-1) + 1) for row in rows)
    if width < 3:
        return 0
    needed = (width + 1) // 2
    for index, row in enumerate(rows[:TITLE_SCAN_ROWS]):
        filled = sum(1 for cell in row if cell != "")
        if filled >= needed:
            return index
        if filled != 1:
            return 0
    return 0


def _section_summary(section):
    return {"id": section["id"], "slug": section["slug"], "title": section["title"],
            "range": section["range"], "header": section["header"], "header_row": section["header_row"],
            "rows": len(section["rows"]), "separator_rows": section["separator_rows"],
            "padding_rows": section["padding_rows"], "embedded_headers": section["embedded_headers"]}


def _pick_section(structure, section):
    sections = structure["sections"]
    if section in (None, "", "all"):
        return sections[0]
    for item in sections:
        if section in (item["id"], item["slug"]):
            return item
    raise _bad("bad_section", f"Unknown table '{str(section)[:40]}' in this sheet. "
                              f"Choose one of: {', '.join(s['id'] for s in sections)}.")


def _section_table(raw, structure, section):
    """One independent table of a sheet with several (or with a generated header row)."""

    chosen = _pick_section(structure, section)
    if len(chosen["header"]) > MAX_COLUMNS:
        raise _bad("too_large", f"Up to {MAX_COLUMNS} columns are supported.")
    if len(chosen["rows"]) > MAX_ROWS:
        raise _bad("too_large", f"Up to {MAX_ROWS:,} rows are supported; this file has more.", 413)
    grid, row_numbers, totals = _drop_total_rows([list(r) for r in chosen["rows"]], list(chosen["row_numbers"]))
    return {"header": [str(h) for h in chosen["header"]], "grid": grid, "totals": totals,
            "sheets": raw["sheets"], "sheet": raw["sheet"], "delimiter": raw.get("delimiter"),
            "title_rows": structure.get("title_rows") or [],
            "blank_rows": chosen["separator_rows"],
            "row_numbers": row_numbers, "header_row": chosen["header_row"],
            "row_kind": raw.get("row_kind") or "row",
            "column_letters": list(chosen["letters"]),
            "section": _section_summary(chosen),
            "structure": {"sections": [_section_summary(s) for s in structure["sections"]],
                          "machine_header_row": structure.get("machine_header_row"),
                          "derived_columns": structure.get("derived_columns") or [],
                          "log": structure.get("log") or []}}


LONG_FIELDS = ("type", "name")


def _long_table(raw, structure):
    """Every table of a multi-table sheet as ONE long table: Type | Name | measures.

    The HR export (five side-by-side count tables) becomes 591 rows such as
    ``Tech Installed | Workday | 13,380 | 87,565`` and ``Country | United
    States | 340,804 | 2,230,245``. ``Type`` is the header of the table's
    label column (what the row is), ``Name`` the label itself, and the
    measures keep their own names (Companies, Contacts). Tables are kept
    apart by ``Type``; nothing is added across them. Every record keeps its
    file row number and its table's column range.
    """

    parts = []
    for item in structure["sections"]:
        sub = _section_table(raw, structure, item["id"])
        parsed = _standardize(sub)
        width = len(sub["header"])
        cols = parsed["columns"][:width]
        label = next((i for i, c in enumerate(cols) if c["type"] == "str"), 0)
        parts.append((item, sub, cols, label))
    measures, originals, letters = [], {}, {}
    for item, sub, cols, label in parts:
        for i, c in enumerate(cols):
            if i == label:
                continue
            name = c["name"] if c["name"] not in LONG_FIELDS else f"{c['name']}_value"
            if name not in originals:
                originals[name] = c["original"]
                measures.append(name)
            letters.setdefault(name, {})[item["title"]] = sub["column_letters"][i]
    header = ["Type", "Name"] + [originals[m] for m in measures]
    grid, numbers, ranges = [], [], []
    for item, sub, cols, label in parts:
        kind = sub["header"][label] or item["title"]
        positions = {}
        for i, c in enumerate(cols):
            if i != label:
                positions[c["name"] if c["name"] not in LONG_FIELDS else f"{c['name']}_value"] = i
        for row, number in zip(sub["grid"], sub["row_numbers"]):
            grid.append([kind, row[label]] + [row[positions[m]] if m in positions else "" for m in measures])
            numbers.append(number)
            ranges.append(item["range"])
    if len(grid) > MAX_ROWS:
        raise _bad("too_large", f"Up to {MAX_ROWS:,} rows are supported; this file has more.", 413)
    tables = [{"type": sub["header"][label] or item["title"], "title": item["title"], "range": item["range"],
               "header_row": item["header_row"], "rows": len(sub["grid"])} for item, sub, cols, label in parts]
    totals = [t for _, sub, _, _ in parts for t in sub.get("totals") or []]
    return {"header": header, "grid": grid, "sheets": raw["sheets"], "sheet": raw["sheet"],
            "delimiter": raw.get("delimiter"), "title_rows": structure.get("title_rows") or [],
            "blank_rows": sum(i["separator_rows"] for i, *_ in parts),
            "row_numbers": numbers, "header_row": min(i["header_row"] for i, *_ in parts),
            "row_kind": raw.get("row_kind") or "row", "column_letters": [None] * len(header),
            "column_sources": [{t["title"]: t["range"] for t in tables}, None] + [letters.get(m) for m in measures],
            "source_ranges": ranges, "section": None, "tables": tables, "totals": totals,
            "structure": {"sections": [_section_summary(x) for x in structure["sections"]],
                          "machine_header_row": structure.get("machine_header_row"),
                          "derived_columns": structure.get("derived_columns") or [],
                          "log": structure.get("log") or []}}


TOTAL_LABEL = re.compile(r"^\s*(grand\s+)?total\s*:?\s*$|^\s*sum\s*$", re.I)


def _cell_number(cell):
    text = re.sub(r"[,$€£₹%\s]", "", str(cell or ""))
    try:
        return float(text)
    except ValueError:
        return None


def _drop_total_rows(grid, numbers):
    """Leave out 'Total' rows whose numbers are exactly the sum of the other rows.

    A pasted total would otherwise rank first in every 'which ... has the
    most' answer and double every sum. Only a row labelled Total / Grand
    total / Sum whose every number equals the column's sum (within 0.5%) is
    left out; a 'Total' that does not add up is kept as data. Returns the
    kept grid, its row numbers and the left-out rows for the report.
    """

    if len(grid) < 3:
        return grid, numbers, []
    width = max(len(r) for r in grid)
    totals = [i for i, row in enumerate(grid) if any(TOTAL_LABEL.match(str(c)) for c in row[:2] if c)]
    if not totals:
        return grid, numbers, []
    others = [row for i, row in enumerate(grid) if i not in totals]
    dropped = []
    for i in totals:
        checked = 0
        for c in range(width):
            value = _cell_number(grid[i][c]) if c < len(grid[i]) else None
            if value is None:
                continue
            column = [_cell_number(r[c]) for r in others if c < len(r) and r[c] != ""]
            if not column or any(v is None for v in column):
                checked = -1
                break
            total = sum(column)
            if abs(total - value) > max(0.5, abs(total) * 0.005):
                checked = -1
                break
            checked += 1
        if checked > 0:
            dropped.append(i)
    if not dropped:
        return grid, numbers, []
    left = [{"row": numbers[i], "values": [c for c in grid[i] if c != ""][:4]} for i in dropped]
    keep = [i for i in range(len(grid)) if i not in dropped]
    return [grid[i] for i in keep], [numbers[i] for i in keep], left


def _drop_unnamed_columns(grid, header):
    """Columns with no header: empty ones are dropped, a few scattered notes are left out.

    A column without a header that holds nothing (an empty column A, empty
    columns at the right) is not data. One that holds only a few scattered
    marks (at most 10 cells and 1% of the rows, e.g. 'd', 'done' typed while
    working through the sheet) is left out and listed in the report. A
    header-less column with real data is kept and named after its letter
    ('Column G'). Returns the grid, headers, file column letters and notes.
    """

    keep, notes = [], []
    limit = max(1, min(10, len(grid) // 100 or 1))
    for c, name in enumerate(header):
        if str(name).strip():
            keep.append(c)
            continue
        values = [row[c] for row in grid if c < len(row) and row[c] != ""]
        letter = table_structure.column_letter(c)
        if not values:
            notes.append({"column": letter, "kind": "empty", "values": []})
        elif len(values) <= limit:
            notes.append({"column": letter, "kind": "notes", "values": values[:6]})
        else:
            keep.append(c)
    if len(keep) == len(header):
        return grid, header, [table_structure.column_letter(c) for c in keep], []
    named = [header[c] if str(header[c]).strip() else f"Column {table_structure.column_letter(c)}" for c in keep]
    return ([[row[c] for c in keep] for row in grid], named,
            [table_structure.column_letter(c) for c in keep], notes)


STRAY_GAP = 2  # empty rows between the table and leftover cells below it


def _drop_stray_rows(rows, numbers):
    """Leave out leftover cells far below the table (e.g. a lone 'Conf' in J43).

    A few nearly empty rows (at most 3, each with no more than a fifth of the
    table's filled cells, at least one) that sit after two or more empty rows
    at the bottom of the sheet are not records. They are listed in the
    import report with their file row and value instead of being stored.
    """

    filled = [sum(1 for c in row if c != "") for row in rows]
    last_data = None
    tail = []
    for index in range(len(rows) - 1, -1, -1):
        if not filled[index]:
            continue
        gap = 0
        k = index - 1
        while k >= 0 and not filled[k]:
            gap += 1
            k -= 1
        tail.append(index)
        if gap >= STRAY_GAP and k >= 0:
            last_data = k
            break
        if len(tail) > 3:
            return rows, numbers, []
    if last_data is None:
        return rows, numbers, []
    widest = max(filled[: last_data + 1])
    if widest < 3 or any(filled[i] > max(1, widest // 5) for i in tail):
        return rows, numbers, []
    stray = [{"row": numbers[i], "values": [c for c in rows[i] if c != ""][:3]} for i in sorted(tail)]
    keep = last_data + 1
    return rows[:keep], numbers[:keep], stray


def _extract_table(raw, section=None):
    """Extracting stage: header and body, empty rows and trailing columns dropped, limits checked.

    The layout is understood first (``table_structure.analyse``): a generated
    header row, side-by-side or stacked tables, repeated headers and helper
    columns from an earlier export are recognised and each table is read on
    its own; several tables become ONE long table (``_long_table``: Type |
    Name | measures) unless ``section`` picks one of them. A sheet that is
    one plain table takes the path below unchanged.
    """

    rows = raw["rows"]
    rows = [[_cell_text(c) if not isinstance(c, str) else c.strip() for c in row] for row in rows]
    # 1-based position of every row in the file, kept through the steps below. For JSON the
    # first row is the synthesized header, so record n sits at position n + 1.
    offset = 0 if raw.get("row_kind") == "record" else 1
    numbers = [index + offset for index in range(len(rows))]
    if raw.get("row_kind") != "record":
        structure = table_structure.analyse(rows, numbers)
        if structure:
            if section in (None, "", "all") and len(structure["sections"]) > 1:
                return _long_table(raw, structure)
            return _section_table(raw, structure, section)
    if section not in (None, "", "all", "s1"):
        raise _bad("bad_section", "This sheet holds a single table.")
    rows, numbers, stray = _drop_stray_rows(rows, numbers)
    blank = sum(1 for row in rows if not any(cell != "" for cell in row))
    kept = [(n, row) for n, row in zip(numbers, rows) if any(cell != "" for cell in row)]
    numbers, rows = [n for n, _ in kept], [row for _, row in kept]
    if len(rows) < 2:
        raise _bad("bad_file", "The file needs a header row and at least one data row.")

    skipped = _title_rows(rows)
    titles = [next(cell for cell in row if cell != "") for row in rows[:skipped]]
    rows = rows[skipped:]
    numbers = numbers[skipped:]
    if len(rows) < 2:
        raise _bad("bad_file", "The file needs a header row and at least one data row.")

    width = max(len(row) for row in rows)
    # Drop trailing columns that are empty everywhere (common in Excel exports).
    while width and all(len(row) < width or row[width - 1] == "" for row in rows):
        width -= 1
    if width > MAX_COLUMNS:
        raise _bad("too_large", f"Up to {MAX_COLUMNS} columns are supported.")

    header, body = rows[0], rows[1:]
    if len(body) > MAX_ROWS:
        raise _bad("too_large", f"Up to {MAX_ROWS:,} rows are supported; this file has more.", 413)

    grid = [[row[i] if i < len(row) else "" for i in range(width)] for row in body]
    grid, row_numbers, totals = _drop_total_rows(grid, numbers[1:])
    original = [str(header[i]) if i < len(header) else "" for i in range(width)]
    grid, original, letters, notes = _drop_unnamed_columns(grid, original)
    return {"header": original, "grid": grid, "sheets": raw["sheets"], "sheet": raw["sheet"],
            "delimiter": raw.get("delimiter"), "title_rows": titles, "blank_rows": blank,
            "row_numbers": row_numbers, "header_row": numbers[0], "row_kind": raw.get("row_kind") or "row",
            "stray": stray, "totals": totals, "column_letters": letters, "unnamed_columns": notes}


def _standardize(table):
    """Standardizing stage: column names, types, numeric/boolean twins, quality report."""

    original, grid = table["header"], table["grid"]
    width = len(original)
    columns = _headers(original)
    types = [_infer([row[i] for row in grid]) for i in range(width)]

    derived, skipped = _derive(columns, types, grid)

    documents, rows_kept, ranges_kept = [], [], []
    numbers = table.get("row_numbers") or [None] * len(grid)
    ranges = table.get("source_ranges") or [None] * len(grid)
    for r, row in enumerate(grid):
        doc = {}
        for column, kind, value in zip(columns, types, row):
            converted = _convert(value, kind)
            if converted is not None:
                doc[column] = converted
        if doc:
            for extra in derived:
                value = extra["values"][r]
                if value is not None:
                    doc[extra["name"]] = value
            documents.append(doc)
            rows_kept.append(numbers[r])
            ranges_kept.append(ranges[r])

    letters = table.get("column_letters") or [table_structure.column_letter(i) for i in range(width)]
    column_sources = table.get("column_sources") or []
    column_info = [
        {"name": name, "original": orig, "type": kind, "source_column": letters[i] if i < len(letters) else None,
         "filled": sum(1 for row in grid if row[i] != "")}
        for i, (name, orig, kind) in enumerate(zip(columns, original, types))
    ]
    for i, sources in enumerate(column_sources):
        if sources and i < len(column_info):
            column_info[i]["sources"] = sources  # {table title: column letter in the file}
    quality = quality_report(column_info, grid, derived, skipped)
    for extra in derived:
        column_info.append({"name": extra["name"], "original": f"derived from {extra['source']}",
                            "type": extra["type"], "derived_from": extra["source"],
                            "filled": sum(1 for v in extra["values"] if v is not None)})
    return {
        "columns": column_info,
        "documents": documents,
        "source_rows": rows_kept,
        "row_kind": table.get("row_kind") or "row",
        "header_row": table.get("header_row"),
        "sheets": table["sheets"],
        "sheet": table["sheet"],
        "quality": quality,
        "report": processing_report(table, columns, original, types, derived, quality, len(documents)),
        "section": table.get("section"),
        "tables": table.get("tables"),
        "structure": table.get("structure"),
        "source_ranges": ranges_kept if table.get("source_ranges") else None,
    }


# --------------------------------------------------
# Catalog
# --------------------------------------------------

def _meta_by_name():
    return {doc["name"]: doc for doc in datasets.find({}, {"_id": 0})}


def _iso(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return value


def _public_meta(doc):
    if not doc:
        return None
    return {
        "label": doc.get("label"),
        "description": doc.get("description", ""),
        "filename": doc.get("filename"),
        "sheet": doc.get("sheet"),
        "uploaded_by": doc.get("uploaded_by"),
        "uploaded_at": _iso(doc.get("uploaded_at")),
        "rows": doc.get("rows"),
        "quality": doc.get("quality"),
        "temporary": bool(doc.get("temporary")),
        "visibility": doc.get("visibility", "everyone"),
        "expires_at": _iso(doc.get("expires_at")) if doc.get("temporary") else None,
        "section": doc.get("section"),
        "format": doc.get("format"),
        "version": doc.get("version"),
        "has_original": doc.get("original_file_id") is not None,
    }


def catalog():
    """Every collection (including those in projects that are switched off), for admins."""

    schema = get_schema(all_collections=True)
    meta = _meta_by_name()
    extra = project_store.tags_by_collection()
    off = disabled_collections()
    every = business_collection_names(include_disabled=True, scoped=False)
    collections = []
    for name in sorted(set(schema) | {n for n in meta if n in every}):
        fields = schema.get(name, {})
        info = meta.get(name)
        tagging = extra.get(name) or {}
        collections.append({
            "name": name,
            "documents": db[name].estimated_document_count(),
            "source": "upload" if info else "sample",
            "project": tagging.get("project"),
            "tags": tagging.get("tags") or [],
            "category": tagging.get("category"),
            "active": name not in off,
            "dataset": _public_meta(info),
            "fields": [{"name": field, "type": details.get("type"),
                        "samples": redact_pii([{field: value} for value in details.get("sample_values", [])])}
                       for field, details in fields.items()],
        })
    return {"collections": collections}


@router.get("")
def get_catalog(admin=Depends(permissions.require("datasets:read", session_only=True))):
    """Collections and fields the chatbot can read (PII-masked samples).

    Administrators see every collection. Other users see only the datasets in
    projects they may use, so restricted or switched-off projects stay hidden.
    """

    purge_expired()
    full = catalog()
    for item in full["collections"]:
        item["can_manage"] = bool(item["dataset"]) and can_manage(admin, item["dataset"])
    if permissions.has(admin, "datasets:manage"):
        return full
    allowed = project_store.allowed_collections(admin)
    return {"collections": [c for c in full["collections"] if c["name"] in allowed]}


def can_manage(user, dataset_doc):
    """May replace, append, edit, share or delete (see ``projects.can_manage_dataset``)."""

    return project_store.can_manage_dataset(user, dataset_doc)


def _can_see(actor, doc):
    """May ``actor`` know this upload exists? (owner, admin, shared, or via a project)."""

    if actor is None or _visible_to(actor, doc):
        return True
    return doc["name"] in project_store.allowed_collections(actor)


def _check_name(name, mode, actor=None):
    if not NAME_PATTERN.match(name or ""):
        raise _bad("bad_name", "Use 2-48 lowercase letters, digits or _, starting with a letter.")
    if name in INTERNAL_COLLECTIONS or name.startswith(("app_", "system")) or name.endswith("__staging"):
        raise _bad("bad_name", "That name is reserved by the application.")
    exists = name in db.list_collection_names()
    uploaded = datasets.find_one({"name": name})
    if exists and not uploaded:
        raise _bad("name_taken", f"'{name}' is a built-in collection and cannot be replaced. Pick another name.", 409)
    if uploaded and not _can_see(actor, uploaded):
        # Someone else's private dataset: do not reveal that it exists.
        raise _bad("name_unavailable", NAME_UNAVAILABLE, 409)
    if uploaded and mode == "create":
        raise _bad("name_taken", f"A dataset called '{name}' already exists. Choose Replace or Append.", 409)
    return exists


async def _read(file: UploadFile):
    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise _bad("too_large", f"Files up to {MAX_FILE_BYTES // (1024 * 1024)} MB are supported.", 413)
    return content


@router.post("/preview")
async def preview(
    file: UploadFile = File(...),
    sheet: str | None = Form(None),
    admin=Depends(permissions.require("datasets:create", session_only=True)),
):
    """Parse the file and show what would be imported, without writing anything."""

    content = await _read(file)
    parsed = parse_upload(file.filename, content, sheet or None)
    suggested = suggested_name(file.filename, parsed["sheet"], parsed["sheets"])
    sections = section_previews(file.filename, content, sheet or None, parsed)
    if parsed.get("tables"):
        suggested = section_prefix(file.filename, parsed["sheet"], parsed["sheets"])
    existing = datasets.find_one({"name": suggested}, {"_id": 0, "name": 1, "uploaded_by": 1, "visibility": 1})
    taken = bool(existing) or suggested in db.list_collection_names()
    return {
        "filename": file.filename,
        "suggested_name": suggested,
        "suggested_tags": suggested_tags(parsed["sheet"], parsed["sheets"]),
        # Another user's private dataset is not mentioned (the upload says "not available").
        "exists": taken and (not existing or _can_see(admin, existing)),
        "rows": len(parsed["documents"]),
        "columns": parsed["columns"],
        "sheets": parsed["sheets"],
        "sheet": parsed["sheet"],
        "quality": parsed["quality"],
        "report": parsed["report"],
        "preview": parsed["documents"][:PREVIEW_ROWS],
        # Full-screen workspace: more rows, each with the row number it has in the file.
        "workspace_rows": parsed["documents"][:WORKSPACE_ROWS],
        "workspace_row_numbers": (parsed.get("source_rows") or [])[:WORKSPACE_ROWS],
        "row_kind": parsed.get("row_kind"),
        "header_row": parsed.get("header_row"),
        "semantic": semantic_mapping.suggest(parsed["columns"], parsed["documents"]),
        "semantic_fields": semantic_mapping.SEMANTIC_CHOICES,
        # Several independent tables in one sheet: shown one by one, stored as ONE long table.
        "section": parsed.get("section"),
        "sections": sections,
        "tables": parsed.get("tables"),
        "layout": (parsed.get("structure") or {}).get("log") or [],
    }


SECTION_PREVIEW_ROWS = 5


def section_prefix(filename, sheet, sheets):
    """'hr_software_counts_20261203.csv' -> 'hr_software_counts' (a trailing date stamp is dropped)."""

    return re.sub(r"_\d{6,}$", "", suggested_name(filename, sheet, sheets)) or "dataset"


def table_shape(columns, documents, tables=None):
    """What one record of the table is: an individual record, or a summary row per label.

    A table with exactly one label column whose values are all different and
    only number columns besides it is a summary (pre-aggregated) table, e.g.
    one row per country with company and contact counts. Its rows are not
    individual companies, so names of companies can never come from it.
    """

    dims, measures = _roles(columns)
    shape = {"kind": "records", "dimensions": dims, "measures": measures}
    if tables:
        # Several count tables in one long table: one row per (type, name).
        return {**shape, "kind": "summary", "dimension": "name", "partition": "type",
                "types": [t["type"] for t in tables]}
    if len(dims) == 1 and measures and documents:
        labels = [doc.get(dims[0]) for doc in documents if doc.get(dims[0]) not in (None, "")]
        if labels and len(labels) == len(documents) and len(set(map(str, labels))) == len(labels):
            shape.update(kind="summary", dimension=dims[0])
    return shape


def _roles(columns):
    """Dimensions (labels to group by) and measures (numbers to add up) of a parsed table."""

    dims = [c["name"] for c in columns if c["type"] in ("str", "date", "bool") and not c.get("derived_from")]
    measures = [c["name"] for c in columns if c["type"] in ("int", "float") and not c.get("derived_from")]
    return dims, measures


def section_previews(filename, content, sheet, first=None):
    """Every independent table of the sheet, parsed on its own, for the upload preview.

    ``None`` when the sheet is one plain table. ``first`` is the already parsed
    upload, reused when it is that very table.
    """

    structure = (first or {}).get("structure")
    if not structure:
        return None
    raw = _read_file(filename, content, sheet)
    out = []
    for item in structure["sections"]:
        parsed = first if first and (first.get("section") or {}).get("id") == item["id"] else \
            _standardize(_extract_table(raw, item["id"]))
        dims, measures = _roles(parsed["columns"])
        out.append({**item,
                    "columns": parsed["columns"], "dimensions": dims, "measures": measures,
                    "quality": {k: parsed["quality"].get(k) for k in ("score", "completeness", "missing_values",
                                                                       "duplicate_rows")},
                    "issues": parsed["quality"].get("issues") or [],
                    "preview": redact_pii(parsed["documents"][:SECTION_PREVIEW_ROWS]),
                    "preview_row_numbers": (parsed.get("source_rows") or [])[:SECTION_PREVIEW_ROWS]})
    return out


def _sheet_words(sheet):
    """'2_Insurance' -> 'insurance', '5_Banking, Financial' -> 'banking_financial'."""

    return snake(re.sub(r"^\s*\d+\s*[_.)-]\s*", "", sheet or ""), "sheet")


def suggested_name(filename, sheet, sheets):
    """One collection per industry sheet: 'vaf_samples' + '_insurance'."""

    base = dataset_name(filename)
    if not sheet or len(sheets or []) < 2:
        return base
    stem = "_".join(base.split("_")[:2])
    return f"{stem}_{_sheet_words(sheet)}"[:48].rstrip("_")


def suggested_tags(sheet, sheets):
    if not sheet or len(sheets or []) < 2:
        return []
    return [_sheet_words(sheet).replace("_", "-")[:32]]


@router.post("/upload", status_code=201)
async def upload(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    label: str | None = Form(None),
    description: str = Form(""),
    sheet: str | None = Form(None),
    mode: str = Form("create"),
    project: str | None = Form(None),
    tags: str = Form(""),
    temporary: bool = Form(False),
    visibility: str | None = Form(None),
    allow_duplicate: bool = Form(False),
    column_map: str | None = Form(None),
    semantic_map: str | None = Form(None),
    section: str | None = Form(None),
    admin=Depends(permissions.require("datasets:create", session_only=True)),
):
    """Import one file (or sheet) as a queryable collection, optionally into a project.

    A sheet that holds several independent tables (side by side or stacked,
    see ``backend/table_structure.py``) is stored as **one dataset**, a long
    table with the columns Type | Name | measures (``_long_table``), unless
    ``section`` names a single table to import alone.

    ``column_map`` (JSON, optional): {detected column: field name, or "" to
    leave it out}, from the mapping step of the upload (see apply_column_map).

    ``temporary=true`` is "use without saving": the data can be queried right
    away and is deleted automatically after TEMPORARY_HOURS unless kept.

    ``semantic_map`` (JSON, optional): {detected column: meaning} reviewed in
    the import workspace; the stored mapping is then marked confirmed.
    """

    purge_expired()
    return import_file(file.filename, await _read(file), actor=admin, name=name, label=label,
                       description=description, sheet=sheet, mode=mode, project=project, tags=tags,
                       temporary=temporary, visibility=visibility, allow_duplicate=allow_duplicate,
                       section=section if section not in ("", "all") else None,
                       column_map=parse_column_map(column_map),
                       semantic_map=semantic_mapping.parse_semantic_map(semantic_map))


def content_hash(content, sheet=None, section=None):
    """Identity of an import: the file bytes plus the worksheet (and table) read from it."""

    digest = hashlib.sha256(content)
    digest.update(b"\x00sheet:" + (sheet or "").encode("utf-8"))
    if section:
        digest.update(b"\x00section:" + str(section).encode("utf-8"))
    return digest.hexdigest()


def _visible_to(actor, doc):
    return can_manage(actor, doc) or doc.get("visibility") == "everyone"


def find_duplicate(content_sha256, name, mode, actor):
    """The dataset this exact content is already loaded into, if the actor can see it.

    * create / replace: a live dataset whose current version has this content.
    * append: any earlier import of this content into the same dataset
      (appending the same file twice would double-count every row).
    Datasets the actor may not see are ignored, so this never reveals them.
    """

    if mode == "append":
        if versions.find_one({"name": name, "content_sha256": content_sha256}, {"_id": 1}):
            return name
        return None
    for doc in datasets.find({"content_sha256": content_sha256}, {"name": 1, "uploaded_by": 1, "visibility": 1}):
        if mode == "replace" and doc["name"] == name:
            continue  # refreshing a dataset with the same file is harmless
        if _visible_to(actor, doc):
            return doc["name"]
    return None


def import_file(filename, content, actor, name=None, label=None, description="", sheet=None,
                mode="create", project=None, tags="", temporary=False, visibility=None,
                allow_duplicate=False, retry_of=None, column_map=None, semantic_map=None, section=None):
    """Parse, validate and store one sheet (or one table of a sheet, ``section``). Shared by the upload API, retries and scripts.

    Safe by construction: the target project and name are checked before
    anything is written, rows go into a staging collection first, and the
    live collection is swapped in only once every row is stored, so a failed
    import never leaves a half-written or empty dataset behind.

    The uploaded bytes are kept unchanged (``data_pipeline.store_original``)
    and the run is recorded as a job with a status per stage, so a failure
    says where it stopped and can be retried.
    """

    if mode not in {"create", "replace", "append"}:
        raise _bad("bad_request", "mode must be create, replace or append.")
    if not permissions.has(actor, "datasets:create"):
        raise _bad("forbidden", "Your role cannot upload datasets.", 403)
    if visibility is not None and visibility not in VISIBILITIES:
        raise _bad("bad_request", "visibility must be private or everyone.")
    if visibility == "everyone" and not permissions.has(actor, "datasets:share"):
        raise _bad("forbidden", "Your role cannot share datasets with everyone.", 403)
    if project and not permissions.has(actor, "projects:manage"):
        raise _bad("forbidden", "Only data managers and administrators can add datasets to a project.", 403)
    target_project = None
    if project:
        target_project = project_store.projects.find_one({"_id": project}, {"_id": 1, "name": 1})
        if not target_project:
            raise _bad("project_not_found", "The selected project does not exist.", 404)
    if not content:
        raise _bad("bad_file", "The file is empty.")
    if len(content) > MAX_FILE_BYTES:
        raise _bad("too_large", f"Files up to {MAX_FILE_BYTES // (1024 * 1024)} MB are supported.", 413)

    params = {"name": (name or "").strip().lower() or None, "label": label, "description": description,
              "sheet": sheet, "mode": mode, "project": project, "tags": tags, "temporary": bool(temporary),
              "visibility": visibility, "column_map": column_map, "semantic_map": semantic_map,
              "section": section}
    file_id, raw_sha = data_pipeline.store_original(filename, content, actor["username"])
    job = data_pipeline.Job.start(owner=actor["username"], filename=filename, file_id=file_id, sha=raw_sha,
                                  size=len(content), params=params, retry_of=retry_of)
    suffix = (filename or "").rsplit(".", 1)[-1].lower()[:8] if "." in (filename or "") else ""
    product_analytics.capture("file_processing_started", actor["username"], {
        "format": suffix, "size_kb": round(len(content) / 1024), "mode": mode, "temporary": bool(temporary),
        "attempt": job.doc.get("attempt")})
    try:
        result = _run_import(job, filename, content, actor, name=name, label=label, description=description,
                             sheet=sheet, mode=mode, target_project=target_project, project=project, tags=tags,
                             temporary=temporary, visibility=visibility, allow_duplicate=allow_duplicate,
                             file_id=file_id, column_map=column_map, semantic_map=semantic_map,
                             section=section)
    except BaseException as error:  # noqa: BLE001 - recorded, then re-raised unchanged
        job.fail(error)
        failure = job.doc.get("error") or {}
        product_analytics.capture("file_processing_failed", actor["username"], {
            "format": job.doc.get("format") or suffix, "stage": failure.get("stage"),
            "error_code": failure.get("code"), "http_status": failure.get("http_status"),
            "duration_ms": job.doc.get("duration_ms"), "attempt": job.doc.get("attempt")})
        _audit(actor, "dataset.import_failed", job.doc.get("dataset") or filename,
               {"filename": filename, "stage": job.stage_name, "job": job.id,
                "code": (job.doc.get("error") or {}).get("code")}, outcome="failure")
        raise
    job.complete(result["name"], {"rows_imported": result["rows_imported"], "version": result["version"]})
    report = result.get("report") or {}
    product_analytics.capture("file_processing_completed", actor["username"], {
        "format": result.get("format"), "rows": result["rows_imported"], "columns": report.get("columns"),
        "sheets": report.get("sheets"), "missing_values": report.get("missing_values"),
        "duplicate_rows": report.get("duplicate_rows"), "duration_ms": job.doc.get("duration_ms"),
        "mode": mode, "attempt": job.doc.get("attempt")})
    result["job_id"] = job.id
    return result


def _run_import(job, filename, content, actor, *, name, label, description, sheet, mode, target_project,
                project, tags, temporary, visibility, allow_duplicate, file_id, column_map=None, semantic_map=None,
                section=None):
    with job.stage("validating"):
        detected = data_pipeline.detect_format(filename, content)
        job.set(format=detected["format"])
    with job.stage("processing"):
        raw = _read_file(filename, content, sheet or None)
    with job.stage("extracting"):
        table = _extract_table(raw, section)
    with job.stage("standardizing"):
        standard = _standardize(table)
        if section and (column_map or semantic_map):
            # One table of a multi-table file: the mapping was made for all of them together.
            known = {c["name"] for c in standard["columns"]}
            column_map = {k: v for k, v in (column_map or {}).items() if k in known} or None
            semantic_map = {k: v for k, v in (semantic_map or {}).items() if k in known} or None
        parsed = apply_column_map(standard, column_map)
    with job.stage("saving"):
        result = _save_import(filename, content, actor, parsed, name=name, label=label, description=description,
                              mode=mode, target_project=target_project, project=project, tags=tags,
                              temporary=temporary, visibility=visibility, allow_duplicate=allow_duplicate,
                              file_id=file_id, detected=detected, job=job)
    try:
        saved = semantic_mapping.save_for_import(result["name"], parsed, result["version"], actor["username"],
                                                 semantic_map=semantic_map, column_map=column_map)
        result["mapping"] = {"mapping_version": saved["mapping_version"], "status": saved["status"],
                             "needs_review": saved["summary"].get("needs_review", 0)}
    except Exception:  # noqa: BLE001 - the data is stored; the mapping can be computed again later
        logger.warning("semantic mapping for %s failed", result["name"], exc_info=True)
        result["mapping"] = None
    return result


def _save_import(filename, content, actor, parsed, *, name, label, description, mode, target_project, project,
                 tags, temporary, visibility, allow_duplicate, file_id, detected, job):
    default = (section_prefix(filename, parsed["sheet"], parsed["sheets"]) if parsed.get("tables")
               else suggested_name(filename, parsed["sheet"], parsed["sheets"]))
    name = (name or default).strip().lower()
    job.set(dataset=name)
    _check_name(name, mode, actor)
    existing = datasets.find_one({"name": name})
    if existing and not can_manage(actor, existing):
        # Only reached for a dataset the actor can already see (shared or via a project).
        raise _bad("forbidden", f"'{name}' belongs to another user. Pick another name.", 403)
    if (not existing and not permissions.has(actor, "usage:unlimited")
            and datasets.count_documents({"uploaded_by": actor["username"]}) >= MAX_USER_DATASETS):
        raise _bad("quota", f"You can keep up to {MAX_USER_DATASETS} datasets. Delete one first.", 409)
    if visibility is None:
        # Private by default for everyone; sharing is the uploader's explicit choice.
        visibility = (existing or {}).get("visibility") or DEFAULT_VISIBILITY
    documents = parsed["documents"]
    if not documents:
        raise _bad("bad_file", "No rows with values were found.")
    section = parsed.get("section")
    sha = content_hash(content, parsed["sheet"], section["id"] if section else None)
    duplicate = None if allow_duplicate else find_duplicate(sha, name, mode, actor)
    if duplicate:
        message = (f"This file was already appended to '{duplicate}'. Appending it again would count every row twice."
                   if mode == "append" else
                   f"This exact file{' and sheet' if parsed['sheet'] else ''}{' and table' if section else ''} "
                   f"is already loaded as '{duplicate}'.")
        raise HTTPException(status_code=409, detail={
            "code": "duplicate_import", "message": message + " Tick 'import anyway' to load it again.",
            "dataset": duplicate})

    last = versions.find_one({"name": name}, {"version": 1}, sort=[("version", -1)])
    version = ((last or {}).get("version") or ((existing or {}).get("version") or (1 if existing else 0))) + 1
    collection = db[name]
    if mode == "append":
        for start in range(0, len(documents), BATCH):
            collection.insert_many(documents[start:start + BATCH], ordered=False)
    else:
        staging = db[f"{name}__staging"]
        staging.drop()
        try:
            for start in range(0, len(documents), BATCH):
                staging.insert_many(documents[start:start + BATCH], ordered=False)
            staging.rename(name, dropTarget=True)
        except Exception:
            staging.drop()
            raise

    _record_source_rows(name, version, parsed, replace=mode != "append")
    now = datetime.now(timezone.utc)
    total = collection.count_documents({})
    clean_label = (label or "").strip()[:80] or " ".join(
        w.upper() if w in table_structure.ABBREVIATIONS else w.capitalize() for w in name.split("_") if w)
    datasets.update_one(
        {"name": name},
        {
            "$set": {
                "label": clean_label,
                "description": (description or "").strip()[:500],
                "filename": filename,
                "sheet": parsed["sheet"],
                "columns": [{"name": c["name"], "type": c["type"], "original": c.get("original") or c["name"],
                             "source_column": c.get("source_column")}
                            for c in parsed["columns"]],
                # Which table of the sheet this is, when the sheet holds several (lineage).
                "section": section,
                "shape": table_shape(parsed["columns"], documents, parsed.get("tables")),
                "tables": parsed.get("tables"),
                "rows": total,
                "row_kind": parsed.get("row_kind"),
                "quality": parsed["quality"],
                "report": parsed["report"],
                "uploaded_by": (existing or {}).get("uploaded_by") or actor["username"],
                "uploaded_at": now,
                "visibility": visibility,
                "version": version,
                "content_sha256": sha,
                "original_file_id": file_id,
                "format": detected["format"],
                "last_job": job.id,
            },
            "$setOnInsert": {"name": name, "created_at": now},
        },
        upsert=True,
    )
    if temporary:
        datasets.update_one({"name": name}, {"$set": {"temporary": True,
                                                      "expires_at": now + timedelta(hours=TEMPORARY_HOURS)}})
    else:
        datasets.update_one({"name": name}, {"$unset": {"temporary": "", "expires_at": ""}})
    clean_tags = project_store._clean_tags(tags.split(",")) if tags else []
    if clean_tags:
        project_store.catalog_meta.update_one({"_id": name}, {"$set": {"tags": clean_tags}}, upsert=True)
    invalidate_caches()
    if target_project:
        project_store.assign(target_project["_id"], [name])
    versions.insert_one({
        "name": name, "version": version, "mode": mode, "content_sha256": sha,
        "filename": filename, "sheet": parsed["sheet"], "section": section,
        "rows_imported": len(documents), "rows_total": total,
        "columns": [{"name": c["name"], "type": c["type"]} for c in parsed["columns"]],
        "imported_by": actor["username"], "imported_at": now,
        "file_id": file_id, "format": detected["format"], "job_id": job.id,
    })
    _audit(actor, "dataset.upload", name,
           {"filename": filename, "sheet": parsed["sheet"], "rows": len(documents), "mode": mode,
            "columns": len(parsed["columns"]), "project": project, "tags": clean_tags, "temporary": temporary})
    return {
        "name": name,
        "label": clean_label,
        "rows_imported": len(documents),
        "rows_total": total,
        "columns": parsed["columns"],
        "quality": parsed["quality"],
        "report": parsed["report"],
        "project": target_project["_id"] if target_project else None,
        "tags": clean_tags,
        "mode": mode,
        "temporary": temporary,
        "expires_hours": TEMPORARY_HOURS if temporary else None,
        "visibility": visibility,
        "version": version,
        "content_sha256": sha,
        "format": detected["format"],
        "section": section,
    }


# --------------------------------------------------
# Processing jobs, originals, original vs standardized
# --------------------------------------------------

def _record_source_rows(name, version, parsed, replace):
    """Remember which file row each stored record came from (``app_dataset_rows``).

    Uses the ``_id`` values MongoDB assigned on insert, so nothing is added
    to the records themselves and no reader of the dataset changes.
    """

    numbers = parsed.get("source_rows") or []
    if replace:
        source_rows.delete_many({"d": name})
    batch = []
    spans = parsed.get("source_ranges") or [None] * len(numbers)
    for doc, number, span in zip(parsed["documents"], numbers, spans):
        if number is None or "_id" not in doc:
            continue
        ref = {"_id": doc["_id"], "d": name, "v": version, "r": number, "s": parsed.get("sheet")}
        if span:
            ref["c"] = span  # column range of the table this record came from
        batch.append(ref)
        if len(batch) >= BATCH:
            source_rows.insert_many(batch, ordered=False)
            batch = []
    if batch:
        source_rows.insert_many(batch, ordered=False)


def source_row_refs(name, ids):
    """{record id: {"row", "sheet", "version"}} for stored records of an uploaded dataset."""

    if not ids:
        return {}
    found = {}
    for ref in source_rows.find({"_id": {"$in": list(ids)}, "d": name}):
        found[ref["_id"]] = {"row": ref.get("r"), "sheet": ref.get("s"), "version": ref.get("v"),
                             "columns": ref.get("c")}
    return found


def _job_query(user, dataset=None, status=None):
    query = {} if permissions.has(user, "datasets:manage") else {"owner": user["username"]}
    if dataset:
        query["dataset"] = str(dataset)[:60]
    if status:
        if status not in data_pipeline.STATUSES:
            raise _bad("bad_request", "Unknown status.")
        query["status"] = status
    return query


@router.get("/jobs")
def list_jobs(dataset: str | None = None, status: str | None = None, limit: int = 30,
              user=Depends(permissions.require("datasets:create", session_only=True))):
    """Recent imports: own jobs, or every job for people who manage all datasets."""

    limit = max(1, min(100, limit))
    cursor = data_pipeline.import_jobs.find(_job_query(user, dataset, status)).sort("created_at", -1).limit(limit)
    return {"jobs": [data_pipeline.public_job(doc) for doc in cursor],
            "statuses": [{"id": s, "label": data_pipeline.STAGE_LABELS[s]} for s in data_pipeline.STATUSES]}


class RetryOptions(BaseModel):
    allow_duplicate: bool = False


@router.post("/jobs/{job_id}/retry", status_code=201)
def retry_job(job_id: str, payload: RetryOptions | None = None,
              user=Depends(permissions.require("datasets:create", session_only=True))):
    """Run a failed import again, from the original file stored when it was uploaded."""

    job = data_pipeline.import_jobs.find_one({"_id": str(job_id)[:64], **_job_query(user)})
    if not job:
        raise _bad("not_found", "Import not found.", 404)
    if job.get("status") != "failed":
        raise _bad("not_failed", "Only a failed import can be retried.", 409)
    if job.get("retried_by"):
        raise _bad("already_retried", "This import was already retried. Retry the newest attempt instead.", 409)
    content = data_pipeline.read_original(job.get("file_id"))
    if content is None:
        raise _bad("original_missing", "The original file is no longer stored. Upload it again.", 410)
    params = job.get("params") or {}
    purge_expired()
    try:
        result = import_file(job.get("filename") or "upload", content, actor=user, name=params.get("name"),
                             label=params.get("label"), description=params.get("description") or "",
                             sheet=params.get("sheet"), mode=params.get("mode") or "create",
                             project=params.get("project"), tags=params.get("tags") or "",
                             temporary=bool(params.get("temporary")), visibility=params.get("visibility"),
                             allow_duplicate=bool(payload and payload.allow_duplicate), retry_of=job["_id"],
                             column_map=params.get("column_map"), semantic_map=params.get("semantic_map"),
                             section=params.get("section"))
    finally:
        newest = data_pipeline.import_jobs.find_one({"retry_of": job["_id"]}, {"_id": 1}, sort=[("created_at", -1)])
        if newest:
            data_pipeline.import_jobs.update_one({"_id": job["_id"]}, {"$set": {"retried_by": newest["_id"]}})
    _audit(user, "dataset.import_retry", result["name"], {"job": job["_id"], "new_job": result.get("job_id")})
    return result


def _readable(name, user):
    doc = datasets.find_one({"name": name})
    if not doc or not _can_see(user, doc):
        raise _bad("not_found", "Dataset not found.", 404)
    return doc


@router.get("/{name}/original")
def download_original(name: str, version: int | None = None,
                      user=Depends(permissions.require("datasets:read", session_only=True))):
    """The uploaded file, byte for byte (current version unless ``version`` is given)."""

    doc = _readable(name, user)
    if not (can_manage(user, doc) or permissions.has(user, "exports:create")):
        raise permissions.forbidden("Your role cannot download files.")
    file_id = doc.get("original_file_id")
    if version is not None:
        record = versions.find_one({"name": name, "version": int(version)}, {"file_id": 1})
        file_id = (record or {}).get("file_id")
    content = data_pipeline.read_original(file_id) if file_id is not None else None
    if content is None:
        raise _bad("original_missing", "No original file is stored for this version (it was imported before "
                                       "originals were kept).", 404)
    info = data_pipeline.original_info(file_id) or {}
    filename = re.sub(r'[^A-Za-z0-9._ -]', "_", info.get("filename") or doc.get("filename") or f"{name}.dat")[:120]
    fmt = doc.get("format") if version is None else None
    _audit(user, "dataset.export", name, {"original": True, "version": version or doc.get("version"),
                                          "bytes": len(content)})
    return Response(content, media_type=data_pipeline.MIME.get(fmt or "", "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "X-Content-Type-Options": "nosniff"})


COMPARE_ROWS = 25


@router.get("/{name}/compare")
def compare(name: str, rows: int = 10, user=Depends(permissions.require("datasets:read", session_only=True))):
    """The first rows of the original file next to the same rows as stored (standardized).

    Original cells are shown as written in the file; the standardized side is
    what the chatbot queries: cleaned column names, typed values and the
    derived ``_num`` / ``_flag`` columns. Personal data is masked on both sides.
    """

    doc = _readable(name, user)
    rows = max(1, min(COMPARE_ROWS, rows))
    original = None
    content = data_pipeline.read_original(doc["original_file_id"]) if doc.get("original_file_id") is not None else None
    if content is not None:
        table = _extract_table(_read_file(doc.get("filename") or "", content, doc.get("sheet")),
                               (doc.get("section") or {}).get("id"))
        original = {
            "columns": table["header"],
            "rows": redact_pii([dict(zip(table["header"], row)) for row in table["grid"][:rows]]),
            "row_count": len(table["grid"]),
            "filename": doc.get("filename"),
            "sheet": doc.get("sheet"),
            "format": doc.get("format"),
        }
    columns = doc.get("columns") or []
    stored = list(db[name].find({}, {"_id": 0}).limit(rows))
    return {
        "name": name,
        "label": doc.get("label"),
        "version": doc.get("version"),
        # Appending adds rows from other files: the first rows are then not all from this file.
        "appended": versions.count_documents({"name": name, "mode": "append"}) > 0,
        "original": original,
        "standardized": {"columns": columns, "rows": redact_pii(stored), "row_count": doc.get("rows")},
    }


@router.get("/{name}/view")
def view_file(name: str, sheet: str | None = None, page: int = 1, size: int = 100, sort: int | None = None,
              desc: bool = False, q: str | None = None,
              user=Depends(permissions.require("datasets:read", session_only=True))):
    """The original file as a spreadsheet grid, one page of one sheet at a time.

    Cells stay in their original rows and columns. Workbooks keep their
    sheets, formulas, merged cells, widths and basic formatting (see
    ``backend/file_view.py`` for what is and is not shown). Personal data is
    masked exactly as in query results. Whoever may download the original (its
    managers, and roles with ``exports:create``) sees every sheet of the
    workbook; other readers see only the sheet this dataset was imported from.
    """

    from backend import file_view  # local import: file_view imports this module

    doc = _readable(name, user)
    file_id = doc.get("original_file_id")
    if file_id is None:
        raise _bad("original_missing", "No original file is stored for this dataset (it was imported before "
                                       "originals were kept).", 404)
    every_sheet = can_manage(user, doc) or permissions.has(user, "exports:create")
    only = None if every_sheet or not doc.get("sheet") else [doc["sheet"]]
    book = file_view.load(file_id, doc.get("filename") or "", doc.get("format"),
                          lambda: data_pipeline.read_original(file_id), only=only)
    result = file_view.page(book, sheet=sheet or doc.get("sheet"), page_number=page,
                            size=size, sort=sort, descending=desc, query=q, allowed_sheets=only)
    result.update({
        "name": name,
        "label": doc.get("label"),
        "filename": doc.get("filename"),
        "format": doc.get("format"),
        "version": doc.get("version"),
        "dataset_sheet": doc.get("sheet"),
        "can_download": every_sheet,
        "report": doc.get("report"),
    })
    return result


class DatasetPatch(BaseModel):
    label: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    visibility: str | None = Field(default=None, pattern="^(private|everyone)$")


def _uploaded(name, user=None):
    """The upload record, if ``user`` may manage it (404 hides others' private data)."""

    doc = datasets.find_one({"name": name})
    if not doc:
        raise _bad("not_found", "Only uploaded datasets can be changed here.", 404)
    if user is not None and not can_manage(user, doc):
        if name in project_store.allowed_collections(user):
            raise _bad("forbidden", "Only the owner or an administrator can change this dataset.", 403)
        raise _bad("not_found", "Only uploaded datasets can be changed here.", 404)
    return doc


@router.patch("/{name}")
def update_dataset(name: str, payload: DatasetPatch, admin=Depends(permissions.require("datasets:update", session_only=True))):
    current = _uploaded(name, admin)
    changes = {key: value.strip() for key, value in payload.model_dump(exclude_none=True).items()}
    if changes.get("visibility") == "everyone" and current.get("visibility") != "everyone":
        permissions.check(admin, "datasets:share", "Your role cannot share datasets with everyone.")
    if changes:
        datasets.update_one({"name": name}, {"$set": changes})
        if "visibility" in changes:
            invalidate_project_cache()
            clear_schema_cache()
        _audit(admin, "dataset.update", name, changes)
    return {"name": name, "dataset": _public_meta(datasets.find_one({"name": name}))}


@router.post("/{name}/keep")
def keep_dataset(name: str, admin=Depends(permissions.require("datasets:update", session_only=True))):
    """Turn a "use without saving" upload into a saved dataset."""

    _uploaded(name, admin)
    datasets.update_one({"name": name}, {"$unset": {"temporary": "", "expires_at": ""}})
    _audit(admin, "dataset.keep", name, {})
    return {"name": name, "dataset": _public_meta(datasets.find_one({"name": name}))}


@router.get("/{name}/versions")
def dataset_versions(name: str, user=Depends(permissions.require("datasets:read", session_only=True))):
    """Import history of one dataset: every version, file, sheet, rows and who loaded it."""

    doc = datasets.find_one({"name": name})
    if not doc or not _visible_to(user, doc):
        raise _bad("not_found", "Dataset not found.", 404)
    history = []
    for v in versions.find({"name": name}, {"_id": 0}).sort("version", -1).limit(100):
        v["imported_at"] = _iso(v.get("imported_at"))
        v["content_sha256"] = (v.get("content_sha256") or "")[:16]
        v["columns"] = len(v.get("columns") or [])
        # The stored original is reached through /original?version=N, never by its internal id.
        v["has_original"] = v.pop("file_id", None) is not None
        history.append(v)
    return {"name": name, "label": doc.get("label"), "current_version": doc.get("version") or 1,
            "versions": history}


@router.delete("/{name}")
def delete_dataset(name: str, admin=Depends(permissions.require("datasets:delete", session_only=True))):
    doc = _uploaded(name, admin)
    _remove_dataset(name)
    _audit(admin, "dataset.delete", name, {"rows": doc.get("rows"), "filename": doc.get("filename")})
    return {"deleted": name}


def uploaded_names():
    try:
        return set(datasets.distinct("name"))
    except Exception:  # noqa: BLE001 - MongoDB down: callers handle it
        return set()
