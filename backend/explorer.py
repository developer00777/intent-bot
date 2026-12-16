"""Data explorer: browse every row of a dataset, profile it, edit it safely, export it.

Every endpoint first checks that the dataset is one the caller may read
(``projects.allowed_collections``: project access, ON/OFF switch, private
uploads), and answers 404 otherwise so nothing leaks about other users' data.

    GET    /api/explorer/datasets                -> readable datasets with row counts and permissions
    GET    /api/explorer/{name}/rows             -> one page of rows (search, filters, sort, columns)
    GET    /api/explorer/{name}/profile          -> per-column profile (type, fill rate, distinct, top values, stats)
    GET    /api/explorer/{name}/export           -> CSV or Excel of the current view (same filters)
    PATCH  /api/explorer/{name}/rows/{row_id}    -> edit one cell (owner or admin, uploads only)
    GET    /api/explorer/{name}/history          -> recent cell edits
    POST   /api/explorer/{name}/undo             -> revert the most recent edit (or a given one)

Safety rules:

* Reads use the read-only connection; filters are built server-side from a
  small operator list on known columns, never from raw MongoDB JSON.
* Only uploaded datasets can be edited, and only by their owner or an admin.
  The built-in sample collections are read-only. Every edit stores the old
  value in ``app_dataset_edits`` so it can be undone, and is audit-logged.
* Personal data (e-mail, phone, names...) is masked for viewers who cannot
  manage the dataset, exactly as in chat answers. Those viewers also cannot
  search, filter or sort on a personal-data column (``guardrails.is_pii_field``):
  counting matches for "email starts with a" would reveal the masked values.
* Exports neutralise spreadsheet formulas (CSV/formula injection).
"""

import csv
import io
import json
import re
import statistics
from collections import Counter
from datetime import date, datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend import projects as project_store
from backend import permissions
from backend.admin import _audit
from backend.auth import require_user
from backend.data_catalog import _MONEY_FIELD, can_manage, datasets, parse_amount
from backend.db import db, read_db
from backend.guardrails import is_pii_field, redact_pii
from backend.schema_discovery import get_schema

router = APIRouter(prefix="/api/explorer", tags=["explorer"])

edits = db["app_dataset_edits"]

MAX_PAGE_SIZE = 500
MAX_EXPORT_ROWS = 100_000
PROFILE_SAMPLE = 20_000
MAX_FILTERS = 20
FILTER_OPS = {"eq", "ne", "contains", "not_contains", "starts", "ends", "gt", "gte", "lt", "lte",
              "empty", "not_empty", "in"}
SAFE_FIELD = re.compile(r"^[^$.\x00][^\x00]{0,127}$")


def ensure_indexes():
    edits.create_index([("dataset", 1), ("at", -1)])


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# --------------------------------------------------
# Access
# --------------------------------------------------

def _access(user, name):
    """(dataset_doc_or_None, can_edit) for a dataset ``user`` may read; 404 otherwise."""

    if name not in project_store.allowed_collections(user):
        raise _bad("not_found", "That dataset does not exist or you do not have access to it.", 404)
    doc = datasets.find_one({"name": name})
    return doc, bool(doc) and can_manage(user, doc)


def _columns(name, doc):
    """Ordered [{name, type}] from the upload record, else from schema discovery."""

    cols = []
    seen = set()
    for column in (doc or {}).get("columns") or []:
        if column.get("name") not in seen:
            cols.append({"name": column["name"], "type": column.get("type") or "str"})
            seen.add(column["name"])
    schema = get_schema(all_collections=True).get(name, {})
    for field, details in schema.items():
        if field not in seen and field != "_id":
            cols.append({"name": field, "type": _schema_type(details.get("type"))})
            seen.add(field)
    for column in cols:
        column["pii"] = is_pii_field(column["name"])
        column["derived"] = column["name"].endswith(("_num", "_flag")) and column["name"].rsplit("_", 1)[0] in seen
    return cols


def _schema_type(kind):
    kind = str(kind or "").lower()
    if kind in {"int", "float", "bool", "date", "datetime", "str"}:
        return kind
    if kind in {"double", "decimal", "number"}:
        return "float"
    if kind in {"long", "integer"}:
        return "int"
    if kind in {"boolean"}:
        return "bool"
    return "str"


