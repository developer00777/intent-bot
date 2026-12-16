"""Source traceability for internal data answers.

For every executed query this records which approved datasets were read
(name, label, version, file, worksheet, who imported it and when), the
columns and filters used, and a plain statement of the calculation. The
result is attached to the ``query_mongodb`` tool result so the query
inspector can show it, and each part is labelled with its trust level:

* ``verified``  - read from approved internal data by a validated query
* ``external``  - published web information (web research lane)
* ``ai``        - wording written by the language model

Source rows: for uploaded datasets every stored record remembers the file
row it came from (``data_catalog.source_rows``). ``source_records`` runs the
query's own leading filter again (read-only, time-limited) and reports the
real row numbers of the matching records. When that is not possible (built-in
data, a filter on computed fields, data imported before row tracking) it
says why instead of inventing row numbers.
"""

from backend.config import settings
from backend.db import db, read_db

TRUST_LABELS = {
    "verified": "Verified internal data",
    "external": "External published information",
    "ai": "AI-written explanation",
}

_OPS = {
    "$sum": "sum", "$avg": "average", "$min": "minimum", "$max": "maximum", "$count": "count",
    "$first": "first value", "$last": "last value", "$addToSet": "distinct values", "$push": "list",
    "$stdDevPop": "standard deviation", "$stdDevSamp": "standard deviation", "$median": "median",
}


def datasets_in(query):
    """Every collection a validated query reads, main collection first."""

    if not isinstance(query, dict):
        return []
    names = []
    if isinstance(query.get("collection"), str):
        names.append(query["collection"])
    for stage in query.get("pipeline") or []:
        if not isinstance(stage, dict):
            continue
        lookup = stage.get("$lookup")
        if isinstance(lookup, dict) and isinstance(lookup.get("from"), str):
            names.append(lookup["from"])
        union = stage.get("$unionWith")
        if isinstance(union, str):
            names.append(union)
        elif isinstance(union, dict) and isinstance(union.get("coll"), str):
            names.append(union["coll"])
    seen = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def _fields_in(value, out):
    if isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
        out.add(value[1:].split(".")[0])
    elif isinstance(value, dict):
        for key, inner in value.items():
            if not key.startswith("$"):
                out.add(key.split(".")[0])
            _fields_in(inner, out)
    elif isinstance(value, list):
        for inner in value:
            _fields_in(inner, out)


def columns_used(query):
    out = set()
    if not isinstance(query, dict):
        return []
    for key in ("filters", "filter", "query"):
        _fields_in(query.get(key), out)
    for key in ("field", "fields", "sort", "projection"):
        value = query.get(key)
        if isinstance(value, str):
            out.add(value.split(".")[0])
        elif isinstance(value, list):
            out.update(str(v).split(".")[0] for v in value)
        elif isinstance(value, dict):
            out.update(str(k).split(".")[0] for k in value)
    for stage in query.get("pipeline") or []:
        if isinstance(stage, dict):
            for op, body in stage.items():
                if op in {"$lookup", "$unionWith", "$limit", "$skip", "$count"}:
                    continue
                if op == "$group" and isinstance(body, dict):
                    _fields_in(body.get("_id"), out)
                    for name, acc in body.items():
                        if name != "_id":
                            _fields_in(acc, out)
                else:
                    _fields_in(body, out)
    # Names the pipeline itself creates ($group outputs, $addFields, $project
    # expressions, $lookup "as") are results, not source columns.
    created = set()
    for stage in query.get("pipeline") or []:
        if not isinstance(stage, dict):
            continue
        if isinstance(stage.get("$group"), dict):
            created.update(k for k in stage["$group"] if k != "_id")
        for op in ("$addFields", "$set"):
            if isinstance(stage.get(op), dict):
                created.update(stage[op])
        if isinstance(stage.get("$project"), dict):
            created.update(k for k, v in stage["$project"].items() if not isinstance(v, (bool, int)))
        if isinstance(stage.get("$lookup"), dict) and stage["$lookup"].get("as"):
            created.add(stage["$lookup"]["as"])
        if isinstance(stage.get("$count"), str):
            created.add(stage["$count"])
    out -= created
    out.discard("_id")
    return sorted(c for c in out if c)


def filters_applied(query):
    if not isinstance(query, dict):
        return []
    found = []
    for key in ("filters", "filter", "query"):
        if isinstance(query.get(key), dict) and query[key]:
            found.append(query[key])
    for stage in query.get("pipeline") or []:
        if isinstance(stage, dict) and isinstance(stage.get("$match"), dict) and stage["$match"]:
            found.append(stage["$match"])
    return found


