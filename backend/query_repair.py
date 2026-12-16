"""Repair common query-shape mistakes and explain validator rejections.

The model that writes MongoDB queries often produces a query that is *almost*
right: a ``find`` with a ``sort``/``limit`` key, an ``aggregate`` with
top-level ``filters``, ``"desc"`` instead of ``-1``, or a field written as
``Employees`` when the collection stores ``employees``. The validator
rightly rejects all of these, and before this module the retry only heard
"query validation failed", so it often failed the same way twice and the user
saw "I couldn't answer this from the database".

Two helpers fix that without loosening any security rule:

* ``normalize_query`` rewrites a query into an equivalent, stricter shape.
  Its output still goes through ``validator.validate_query`` unchanged, so
  nothing it produces can bypass the allowlist.
* ``explain_rejection`` returns a short, specific reason for a rejected
  query (unknown field with close matches, disallowed stage, bad sort
  direction...). The retry prompt gets that reason instead of a bare
  "failed".
"""

import copy
import difflib
import re

from backend import validator

META_KEYS = {"explanation", "reasoning", "description", "note", "notes", "title", "comment", "thought"}
FILTER_ALIASES = ("filter", "query", "match", "where")
OPERATION_ALIASES = {
    "countdocuments": "count", "count_documents": "count", "estimateddocumentcount": "count",
    "findone": "find", "find_one": "find", "aggregation": "aggregate", "pipeline": "aggregate",
}
SORT_WORDS = {"asc": 1, "ascending": 1, "desc": -1, "descending": -1}
# Stages after which the documents no longer have the collection's original fields.
RESHAPING_STAGES = {"$group", "$project", "$replaceRoot", "$sortByCount", "$bucket", "$bucketAuto",
                    "$count", "$facet", "$unset"}


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


class _FieldFixer:
    """Maps near-miss field names (case, spaces, punctuation) to real ones."""

    def __init__(self, fields):
        self.fields = set(fields or ())
        by_norm = {}
        for field in self.fields:
            by_norm.setdefault(_norm(field), []).append(field)
        self.by_norm = {key: names[0] for key, names in by_norm.items() if len(names) == 1}
        self.fixes = {}

    def fix(self, path, defined=()):
        if not isinstance(path, str) or not path or path.startswith("$"):
            return path
        root, dot, rest = path.partition(".")
        if root in self.fields or root in defined or root == "_id":
            return path
        match = self.by_norm.get(_norm(root))
        if not match:
            return path
        self.fixes[root] = match
        return match + dot + rest

    def fix_filter(self, expression, defined=()):
        if isinstance(expression, list):
            return [self.fix_filter(item, defined) for item in expression]
        if not isinstance(expression, dict):
            return expression
        out = {}
        for key, value in expression.items():
            if isinstance(key, str) and key.startswith("$"):
                out[key] = self.fix_filter(value, defined) if key in {"$and", "$or", "$nor", "$not"} else value
            else:
                out[self.fix(key, defined)] = value
        return out

    def fix_refs(self, value, defined=()):
        """Rewrite "$field" references inside an aggregation expression."""

        if isinstance(value, str):
            if value.startswith("$") and not value.startswith("$$"):
                return "$" + self.fix(value[1:], defined)
            return value
        if isinstance(value, list):
            return [self.fix_refs(item, defined) for item in value]
        if isinstance(value, dict):
            return {key: self.fix_refs(item, defined) for key, item in value.items()}
        return value


def _sort_value(direction):
    if isinstance(direction, bool):
        return direction
    if isinstance(direction, (int, float)) and direction in (1, -1):
        return int(direction)
    if isinstance(direction, str):
        text = direction.strip().lower()
        if text in SORT_WORDS:
            return SORT_WORDS[text]
        if text in {"1", "-1", "+1"}:
            return int(text)
    return direction