# --------------------------------------------------
# Filtering
# --------------------------------------------------

def _coerce(value, kind):
    if value is None or value == "":
        return None
    if kind in {"int", "float"}:
        try:
            number = float(str(value).replace(",", ""))
        except ValueError:
            return str(value)
        return int(number) if kind == "int" and number.is_integer() else number
    if kind == "bool":
        text = str(value).strip().lower()
        if text in {"true", "yes", "y", "1"}:
            return True
        if text in {"false", "no", "n", "0"}:
            return False
    return value


def _build_match(columns, q=None, filters=None, protect_pii=False):
    """MongoDB filter from the search box and the filter list.

    ``protect_pii`` (viewers who see masked values): free-text search skips
    personal-data columns and a filter on one is refused, so matches cannot
    be used to recover what the masking hides.
    """

    by_name = {c["name"]: c for c in columns}
    searchable = [c for c in columns if not (protect_pii and is_pii_field(c["name"]))]
    clauses = []
    if q:
        text = str(q).strip()[:200]
        if text:
            pattern = {"$regex": re.escape(text), "$options": "i"}
            ors = [{c["name"]: pattern} for c in searchable if c["type"] in {"str", "date", "datetime"}]
            try:
                number = float(text.replace(",", ""))
                ors += [{c["name"]: number} for c in searchable if c["type"] in {"int", "float"}]
            except ValueError:
                pass
            clauses.append({"$or": ors} if ors else {"_id": None})
    for item in (filters or [])[:MAX_FILTERS]:
        if not isinstance(item, dict):
            raise _bad("bad_filter", "Each filter needs column, op and value.")
        column, op, value = item.get("column"), item.get("op", "eq"), item.get("value")
        if column not in by_name or op not in FILTER_OPS:
            raise _bad("bad_filter", f"Unknown column or operator in filter: {column} {op}.")
        if protect_pii and is_pii_field(column):
            raise _bad("pii_filter", f"'{column}' holds personal data and cannot be filtered on.")
        kind = by_name[column]["type"]
        if op == "empty":
            clauses.append({"$or": [{column: {"$exists": False}}, {column: None}, {column: ""}]})
        elif op == "not_empty":
            clauses.append({column: {"$exists": True, "$nin": [None, ""]}})
        elif op in {"contains", "not_contains", "starts", "ends"}:
            text = re.escape(str(value or "")[:200])
            regex = {"contains": text, "not_contains": text, "starts": f"^{text}", "ends": f"{text}$"}[op]
            condition = {"$regex": regex, "$options": "i"}
            clauses.append({column: {"$not": condition} if op == "not_contains" else condition})
        elif op == "in":
            values = value if isinstance(value, list) else [value]
            clauses.append({column: {"$in": [_coerce(v, kind) for v in values[:200]]}})
        else:
            mongo_op = {"eq": "$eq", "ne": "$ne", "gt": "$gt", "gte": "$gte", "lt": "$lt", "lte": "$lte"}[op]
            clauses.append({column: {mongo_op: _coerce(value, kind)}})
    if not clauses:
        return {}
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def _check_sort(sort, can_edit):
    """Sorting by a masked column would reveal the order of its hidden values."""

    if sort and not can_edit and is_pii_field(sort):
        raise _bad("pii_filter", f"'{sort}' holds personal data and cannot be sorted on.")


def _parse_filters(raw):
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        raise _bad("bad_filter", "filters must be a JSON list.") from None
    if not isinstance(parsed, list):
        raise _bad("bad_filter", "filters must be a JSON list.")
    return parsed


def _jsonable(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, float) and value != value:  # NaN
        return None
    return value


def _rows_out(raw_rows, mask):
    rows = []
    for doc in raw_rows:
        rid = str(doc.pop("_id", ""))
        rows.append({"_rid": rid, **{k: _jsonable(v) for k, v in doc.items()}})
    if mask:
        rows = redact_pii(rows)
    return rows


# --------------------------------------------------
# Endpoints
# --------------------------------------------------