def calculation(query):
    """One plain sentence describing the computation (for the inspector)."""

    if not isinstance(query, dict):
        return ""
    op = query.get("operation") or "find"
    coll = query.get("collection") or "the dataset"
    if op == "count":
        return f"Counted the matching records in {coll}."
    if op == "distinct":
        return f"Listed the distinct values of {query.get('field')} in {coll}."
    parts = []
    for stage in query.get("pipeline") or []:
        if not isinstance(stage, dict):
            continue
        if "$match" in stage:
            parts.append("filtered the records")
        if isinstance(stage.get("$group"), dict):
            group = stage["$group"]
            key = group.get("_id")
            by = (key[1:] if isinstance(key, str) and key.startswith("$")
                  else ", ".join(v[1:] for v in key.values() if isinstance(v, str) and v.startswith("$"))
                  if isinstance(key, dict) else "all records")
            aggs = []
            for name, acc in group.items():
                if name == "_id" or not isinstance(acc, dict):
                    continue
                for fn, arg in acc.items():
                    label = _OPS.get(fn, fn.strip("$"))
                    if fn == "$sum" and arg == 1:
                        aggs.append(f"count ({name})")
                    else:
                        aggs.append(f"{label} of {arg[1:] if isinstance(arg, str) and arg.startswith('$') else arg} ({name})")
            parts.append(f"grouped by {by or 'all records'} computing {', '.join(aggs) or 'groups'}")
        if "$sort" in stage:
            parts.append("sorted the result")
        if "$limit" in stage:
            parts.append(f"kept the first {stage['$limit']}")
        if "$lookup" in stage:
            parts.append(f"joined {stage['$lookup'].get('from')}")
        if "$unionWith" in stage:
            parts.append("combined another dataset")
    if not parts:
        return f"Read records from {coll}."
    sentence = f"From {coll}: " + "; ".join(parts) + "."
    return sentence[0].upper() + sentence[1:]


def dataset_record(name):
    """Identity of one dataset: catalog metadata plus live row count."""

    meta = db["app_datasets"].find_one({"name": name}, {"_id": 0, "quality": 0, "report": 0}) or {}
    try:
        rows = db[name].estimated_document_count()
    except Exception:  # noqa: BLE001
        rows = None
    uploaded = meta.get("uploaded_at")
    return {
        "name": name,
        "label": meta.get("label") or name.replace("_", " ").title(),
        "version": meta.get("version") or (1 if meta else None),
        "source": "upload" if meta else "seeded collection",
        "filename": meta.get("filename"),
        "sheet": meta.get("sheet"),
        # The table of the sheet this dataset is, when the sheet holds several.
        "section": ({k: (meta.get("section") or {}).get(k) for k in ("id", "title", "range", "header_row")}
                    if meta.get("section") else None),
        "shape": meta.get("shape"),
        "source_columns": {c["name"]: c["source_column"] for c in meta.get("columns") or []
                           if c.get("source_column")},
        "imported_by": meta.get("uploaded_by"),
        "imported_at": uploaded.isoformat() if hasattr(uploaded, "isoformat") else uploaded,
        "content_sha256": (meta.get("content_sha256") or "")[:16] or None,
        "rows": rows,
        "row_kind": meta.get("row_kind"),
        "mapping": _mapping_ref(name),
        "original_columns": {c["name"]: c["original"] for c in meta.get("columns") or []
                             if c.get("original") and c.get("original") != c["name"]},
    }


def _mapping_ref(name):
    try:
        from backend import semantic_mapping

        doc = semantic_mapping.latest(name)
    except Exception:  # noqa: BLE001 - provenance never fails on a missing mapping store
        return None
    if not doc:
        return None
    return {"mapping_version": doc.get("mapping_version"), "status": doc.get("status")}


SAMPLE_SOURCE_ROWS = 20
_ROW_WORD = {"row": "worksheet row", "line": "line", "record": "record"}


def leading_filter(query):
    """(filter on stored records, exact) for the records a query reads from its main collection.

    ``exact`` is False when a later filter (after grouping) narrows the
    result further: the rows found are then the ones the calculation read,
    not only the ones shown. None when the filter uses computed fields.
    """

    if not isinstance(query, dict):
        return None, False
    op = query.get("operation") or "find"
    if op in ("find", "count", "distinct"):
        filters = query.get("filters") or {}
        return (filters if isinstance(filters, dict) else None), True
    clauses, exact, leading = [], True, True
    for stage in query.get("pipeline") or []:
        if not isinstance(stage, dict) or len(stage) != 1:
            return None, False
        (op_name, body), = stage.items()
        if op_name == "$match" and leading:
            if not isinstance(body, dict):
                return None, False
            if body:
                clauses.append(body)
            continue
        if op_name in ("$sort", "$limit", "$skip", "$project", "$group", "$count", "$sortByCount", "$facet",
                       "$bucket", "$bucketAuto", "$unwind", "$addFields", "$set", "$lookup", "$unionWith"):
            leading = False
            continue
        if op_name == "$match":
            exact = False  # filters a computed result: the rows below are what the calculation read
            continue
        leading = False
    if not clauses:
        return {}, exact
    return (clauses[0] if len(clauses) == 1 else {"$and": clauses}), exact