def _int_value(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*\d+\s*", value):
        return int(value)
    return value


def _normalize_pipeline(pipeline, fixer):
    if not isinstance(pipeline, list):
        return pipeline
    out = []
    reshaped = False
    defined = set()
    for stage in pipeline:
        if not isinstance(stage, dict) or len(stage) != 1:
            out.append(stage)
            continue
        name, body = next(iter(stage.items()))
        if name == "$sort" and isinstance(body, dict):
            body = {(key if reshaped else fixer.fix(key, defined)): _sort_value(value) for key, value in body.items()}
        elif name in {"$limit", "$skip"}:
            body = _int_value(body)
        elif name == "$match" and not reshaped:
            body = fixer.fix_filter(body, defined)
        elif name == "$facet" and isinstance(body, dict):
            body = {key: _normalize_pipeline(sub, fixer if not reshaped else _FieldFixer(())) for key, sub in body.items()}
        elif name in {"$lookup", "$unionWith"} and isinstance(body, dict) and isinstance(body.get("pipeline"), list):
            body = {**body, "pipeline": _normalize_pipeline(body["pipeline"], _FieldFixer(()))}
        elif not reshaped and name in {"$group", "$project", "$addFields", "$set", "$bucket", "$bucketAuto",
                                       "$sortByCount", "$unwind"}:
            body = fixer.fix_refs(body, defined)
            if name == "$group" and isinstance(body, dict):
                # A model sometimes writes {"$group": {"_id": ..., "n": 1}}: count with $sum.
                body = {key: ({"$sum": value} if key != "_id" and isinstance(value, (int, float))
                              and not isinstance(value, bool) else value) for key, value in body.items()}
        if name in {"$addFields", "$set"} and isinstance(body, dict):
            defined.update(body)
        if name == "$lookup" and isinstance(body, dict) and isinstance(body.get("as"), str):
            defined.add(body["as"])
        if name in RESHAPING_STAGES:
            reshaped = True
        out.append({name: body})
    return out


def normalize_query(query, schema=None):
    """Equivalent query in the shape the validator accepts. Never raises."""

    if not isinstance(query, dict) or query.get("unanswerable"):
        return query
    try:
        query = copy.deepcopy(query)
        if schema is None:
            schema = validator.get_available_schema()
        for key in list(query):
            if key in META_KEYS:
                query.pop(key)
        for alias in FILTER_ALIASES:
            if alias in query and "filters" not in query and isinstance(query[alias], dict):
                query["filters"] = query.pop(alias)
        if isinstance(query.get("operation"), str):
            operation = query["operation"].strip().lower()
            query["operation"] = OPERATION_ALIASES.get(operation, operation)
        if "projection" in query and "fields" not in query:
            projection = query.pop("projection")
            if isinstance(projection, dict):
                query["fields"] = [k for k, v in projection.items() if v and k != "_id"]
            elif isinstance(projection, list):
                query["fields"] = projection
        if isinstance(query.get("fields"), str):
            query["fields"] = [query["fields"]]

        collection = query.get("collection")
        fixer = _FieldFixer(schema.get(collection, {}) if isinstance(schema, dict) else {})

        if isinstance(query.get("filters"), dict):
            query["filters"] = fixer.fix_filter(query["filters"])
        if isinstance(query.get("fields"), list):
            query["fields"] = [fixer.fix(field) for field in query["fields"]]
        if isinstance(query.get("field"), str):
            query["field"] = fixer.fix(query["field"])

        operation = query.get("operation")
        if operation == "find" and isinstance(query.get("pipeline"), list) and query["pipeline"]:
            # A find that carries pipeline stages ($sort/$limit...) means an aggregation: run it as
            # one instead of ignoring the stages (which returned every row, unsorted).
            stages = [stage for stage in query.pop("pipeline") if isinstance(stage, dict)]
            if query.get("filters"):
                stages.insert(0, {"$match": query.pop("filters")})
            query.pop("filters", None)
            fields = [f for f in (query.pop("fields", None) or []) if isinstance(f, str)]
            if fields and not any("$project" in stage for stage in stages):
                stages.append({"$project": {"_id": 0, **{f: 1 for f in fields}}})
            query["operation"] = "aggregate"
            query["pipeline"] = stages
            operation = "aggregate"
        sort, limit, skip = query.pop("sort", None), query.pop("limit", None), query.pop("skip", None)
        if operation == "find" and (sort or limit or skip):
            pipeline = []
            if query.get("filters"):
                pipeline.append({"$match": query.pop("filters")})
            query.pop("filters", None)
            if isinstance(sort, dict) and sort:
                pipeline.append({"$sort": sort})
            elif isinstance(sort, list):  # [["field", -1], ...]
                pairs = {pair[0]: pair[1] for pair in sort if isinstance(pair, (list, tuple)) and len(pair) == 2}
                if pairs:
                    pipeline.append({"$sort": pairs})
            if skip:
                pipeline.append({"$skip": skip})
            if limit:
                pipeline.append({"$limit": limit})
            fields = query.pop("fields", None) or []
            projection = {"_id": 0}
            projection.update({field: 1 for field in fields if isinstance(field, str)})
            pipeline.append({"$project": projection})
            query["operation"] = "aggregate"
            query["pipeline"] = pipeline
        elif operation == "aggregate":
            if isinstance(sort, dict) and sort:
                query.setdefault("pipeline", []).append({"$sort": sort})
            if limit:
                query.setdefault("pipeline", []).append({"$limit": limit})
            filters = query.pop("filters", None)
            if filters:
                query["pipeline"] = [{"$match": filters}] + list(query.get("pipeline") or [])
            query.pop("fields", None)

        if query.get("operation") == "aggregate":
            query["pipeline"] = _normalize_pipeline(query.get("pipeline"), fixer)
        query.pop("_field_fixes", None)
        if fixer.fixes:
            query["_field_fixes"] = fixer.fixes
        return query
    except Exception:  # noqa: BLE001 - repair is best effort; the validator decides
        return query


def strip_annotations(query):
    """The query without keys added for transparency (safe to validate/execute)."""

    if isinstance(query, dict) and "_field_fixes" in query:
        query = {key: value for key, value in query.items() if key != "_field_fixes"}
    return query


def _close(name, fields):
    matches = difflib.get_close_matches(str(name), list(fields), n=3, cutoff=0.5)
    return f" Did you mean: {', '.join(matches)}?" if matches else ""


def _unknown_filter_fields(expression, fields):
    if isinstance(expression, list):
        for item in expression:
            yield from _unknown_filter_fields(item, fields)
    elif isinstance(expression, dict):
        for key, value in expression.items():
            if not isinstance(key, str):
                continue
            if key.startswith("$"):
                if key in {"$and", "$or", "$nor", "$not"}:
                    yield from _unknown_filter_fields(value, fields)
            elif key.split(".", 1)[0] not in fields:
                yield key


def _bad_operators(expression, allowed):
    if isinstance(expression, list):
        for item in expression:
            yield from _bad_operators(item, allowed)
    elif isinstance(expression, dict):
        for key, value in expression.items():
            if isinstance(key, str) and key.startswith("$") and key not in allowed:
                yield key
            yield from _bad_operators(value, allowed)


def _forbidden(*values):
    for value in values:
        if isinstance(value, list):
            yield from _forbidden(*value)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in validator.FORBIDDEN_ANYWHERE:
                    yield key
                yield from _forbidden(item)


def explain_rejection(query):
    """A short, actionable reason the validator rejected ``query`` (or None if it passes)."""

    query = strip_annotations(query)
    if validator.validate_query(query):
        return None
    if not isinstance(query, dict):
        return "The query must be a JSON object."
    schema = validator.get_available_schema()
    extra = set(query) - {"collection", "operation", "filters", "fields", "field", "pipeline"}
    if extra:
        return (f"Unsupported top-level keys {sorted(extra)}. Allowed: collection, operation, filters, fields, "
                "field, pipeline. Put sort/limit inside an aggregate pipeline.")
    collection = query.get("collection")
    if collection not in schema:
        return f"Unknown collection '{collection}'. Available: {', '.join(sorted(schema)) or 'none'}."
    if query.get("operation") not in validator.ALLOWED_OPERATIONS:
        return f"Operation must be one of {sorted(validator.ALLOWED_OPERATIONS)}."
    fields = set(schema[collection])
    filters = query.get("filters", {})
    if not isinstance(filters, dict):
        return "'filters' must be an object."
    for name in _unknown_filter_fields(filters, fields):
        return f"Unknown field '{name}' in filters of '{collection}'.{_close(name, fields)}"
    for op in _bad_operators(filters, validator.ALLOWED_FILTER_OPERATORS):
        return f"Filter operator {op} is not allowed."
    for op in _forbidden(filters, query.get("pipeline", [])):
        return f"{op} is never allowed: queries are read-only and cannot run code."
    if validator.unsafe_anywhere(filters) or validator.unsafe_anywhere(query.get("pipeline", [])):
        return "The query reads a personal-data field (email, phone, name...). Use other fields."
    if not all(validator.safe_regex(p) for p in validator._regexes(filters)):
        return "A $regex pattern is too long or has nested quantifiers. Escape special characters such as + with \\\\+."
    operation = query.get("operation")
    if operation == "distinct":
        field = query.get("field")
        if not isinstance(field, str) or field.split(".", 1)[0] not in fields:
            return f"distinct needs 'field' set to an existing field.{_close(field, fields)}"
        return "distinct cannot be used on a personal-data field."
    if operation == "find":
        for field in query.get("fields") or []:
            if not isinstance(field, str) or field.split(".", 1)[0] not in fields:
                return f"Unknown field '{field}' in fields.{_close(field, fields)}"
        return "'fields' must be a list of existing field names."
    pipeline = query.get("pipeline")
    if query.get("filters"):
        return "aggregate cannot have top-level 'filters'; put them in a {\"$match\": ...} stage."
    if not isinstance(pipeline, list) or not pipeline:
        return "aggregate needs a non-empty 'pipeline' list."
    if len(pipeline) > validator.MAX_PIPELINE_STAGES:
        return f"The pipeline has more than {validator.MAX_PIPELINE_STAGES} stages."
    if validator._join_count(pipeline) > validator.MAX_JOINS:
        return f"At most {validator.MAX_JOINS} $lookup/$unionWith stages are allowed."
    allowed = (validator.ALLOWED_FILTER_OPERATORS | validator.ALLOWED_GROUP_OPERATORS
               | validator.ALLOWED_EXPRESSION_OPERATORS | validator.ALLOWED_PIPELINE_STAGES | {"$literal"})
    for index, stage in enumerate(pipeline):
        if not isinstance(stage, dict) or len(stage) != 1:
            return f"Pipeline stage {index + 1} must be an object with exactly one stage name."
        name = next(iter(stage))
        if name not in validator.ALLOWED_PIPELINE_STAGES:
            return f"Stage {name} is not allowed. Allowed: {', '.join(sorted(validator.ALLOWED_PIPELINE_STAGES))}."
        for op in _bad_operators(stage[name], allowed):
            return f"Operator {op} in stage {index + 1} ({name}) is not allowed."
        if not validator.validate_pipeline([stage]) and name not in {"$lookup", "$unionWith", "$facet"}:
            hints = {
                "$sort": "use 1 or -1 as sort directions",
                "$limit": "use a positive integer",
                "$skip": "use a non-negative integer",
                "$group": "it needs an _id and each other field must be one accumulator like {\"$sum\": 1}",
                "$count": "use a plain output name without $ or dots",
                "$unwind": "use \"$field\" or {\"path\": \"$field\"}",
            }
            return f"Stage {index + 1} ({name}) is malformed: {hints.get(name, 'check its shape')}."
        body = stage[name]
        if name == "$lookup" and isinstance(body, dict) and body.get("from") not in schema:
            return f"$lookup target '{body.get('from')}' is not a readable collection."
        if name == "$unionWith":
            target = body if isinstance(body, str) else (body.get("coll") if isinstance(body, dict) else None)
            if target not in schema:
                return f"$unionWith target '{target}' is not a readable collection."
    return "The query did not pass validation (check field names and operator shapes)."