@router.get("/datasets")
def list_datasets(user=Depends(permissions.require("datasets:read"))):
    allowed = project_store.allowed_collections(user)
    meta = {doc["name"]: doc for doc in datasets.find({"name": {"$in": sorted(allowed)}})}
    tagging = project_store.tags_by_collection()
    out = []
    for name in sorted(allowed):
        doc = meta.get(name)
        info = tagging.get(name) or {}
        out.append({
            "name": name,
            "label": (doc or {}).get("label") or name.replace("_", " ").title(),
            "rows": read_db[name].estimated_document_count(),
            "columns": len((doc or {}).get("columns") or []) or len(get_schema(all_collections=True).get(name, {})),
            "source": "upload" if doc else "sample",
            "filename": (doc or {}).get("filename"),
            "sheet": (doc or {}).get("sheet"),
            # A long table of several count tables: its Type values (quick filters in the explorer).
            "types": [t["type"] for t in (doc or {}).get("tables") or []],
            "owner": (doc or {}).get("uploaded_by"),
            "visibility": (doc or {}).get("visibility", "everyone") if doc else "everyone",
            "uploaded_at": _jsonable((doc or {}).get("uploaded_at")),
            "project": info.get("project"),
            "tags": info.get("tags") or [],
            "can_edit": bool(doc) and can_manage(user, doc),
            "quality_score": ((doc or {}).get("quality") or {}).get("score"),
            "temporary": bool((doc or {}).get("temporary")),
            "expires_at": _jsonable((doc or {}).get("expires_at")) if (doc or {}).get("temporary") else None,
        })
    return {"datasets": out}