def source_records(query, limit=SAMPLE_SOURCE_ROWS):
    """Real file row numbers of the records a query read (uploaded datasets only)."""

    name = query.get("collection") if isinstance(query, dict) else None
    if not isinstance(name, str):
        return {"available": False, "reason": "No dataset was read."}
    meta = db["app_datasets"].find_one({"name": name}, {"_id": 0, "sheet": 1, "filename": 1, "row_kind": 1})
    if not meta:
        return {"available": False, "reason": "Built-in collection: it has no source file, so no file rows exist."}
    filters, exact = leading_filter(query)
    if filters is None:
        return {"available": False, "reason": "The filter uses computed values, so source rows cannot be "
                                              "listed exactly. The dataset and columns above still apply."}
    collection = read_db[name]
    total = collection.count_documents(filters, maxTimeMS=settings.mongo_max_time_ms)
    ids = [doc["_id"] for doc in collection.find(filters, {"_id": 1}, limit=limit,
                                                 max_time_ms=settings.mongo_max_time_ms)]
    from backend import data_catalog  # local: data_catalog is a large module with its own imports

    refs = data_catalog.source_row_refs(name, ids)
    if ids and not refs:
        return {"available": False, "matching_records": total,
                "reason": "This dataset was imported before row tracking was added. Import it again to get "
                          "row references."}
    kind = meta.get("row_kind") or "row"
    rows = sorted(ref["row"] for ref in refs.values() if ref.get("row") is not None)
    sheet = next((ref.get("sheet") for ref in refs.values() if ref.get("sheet")), None) or meta.get("sheet")
    return {
        "available": True,
        "filename": meta.get("filename"),
        "sheet": sheet,
        "row_kind": kind,
        "row_word": _ROW_WORD.get(kind, "row"),
        "matching_records": total,
        "rows": rows,
        "shown": len(rows),
        "exact": exact,
        "scope": ("records that passed the query's filters" if filters else "every record of the dataset")
                 + ("" if exact else " (the result was narrowed further after the calculation)"),
    }


def explanation(record, columns, source):
    """One plain sentence: where the result came from."""

    if not record:
        return ""
    parts = [f"Calculated from the {'uploaded ' if record.get('filename') else ''}dataset "
             f"'{record.get('label') or record.get('name')}'"]
    if record.get("filename"):
        parts.append(f"file {record['filename']}")
    if record.get("sheet"):
        parts.append(f"worksheet {record['sheet']}")
    if record.get("section"):
        parts.append(f"table '{record['section']['title']}' (columns {record['section']['range']})")
    originals = record.get("original_columns") or {}
    if columns:
        shown = [originals.get(c, c) for c in columns[:6]]
        parts.append("using the column(s) " + ", ".join(shown))
    text = ", ".join(parts)
    if source and source.get("available"):
        text += (f", from {source['matching_records']:,} source record(s)"
                 + (f" (e.g. {source['row_word']}s {', '.join(str(r) for r in source['rows'][:5])})"
                    if source.get("rows") else ""))
    if record.get("version"):
        text += f"; dataset version {record['version']}"
    return text + "."


def query_fingerprint(query):
    """Stable identifier of a query (same query -> same id), for tracing a result back to it."""

    import hashlib
    import json

    try:
        text = json.dumps(query, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(query)
    return "q_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build(query, rows_returned=None, truncated=False):
    """Provenance for one executed, validated query."""

    records = [dataset_record(name) for name in datasets_in(query)]
    columns = columns_used(query)
    try:
        rows = source_records(query)
    except Exception as error:  # noqa: BLE001 - reporting only
        rows = {"available": False, "reason": f"Source rows could not be read ({type(error).__name__})."}
    return {
        "trust": "verified",
        "trust_label": TRUST_LABELS["verified"],
        "datasets": records,
        "columns": columns,
        "source_rows": rows,
        "explanation": explanation(records[0] if records else None, columns, rows),
        "query_id": query_fingerprint(query),
        "filters": filters_applied(query),
        "calculation": calculation(query),
        "rows_returned": rows_returned,
        "truncated": truncated,
        "note": ("Numbers come from this query's result. The explanation around them is AI-written; "
                 "check that the columns and filters match what you meant."),
    }