@router.get("/{name}/rows")
def rows(
    name: str,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    sort: str | None = None,
    dir: str = Query("asc", pattern="^(asc|desc)$"),
    q: str | None = Query(None, max_length=200),
    filters: str | None = Query(None, max_length=8000),
    user=Depends(require_user),
):
    doc, can_edit = _access(user, name)
    columns = _columns(name, doc)
    match = _build_match(columns, q, _parse_filters(filters), protect_pii=not can_edit)
    collection = read_db[name]
    total_all = collection.estimated_document_count()
    total = collection.count_documents(match, maxTimeMS=10_000) if match else total_all
    if sort and sort not in {c["name"] for c in columns}:
        raise _bad("bad_sort", f"Unknown sort column '{sort}'.")
    _check_sort(sort, can_edit)
    order = [(sort, 1 if dir == "asc" else -1), ("_id", 1)] if sort else [("_id", 1)]
    cursor = collection.find(match, sort=order, skip=(page - 1) * size, limit=size, max_time_ms=10_000)
    return {
        "dataset": name,
        "label": (doc or {}).get("label") or name.replace("_", " ").title(),
        "columns": columns,
        "rows": _rows_out(list(cursor), mask=not can_edit),
        "total": total,
        "total_unfiltered": total_all,
        "page": page,
        "size": size,
        "pages": max(1, -(-total // size)),
        "can_edit": can_edit,
        "masked": not can_edit,
        "source": "upload" if doc else "sample",
    }


SHEET_ROWS = 5000


@router.get("/{name}/sheet")
def sheet(name: str, user=Depends(require_user)):
    """A file with several count tables, laid out the way the raw file was: side by side.

    The dataset is stored as one structured table (Type | Name | counts);
    this view puts each Type back into its own block of columns (e.g.
    Tech Installed | Companies | Contacts, then Industry | Companies |
    Contacts ...), in file order, with clean headers and typed numbers.
    """

    doc, can_edit = _access(user, name)
    tables = (doc or {}).get("tables") or []
    if not tables:
        raise _bad("not_structured", "This dataset is a single table; use the rows view.")
    columns = [c for c in _columns(name, doc) if c["name"] not in ("type", "name") and not c.get("derived")]
    originals = {c["name"]: c.get("original") for c in (doc or {}).get("columns") or []}
    blocks = []
    for table in tables:
        docs = list(read_db[name].find({"type": table["type"]}, {"_id": 0}, sort=[("_id", 1)],
                                       limit=SHEET_ROWS, max_time_ms=10_000))
        docs = [{k: _jsonable(v) for k, v in d.items()} for d in docs]
        if not can_edit:
            docs = redact_pii(docs)
        used = [c for c in columns if any(d.get(c["name"]) not in (None, "") for d in docs)]
        blocks.append({
            "type": table["type"],
            "range": table.get("range"),
            "headers": [table["type"]] + [originals.get(c["name"]) or c["name"] for c in used],
            "fields": ["name"] + [c["name"] for c in used],
            "kinds": ["str"] + [c["type"] for c in used],
            "rows": [[d.get(f) for f in ["name"] + [c["name"] for c in used]] for d in docs],
        })
    return {"dataset": name, "label": (doc or {}).get("label") or name, "filename": (doc or {}).get("filename"),
            "blocks": blocks, "rows": max((len(b["rows"]) for b in blocks), default=0)}


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


@router.get("/{name}/profile")
def profile(name: str, user=Depends(permissions.require("datasets:read"))):
    doc, can_edit = _access(user, name)
    columns = _columns(name, doc)
    collection = read_db[name]
    total = collection.count_documents({})
    sample = list(collection.find({}, {"_id": 0}, limit=PROFILE_SAMPLE, max_time_ms=15_000))
    n = len(sample)
    out = []
    for column in columns:
        field = column["name"]
        values = [row.get(field) for row in sample]
        filled = [v for v in values if v not in (None, "")]
        numbers = [x for x in (_number(v) for v in filled) if x is not None]
        counts = Counter(str(v) for v in filled)
        info = {
            "name": field,
            "type": column["type"],
            "pii": column["pii"],
            "derived": column["derived"],
            "filled": len(filled),
            "missing": n - len(filled),
            "fill_rate": round(len(filled) / n, 4) if n else 0,
            "distinct": len(counts),
            "unique": bool(filled) and len(counts) == len(filled),
            "top": [] if column["pii"] and not can_edit else
                   [{"value": value, "count": count} for value, count in counts.most_common(6)],
        }
        if numbers and len(numbers) >= max(1, len(filled) // 2) and not (column["pii"] and not can_edit):
            ordered = sorted(numbers)
            q1, q3 = _quantile(ordered, 0.25), _quantile(ordered, 0.75)
            iqr = q3 - q1
            outliers = sum(1 for x in numbers if x < q1 - 1.5 * iqr or x > q3 + 1.5 * iqr) if iqr else 0
            info["stats"] = {
                "min": ordered[0], "max": ordered[-1], "mean": round(statistics.fmean(numbers), 4),
                "median": _quantile(ordered, 0.5), "q1": q1, "q3": q3,
                "std": round(statistics.pstdev(numbers), 4) if len(numbers) > 1 else 0,
                "sum": round(sum(numbers), 4), "outliers": outliers,
                "histogram": _histogram(ordered),
            }
        out.append(info)
    issues = []
    for info in out:
        if info["filled"] == 0:
            issues.append({"column": info["name"], "kind": "empty", "message": f"{info['name']} has no values."})
        elif info["fill_rate"] < 0.5:
            issues.append({"column": info["name"], "kind": "sparse",
                           "message": f"{info['name']} is only {round(info['fill_rate'] * 100)}% filled."})
        if info.get("stats", {}).get("outliers"):
            issues.append({"column": info["name"], "kind": "outliers",
                           "message": f"{info['name']} has {info['stats']['outliers']} outlier values (1.5×IQR rule)."})
    return {
        "dataset": name,
        "rows": total,
        "profiled_rows": n,
        "sampled": n < total,
        "columns": out,
        "issues": issues,
        "quality": (doc or {}).get("quality"),
    }


def _quantile(ordered, q):
    if not ordered:
        return None
    position = (len(ordered) - 1) * q
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 4)


def _histogram(ordered, bins=12):
    low, high = ordered[0], ordered[-1]
    if high == low:
        return [{"from": low, "to": high, "count": len(ordered)}]
    width = (high - low) / bins
    counts = [0] * bins
    for x in ordered:
        counts[min(int((x - low) / width), bins - 1)] += 1
    return [{"from": round(low + i * width, 4), "to": round(low + (i + 1) * width, 4), "count": c}
            for i, c in enumerate(counts)]


def _safe_cell(value):
    """Text a spreadsheet will not run as a formula (CSV / formula injection)."""

    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    text = value if isinstance(value, str) else json.dumps(_jsonable(value)) if isinstance(value, (dict, list)) \
        else str(_jsonable(value))
    return f"'{text}" if re.match(r"^[=+\-@\t\r]", text) else text


@router.get("/{name}/export")
def export(
    name: str,
    format: str = Query("csv", pattern="^(csv|xlsx)$"),
    sort: str | None = None,
    dir: str = Query("asc", pattern="^(asc|desc)$"),
    q: str | None = Query(None, max_length=200),
    filters: str | None = Query(None, max_length=8000),
    columns: str | None = Query(None, max_length=8000),
    user=Depends(permissions.require("exports:create")),
):
    doc, can_edit = _access(user, name)
    all_columns = _columns(name, doc)
    names = [c["name"] for c in all_columns]
    if columns:
        wanted = [c for c in columns.split(",") if c in names]
        names = wanted or names
    match = _build_match(all_columns, q, _parse_filters(filters), protect_pii=not can_edit)
    if sort and sort not in {c["name"] for c in all_columns}:
        raise _bad("bad_sort", f"Unknown sort column '{sort}'.")
    _check_sort(sort, can_edit)
    order = [(sort, 1 if dir == "asc" else -1), ("_id", 1)] if sort else [("_id", 1)]
    raw = list(read_db[name].find(match, {"_id": 0}, sort=order, limit=MAX_EXPORT_ROWS, max_time_ms=30_000))
    if not can_edit:
        raw = redact_pii(raw)
    _audit(user, "dataset.export", name, {"format": format, "rows": len(raw), "filtered": bool(match)})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(names)
        for row in raw:
            writer.writerow([_safe_cell(row.get(n)) for n in names])
        data = ("﻿" + buffer.getvalue()).encode("utf-8")
        media, ext = "text/csv; charset=utf-8", "csv"
    else:
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        sheet = book.create_sheet(name[:31])
        sheet.append(names)
        for row in raw:
            sheet.append([_safe_cell(row.get(n)) for n in names])
        out = io.BytesIO()
        book.save(out)
        data = out.getvalue()
        media, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    return StreamingResponse(
        iter([data]), media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}_{stamp}.{ext}"'},
    )


# --------------------------------------------------
# Editing
# --------------------------------------------------

class CellEdit(BaseModel):
    column: str
    value: str | int | float | bool | None = None


def _object_id(row_id):
    try:
        return ObjectId(row_id)
    except (InvalidId, TypeError):
        raise _bad("not_found", "Row not found.", 404) from None


def _typed(value, kind):
    """Value converted to the column's type; raises a 422 when it does not fit."""

    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if kind in {"int", "float"}:
        if isinstance(value, bool):
            raise _bad("bad_value", "Expected a number.", 422)
        try:
            number = float(str(value).replace(",", "").strip())
        except ValueError:
            raise _bad("bad_value", f"'{value}' is not a number.", 422) from None
        if kind == "int":
            if not number.is_integer():
                raise _bad("bad_value", f"'{value}' is not a whole number.", 422)
            return int(number)
        return number
    if kind == "bool":
        coerced = _coerce(value, "bool")
        if not isinstance(coerced, bool):
            raise _bad("bad_value", "Expected yes/no or true/false.", 422)
        return coerced
    if kind in {"date", "datetime"}:
        text = str(value).strip()
        try:
            datetime.fromisoformat(text)
        except ValueError:
            raise _bad("bad_value", "Expected a date like 2027-08-01.", 422) from None
        return text
    text = str(value)
    if len(text) > 5000:
        raise _bad("bad_value", "Text is limited to 5,000 characters.", 422)
    return text


def _apply(name, oid, column, value, twins):
    """Write one cell (and refresh its _num/_flag twin). Returns the stored row."""

    sets, unsets = {}, {}
    if value is None:
        unsets[column] = ""
    else:
        sets[column] = value
    if f"{column}_num" in twins:
        number = parse_amount(value, bool(_MONEY_FIELD.search(column)))[0] if isinstance(value, str) else None
        (sets if number is not None else unsets)[f"{column}_num"] = number if number is not None else ""
    if f"{column}_flag" in twins:
        flag = None
        if isinstance(value, str):
            word = value.strip().lower().split(" ")[0]
            flag = True if word == "yes" else False if word == "no" else None
        (sets if flag is not None else unsets)[f"{column}_flag"] = flag if flag is not None else ""
    update = {}
    if sets:
        update["$set"] = sets
    if unsets:
        update["$unset"] = unsets
    db[name].update_one({"_id": oid}, update)
    return db[name].find_one({"_id": oid})


@router.patch("/{name}/rows/{row_id}")
def edit_cell(name: str, row_id: str, payload: CellEdit, user=Depends(permissions.require("datasets:update"))):
    doc, can_edit = _access(user, name)
    if not doc:
        raise _bad("read_only", "Built-in datasets are read-only. Upload a copy to edit it.", 403)
    if not can_edit:
        raise _bad("forbidden", "Only the owner or an administrator can edit this dataset.", 403)
    columns = {c["name"]: c for c in _columns(name, doc)}
    column = columns.get(payload.column)
    if not column or not SAFE_FIELD.match(payload.column):
        raise _bad("bad_column", f"Unknown column '{payload.column}'.", 422)
    if column["derived"]:
        raise _bad("bad_column", "Derived columns update automatically; edit the source column instead.", 422)
    oid = _object_id(row_id)
    current = db[name].find_one({"_id": oid})
    if current is None:
        raise _bad("not_found", "Row not found.", 404)
    value = _typed(payload.value, column["type"])
    old = current.get(payload.column)
    if old == value:
        return {"row": _rows_out([current], mask=False)[0], "changed": False}
    twins = {c for c in columns if c.startswith(f"{payload.column}_")}
    snapshot = {key: current.get(key) for key in [payload.column, *twins]}
    updated = _apply(name, oid, payload.column, value, twins)
    now = datetime.now(timezone.utc)
    record = {"dataset": name, "row_id": row_id, "column": payload.column, "old": _jsonable(old),
              "new": _jsonable(value), "snapshot": _jsonable(snapshot), "user": user["username"],
              "at": now, "undone": False}
    record_id = edits.insert_one(record).inserted_id
    datasets.update_one({"name": name}, {"$set": {"edited_at": now, "edited_by": user["username"]},
                                         "$inc": {"edits": 1}})
    _audit(user, "dataset.edit_cell", name, {"row": row_id, "column": payload.column})
    return {"row": _rows_out([updated], mask=False)[0], "changed": True, "edit_id": str(record_id)}


def _edit_out(item):
    return {"id": str(item["_id"]), "row_id": item["row_id"], "column": item["column"], "old": item.get("old"),
            "new": item.get("new"), "user": item.get("user"), "at": _jsonable(item.get("at")),
            "undone": bool(item.get("undone"))}


@router.get("/{name}/history")
def history(name: str, limit: int = Query(50, ge=1, le=200), user=Depends(permissions.require("datasets:read"))):
    _, can_edit = _access(user, name)
    if not can_edit:
        return {"edits": []}
    return {"edits": [_edit_out(item) for item in edits.find({"dataset": name}, sort=[("at", -1)], limit=limit)]}


class UndoRequest(BaseModel):
    edit_id: str | None = None


@router.post("/{name}/undo")
def undo(name: str, payload: UndoRequest | None = None, user=Depends(permissions.require("datasets:update"))):
    doc, can_edit = _access(user, name)
    if not doc or not can_edit:
        raise _bad("forbidden", "Only the owner or an administrator can undo edits.", 403)
    query = {"dataset": name, "undone": False}
    if payload and payload.edit_id:
        query["_id"] = _object_id(payload.edit_id)
    item = edits.find_one(query, sort=[("at", -1)])
    if not item:
        raise _bad("nothing_to_undo", "There is no edit to undo.", 404)
    oid = _object_id(item["row_id"])
    snapshot = item.get("snapshot") or {item["column"]: item.get("old")}
    sets = {k: v for k, v in snapshot.items() if v is not None}
    unsets = {k: "" for k, v in snapshot.items() if v is None}
    update = {}
    if sets:
        update["$set"] = sets
    if unsets:
        update["$unset"] = unsets
    if db[name].update_one({"_id": oid}, update).matched_count == 0:
        raise _bad("not_found", "The edited row no longer exists.", 404)
    edits.update_one({"_id": item["_id"]}, {"$set": {"undone": True, "undone_by": user["username"],
                                                     "undone_at": datetime.now(timezone.utc)}})
    _audit(user, "dataset.undo_edit", name, {"row": item["row_id"], "column": item["column"]})
    row = db[name].find_one({"_id": oid})
    return {"undone": _edit_out({**item, "undone": True}), "row": _rows_out([row], mask=False)[0]}
