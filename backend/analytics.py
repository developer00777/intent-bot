"""Analytics lab: relationship views and statistics (no LLM call, every number from MongoDB).

``lab()`` reads the SPAN companies and the monthly sales once and returns
everything the Analytics lab page draws:

* flow      Country → Industry → Deployment spend flow (Sankey)
* network   Industry ↔ HR technology adoption graph (force layout)
* chord     Country ↔ technology category connections (chord diagram)
* segments  k-means company segments (size × spend intensity) with readable names
* drivers   Variance in spend explained by size, industry, country, tool, deployment
* streams   Monthly revenue per product category
* briefing  A plain-language summary built from the numbers above
* heatmap   Average spend per industry × deployment type
* scatter   Company size vs spend, with a log-log regression
* pareto    Cumulative spend share, 80/20 point and Gini coefficient
* outliers  Companies spending most above / below what their size predicts
* revenue   Monthly revenue, 3-month moving average and a 3-month forecast
* insights  Plain-language findings derived from the numbers above
"""

import math
import re
import statistics
from collections import defaultdict

from backend.config import settings
from backend.db import read_db
from backend.guardrails import is_pii_field, redact_pii
from backend.insights import _category_insights, _pretty, _time_insights, label_value_rows
from backend.schema_discovery import get_schema

MAX_TIME_MS = settings.mongo_max_time_ms
SPAN_FIELDS = ("company_name", "industry", "country", "employee_count", "hr_technology",
               "technology_category", "deployment_type", "annual_hr_tech_spend_usd")
NUMERIC_FIELDS = ("employee_count", "annual_hr_tech_spend_usd")
TOP_COUNTRIES = 7


def _fmt_money(value):
    if abs(value) >= 1_000_000:
        return f"${value / 1_000_000:.1f}M"
    if abs(value) >= 1_000:
        return f"${value / 1_000:.0f}K"
    return f"${value:,.0f}"


def _pearson(xs, ys):
    if len(xs) < 3:
        return 0.0
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx and syy else 0.0


def _fit(xs, ys):
    """Least-squares line: (slope, intercept)."""

    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    return slope, my - slope * mx


def _gini(values):
    values = sorted(values)
    n, total = len(values), sum(values)
    if not n or not total:
        return 0.0
    weighted = sum((i + 1) * v for i, v in enumerate(values))
    return (2 * weighted) / (n * total) - (n + 1) / n


# ---------------------------------------------------------------- relationship views

def _flow(rows):
    by_country = defaultdict(float)
    for r in rows:
        by_country[r["country"]] += r["spend"]
    top = set(sorted(by_country, key=by_country.get, reverse=True)[:TOP_COUNTRIES])

    def country(r):
        return r["country"] if r["country"] in top else "Other countries"

    links = defaultdict(lambda: [0.0, 0])
    for r in rows:
        for a, b in ((f"c:{country(r)}", f"i:{r['industry']}"), (f"i:{r['industry']}", f"d:{r['deployment_type']}")):
            links[(a, b)][0] += r["spend"]
            links[(a, b)][1] += 1
    names = {key for pair in links for key in pair}
    stage = {"c": 0, "i": 1, "d": 2}
    nodes = [{"id": n, "name": n[2:], "stage": stage[n[0]]} for n in sorted(names)]
    return {
        "stages": ["Country", "Industry", "Deployment"],
        "nodes": nodes,
        "links": [{"source": a, "target": b, "value": round(v, 2), "companies": c}
                  for (a, b), (v, c) in links.items()],
    }


def _network(rows):
    pair = defaultdict(lambda: [0, 0.0])
    industry, tech = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
    for r in rows:
        for bucket, key in ((pair, (r["industry"], r["hr_technology"])), (industry, r["industry"]),
                            (tech, r["hr_technology"])):
            bucket[key][0] += 1
            bucket[key][1] += r["spend"]
    nodes = [{"id": f"i:{k}", "name": k, "group": "industry", "companies": c, "spend": round(s, 2)}
             for k, (c, s) in industry.items()]
    nodes += [{"id": f"t:{k}", "name": k, "group": "technology", "companies": c, "spend": round(s, 2)}
              for k, (c, s) in tech.items()]
    links = [{"source": f"i:{a}", "target": f"t:{b}", "companies": c, "spend": round(s, 2)}
             for (a, b), (c, s) in pair.items()]
    return {"nodes": nodes, "links": links}


def _chord(rows):
    countries = sorted({r["country"] for r in rows})
    categories = sorted({r["technology_category"] for r in rows})
    names = countries + categories
    index = {name: i for i, name in enumerate(names)}
    matrix = [[0.0] * len(names) for _ in names]
    for r in rows:
        a, b = index[r["country"]], index[r["technology_category"]]
        matrix[a][b] += r["spend"]
        matrix[b][a] += r["spend"]
    return {"names": names, "groups": ["country"] * len(countries) + ["category"] * len(categories),
            "matrix": [[round(v, 2) for v in row] for row in matrix]}


def _heatmap(rows):
    rows_axis = sorted({r["industry"] for r in rows})
    cols_axis = sorted({r["deployment_type"] for r in rows})
    cells = defaultdict(list)
    for r in rows:
        cells[(r["industry"], r["deployment_type"])].append(r["spend"])
    return {
        "rows": rows_axis,
        "cols": cols_axis,
        "cells": [{"row": a, "col": b, "value": round(statistics.fmean(v), 2), "companies": len(v)}
                  for (a, b), v in cells.items()],
    }


# ---------------------------------------------------------------- statistics

def _scatter(rows):
    xs = [math.log10(r["employees"]) for r in rows]
    ys = [math.log10(max(r["spend"], 1)) for r in rows]
    slope, intercept = _fit(xs, ys)
    r = _pearson(xs, ys)
    return {
        "points": [{"name": r_["company_name"], "industry": r_["industry"], "country": r_["country"],
                    "technology": r_["hr_technology"], "category": r_["technology_category"],
                    "deployment": r_["deployment_type"], "employees": r_["employees"], "spend": r_["spend"]}
                   for r_ in rows],
        "fit": {"slope": round(slope, 4), "intercept": round(intercept, 4), "r": round(r, 4), "r2": round(r * r, 4)},
    }


def _pareto(rows):
    spends = sorted((r["spend"] for r in rows), reverse=True)
    total = sum(spends) or 1
    curve, running, eighty_at = [], 0.0, None
    step = max(1, len(spends) // 100)
    for i, s in enumerate(spends, start=1):
        running += s
        if eighty_at is None and running / total >= 0.8:
            eighty_at = i
        if i % step == 0 or i == len(spends):
            curve.append({"x": round(i / len(spends), 4), "y": round(running / total, 4)})
    return {
        "curve": [{"x": 0, "y": 0}] + curve,
        "companies_for_80": eighty_at,
        "share_for_80": round((eighty_at or 0) / len(spends), 4) if spends else 0,
        "top10_share": round(sum(spends[: max(1, len(spends) // 10)]) / total, 4),
        "gini": round(_gini(spends), 4),
    }


def _outliers(rows, fit):
    """Companies furthest above / below the spend their size predicts (log-log fit)."""

    scored = []
    for r in rows:
        predicted = 10 ** (fit["slope"] * math.log10(r["employees"]) + fit["intercept"])
        scored.append({"name": r["company_name"], "industry": r["industry"], "country": r["country"],
                       "employees": r["employees"], "spend": r["spend"], "expected": round(predicted, 2),
                       "ratio": round(r["spend"] / predicted, 3)})
    scored.sort(key=lambda o: o["ratio"], reverse=True)
    return {
        "median_per_employee": round(statistics.median(r["spend"] / r["employees"] for r in rows), 2),
        "over": scored[:5],
        "under": scored[::-1][:5],
    }


def _efficiency(rows):
    groups = defaultdict(lambda: [0.0, 0.0, 0])
    for r in rows:
        g = groups[r["industry"]]
        g[0] += r["spend"]
        g[1] += r["employees"]
        g[2] += 1
    return sorted(({"label": k, "value": round(s / e, 2), "companies": c} for k, (s, e, c) in groups.items()),
                  key=lambda x: x["value"], reverse=True)


# ---------------------------------------------------------------- narrative

# ---------------------------------------------------------------- machine-learning views

def _kmeans(vectors, k, seed=7, rounds=60):
    """Plain k-means with k-means++ seeding (deterministic). Returns (labels, centroids)."""

    import random

    rng = random.Random(seed)
    centroids = [vectors[rng.randrange(len(vectors))]]
    while len(centroids) < k:
        dist = [min(sum((a - b) ** 2 for a, b in zip(v, c)) for c in centroids) for v in vectors]
        pick, acc, target = 0, 0.0, rng.random() * sum(dist)
        for i, d in enumerate(dist):
            acc += d
            if acc >= target:
                pick = i
                break
        centroids.append(vectors[pick])
    labels = [0] * len(vectors)
    for _ in range(rounds):
        changed = False
        for i, v in enumerate(vectors):
            best = min(range(k), key=lambda c: sum((a - b) ** 2 for a, b in zip(v, centroids[c])))
            if best != labels[i]:
                labels[i], changed = best, True
        for c in range(k):
            members = [v for v, l in zip(vectors, labels) if l == c]
            if members:
                centroids[c] = [statistics.fmean(col) for col in zip(*members)]
        if not changed:
            break
    return labels, centroids


def _segments(rows, k=4):
    """Company segments from size and spend intensity (standardised k-means), with readable names."""

    feats = [(math.log10(r["employees"]), r["spend"] / r["employees"]) for r in rows]
    cols = list(zip(*feats))
    means = [statistics.fmean(c) for c in cols]
    sds = [statistics.pstdev(c) or 1 for c in cols]
    vectors = [[(v - m) / s for v, m, s in zip(f, means, sds)] for f in feats]
    labels, centroids = _kmeans(vectors, k)

    order = sorted(range(k), key=lambda c: -centroids[c][0])  # largest companies first
    segments, names = [], set()
    for rank, c in enumerate(order):
        members = [r for r, l in zip(rows, labels) if l == c]
        if not members:
            continue
        size_z, intensity_z = centroids[c]
        size = "Enterprise" if size_z > 0.6 else "Mid-market" if size_z > -0.4 else "Small business"
        intensity = "high-intensity" if intensity_z > 0.35 else "lean" if intensity_z < -0.35 else "balanced"
        name = f"{size}, {intensity}"
        if name in names:
            name += f" ({rank + 1})"
        names.add(name)
        industries = defaultdict(int)
        for r in members:
            industries[r["industry"]] += 1
        spend = sum(r["spend"] for r in members)
        segments.append({
            "id": c,
            "name": name,
            "companies": len(members),
            "spend": round(spend, 2),
            "avg_spend": round(spend / len(members), 2),
            "avg_employees": round(statistics.fmean(r["employees"] for r in members)),
            "per_employee": round(spend / sum(r["employees"] for r in members), 2),
            "top_industry": max(industries, key=industries.get),
            "size_z": round(size_z, 3),
            "intensity_z": round(intensity_z, 3),
        })
    by_id = {s["id"]: s["name"] for s in segments}
    return segments, [by_id[l] for l in labels]


def _eta_squared(groups_of, values):
    """Share of the variance in ``values`` explained by the grouping (0-1)."""

    mean = statistics.fmean(values)
    total = sum((v - mean) ** 2 for v in values) or 1
    groups = defaultdict(list)
    for g, v in zip(groups_of, values):
        groups[g].append(v)
    between = sum(len(vs) * (statistics.fmean(vs) - mean) ** 2 for vs in groups.values())
    return between / total


def _drivers(rows):
    """What explains total spend and spend per employee (variance explained per factor)."""

    dims = {"Company size": None, "Industry": "industry", "Country": "country", "HR tool": "hr_technology",
            "Tech category": "technology_category", "Deployment": "deployment_type"}
    targets = {"spend": [math.log10(max(r["spend"], 1)) for r in rows],
               "intensity": [r["spend"] / r["employees"] for r in rows]}
    sizes = [math.log10(r["employees"]) for r in rows]
    out = {}
    for target, values in targets.items():
        scores = []
        for label, field in dims.items():
            score = _pearson(sizes, values) ** 2 if field is None else _eta_squared([r[field] for r in rows], values)
            scores.append({"factor": label, "score": round(score, 4)})
        out[target] = sorted(scores, key=lambda s: -s["score"])
    return out


# One tuple (at, value, scope), replaced as a whole: concurrent requests from
# different users can never pair one user's scope with another user's value.
LAB_CACHE_SECONDS = 60


# ---------------------------------------------------------------- chat answers

_MONEY = re.compile(r"(usd|revenue|spend|price|amount|cost|salary|sales)", re.IGNORECASE)
_NOT_CATEGORY = re.compile(r"(^_?id$|_id$|name|email|phone|address|date|time|url|description)", re.IGNORECASE)
_PREFERRED_METRIC = re.compile(r"(spend|revenue|usd|amount|price|sales|cost)", re.IGNORECASE)
_AVERAGED = re.compile(r"avg|average|mean|rate|ratio|pct|percent", re.IGNORECASE)
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def _format_of(name):
    return "currency" if name and _MONEY.search(name) else "number"


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _short(value):
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if abs(value) >= 10_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def _words(name):
    return _pretty(name).lower().replace("(usd)", "(USD)")


def _group_spec(query):
    """(group keys, accumulator, value field) of the first $group stage, or Nones."""

    for stage in query.get("pipeline") or []:
        group = stage.get("$group") if isinstance(stage, dict) else None
        if not isinstance(group, dict):
            continue
        ident = group.get("_id")
        keys = [ident[1:]] if isinstance(ident, str) and ident.startswith("$") else \
            [k for k in ident] if isinstance(ident, dict) else []
        for name, acc in group.items():
            if name != "_id" and isinstance(acc, dict) and acc:
                op, source = next(iter(acc.items()))
                field = source[1:] if isinstance(source, str) and source.startswith("$") else None
                return keys, op.lstrip("$"), field
        return keys, None, None
    return [], None, None


def _agg_rows(collection, pipeline):
    """Secondary read for a chart: read-only connection, time limit, PII rule.

    These pipelines are built here (or re-run from an already validated
    query), so they get the same PII rule as the validator: nothing that
    filters, groups or projects on a personal-data field runs, and the rows
    are masked like any other database result.
    """

    from backend.validator import unsafe_anywhere  # local: validator imports schema discovery

    if unsafe_anywhere(pipeline):
        return []
    return redact_pii(list(read_db[collection].aggregate(pipeline, maxTimeMS=MAX_TIME_MS)))


def _count(collection, filters):
    """count_documents with the same read-only connection, time limit and PII rule."""

    from backend.validator import unsafe_anywhere

    if unsafe_anywhere(filters):
        raise ValueError("filters touch a personal-data field")
    return read_db[collection].count_documents(filters, maxTimeMS=MAX_TIME_MS)


def _projection(labels, values, steps=3):
    """3-point moving average and a linear projection with an 80% band."""

    moving = [round(statistics.fmean(values[max(0, i - 2): i + 1]), 2) for i in range(len(values))]
    xs = list(range(len(values)))
    slope, intercept = _fit(xs, values)
    sigma = statistics.pstdev([v - (slope * x + intercept) for x, v in zip(xs, values)])
    match = _MONTH.match(labels[-1])
    year, month = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    forecast = []
    for step in range(1, steps + 1):
        if match:
            month += 1
            if month > 12:
                year, month = year + 1, 1
            label = f"{year}-{month:02d}"
        else:
            label = f"+{step}"
        estimate = slope * (len(values) - 1 + step) + intercept
        forecast.append({"label": label, "value": round(estimate, 2),
                         "low": round(estimate - 1.28 * sigma, 2), "high": round(estimate + 1.28 * sigma, 2)})
    return moving, forecast, slope


def _share_insight(field, rows, total):
    top = max(rows, key=lambda r: r["value"])
    return {"kind": "leader", "title": f"{top['label']} leads by {_words(field)}",
            "value": f"{top['value'] / total:.0%}" if total else "",
            "detail": f"{_short(top['value'])} of {_short(total)}"}


def _breakdown_fields(collection, filters, skip=()):
    """Low-cardinality text fields worth splitting the matched documents by."""

    fields = []
    for field, info in get_schema().get(collection, {}).items():
        if info.get("type") != "str" or field in skip or _NOT_CATEGORY.search(field) or is_pii_field(field):
            continue
        groups = _agg_rows(collection, [{"$match": filters}, {"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
                                        {"$sort": {"n": -1}}, {"$limit": 16}])
        rows = [{"label": str(g["_id"]), "value": g["n"]} for g in groups if g["_id"] is not None]
        if 2 <= len(rows) <= 15:
            fields.append((field, rows))
        if len(fields) == 3:
            break
    return fields


def _metric_field(collection):
    numeric = [f for f, info in get_schema().get(collection, {}).items()
               if info.get("type") in {"int", "float"} and not _NOT_CATEGORY.search(f) and not is_pii_field(f)
               and f not in {"year", "month"}]
    preferred = [f for f in numeric if _PREFERRED_METRIC.search(f)]
    return (preferred or numeric or [None])[0]


def _count_analysis(collection, filters, matched):
    total = read_db[collection].estimated_document_count(maxTimeMS=MAX_TIME_MS)
    stats = [{"label": "Matching records", "value": matched, "format": "number", "hint": f"of {total:,} in {collection}"}]
    if filters and total:
        stats.append({"label": "Share of all records", "value": matched / total, "format": "percent",
                      "hint": "of the whole collection"})
    insights = []
    if filters and total:
        insights.append({"kind": "concentration", "title": f"{matched:,} of {total:,} records match",
                         "value": f"{matched / total:.1%}", "detail": f"share of {collection}"})
    metric = _metric_field(collection)
    if metric and matched:
        part = _agg_rows(collection, [{"$match": filters}, {"$group": {
            "_id": None, "sum": {"$sum": f"${metric}"}, "avg": {"$avg": f"${metric}"}}}])
        overall = _agg_rows(collection, [{"$group": {"_id": None, "avg": {"$avg": f"${metric}"}}}])
        if part and part[0]["avg"] is not None:
            fmt = _format_of(metric)
            base = overall[0]["avg"] if overall else None
            stats.append({"label": f"Total {_words(metric)}", "value": part[0]["sum"], "format": fmt,
                          "hint": "across the matching records"})
            stats.append({"label": f"Average {_words(metric)}", "value": part[0]["avg"], "format": fmt,
                          "hint": f"vs {_short(base)} overall" if base else ""})
            if base and filters:
                diff = part[0]["avg"] / base - 1
                direction = "above" if diff >= 0 else "below"
                insights.append({"kind": "jump" if diff >= 0 else "drop",
                                 "title": f"Average {_words(metric)} is {abs(diff):.0%} {direction} the overall average",
                                 "value": f"{diff:+.0%}", "detail": f"{_short(part[0]['avg'])} vs {_short(base)}"})
    charts = []
    if filters and total and matched < total:
        charts.append({"kind": "donut", "title": "Share of the collection", "format": "number",
                       "rows": [{"label": "Matching", "value": matched}, {"label": "Everything else", "value": total - matched}]})
    skip = {k for k, v in filters.items() if not isinstance(v, dict)}
    for i, (field, rows) in enumerate(_breakdown_fields(collection, filters, skip) if matched else []):
        charts.append({"kind": "donut" if i == 0 and len(rows) <= 6 else "bars",
                       "title": f"By {_words(field)}", "format": "number", "rows": rows})
        insights.append(_share_insight(field, rows, matched))
    return {"title": f"{matched:,} matching records", "stats": stats, "charts": charts, "insights": insights}


def _distinct_analysis(collection, filters, field, values):
    if is_pii_field(field):
        return None
    groups = _agg_rows(collection, [{"$match": filters}, {"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
                                    {"$sort": {"n": -1}}, {"$limit": 30}])
    bars = [{"label": str(g["_id"]), "value": g["n"]} for g in groups if g["_id"] is not None]
    if len(bars) < 2:
        return None
    total = sum(b["value"] for b in bars)
    return {
        "title": f"{len(values)} distinct {_words(field)} values",
        "stats": [{"label": "Distinct values", "value": len(values), "format": "number", "hint": _words(field)},
                  {"label": "Records covered", "value": total, "format": "number", "hint": collection}],
        "charts": [{"kind": "donut" if len(bars) <= 6 else "bars", "title": f"Records per {_words(field)}",
                    "format": "number", "rows": bars}],
        "insights": [_share_insight(field, bars, total)],
    }


_OP_WORD = {"sum": "Total", "avg": "Average", "max": "Highest", "min": "Lowest", "count": "Count"}


def _grouped_analysis(rows, query):
    pairs, metric, is_time = label_value_rows(rows)
    if len(pairs) < 2:
        return None
    keys, op, field = _group_spec(query)
    # Name the measure after what was aggregated ("Total annual hr tech spend (USD)"), not the alias.
    if field and op in _OP_WORD:
        label = f"{_OP_WORD[op]} {_words(field)}"
    elif op == "sum" or (op and not field):
        label = "Records" if op in {"sum", "count"} else _pretty(metric)
    else:
        label = _pretty(metric)
    fmt = _format_of(field or metric) if op not in {"count"} and label != "Records" else "number"
    if len(keys) == 1 and not is_time:
        label = f"{label} by {_words(keys[0])}"
    values = [v for _, v in pairs]
    total = sum(values)
    averaged = op in {"avg", "max", "min"} or bool(_AVERAGED.search(metric or ""))
    charts = []
    stats = [{"label": "Groups", "value": len(pairs), "format": "number", "hint": label.lower()}]

    keys = rows[0].get("_id")
    if isinstance(keys, dict) and len(keys) == 2 and not is_time:
        a, b = list(keys)
        cells = [{"row": str(r["_id"].get(a)), "col": str(r["_id"].get(b)), "value": round(float(v), 2)}
                 for r, (_, v) in zip(rows, pairs) if isinstance(r.get("_id"), dict)]
        charts.append({"kind": "heatmap", "title": f"{_pretty(a)} × {_pretty(b)}", "format": fmt,
                       "rows": sorted({c["row"] for c in cells}), "cols": sorted({c["col"] for c in cells}),
                       "cells": cells})

    if is_time:
        ordered = sorted(pairs)
        labels, series = [l for l, _ in ordered], [v for _, v in ordered]
        if len(series) >= 4:
            moving, forecast, slope = _projection(labels, series)
        else:
            moving, forecast, slope = series, [], 0
        charts.insert(0, {"kind": "trend", "title": f"{label} over time", "format": fmt, "forecast": forecast,
                          "rows": [{"label": l, "value": v, "avg": m} for l, v, m in zip(labels, series, moving)]})
        stats.append({"label": "Average" if averaged else "Total",
                      "value": statistics.fmean(series) if averaged else total,
                      "format": fmt, "hint": f"{labels[0]} → {labels[-1]}"})
        if series[0]:
            stats.append({"label": "Change", "value": (series[-1] - series[0]) / abs(series[0]),
                          "format": "percent", "hint": "first to last period"})
        if forecast:
            stats.append({"label": "Next period (forecast)", "value": forecast[0]["value"], "format": fmt,
                          "hint": f"trend {slope:+,.0f} per period"})
        insights = _time_insights(pairs, label)
    else:
        ranked = sorted(pairs, key=lambda p: p[1], reverse=True)
        bar_rows = [{"label": l, "value": round(float(v), 2)} for l, v in ranked]
        if not charts:
            charts.append({"kind": "bars", "title": label, "format": fmt, "rows": bar_rows[:15]})
        if not averaged and len(pairs) <= 6 and all(v >= 0 for v in values):
            charts.append({"kind": "donut", "title": "Share of total", "format": fmt, "rows": bar_rows})
        if not averaged and len(pairs) >= 7 and all(v > 0 for v in values):
            # Too many slices for a donut: a treemap shows every group's share at once.
            charts.append({"kind": "treemap", "title": "Share of total", "format": fmt, "rows": bar_rows[:40]})
        if not averaged and len(pairs) >= 5 and total > 0:
            charts.append({"kind": "pareto", "title": "How concentrated it is", **_pareto([{"spend": v} for v in values])})
        if not averaged:
            stats.append({"label": "Total", "value": total, "format": fmt, "hint": label.lower()})
        stats.append({"label": "Top group", "value": ranked[0][1], "format": fmt, "hint": ranked[0][0]})
        if ranked[-1][1]:
            stats.append({"label": "Highest ÷ lowest", "value": ranked[0][1] / ranked[-1][1], "format": "multiple",
                          "hint": f"{ranked[0][0]} vs {ranked[-1][0]}"})
        insights = _category_insights(pairs, label)
        if averaged:
            # Shares and concentration of averages are not meaningful.
            insights = [i for i in insights if i["kind"] not in {"concentration", "skew"}]
    if not is_time and 2 <= len(rows) <= 6:
        measures = [k for k in rows[0] if k != "_id" and all(_numeric(r.get(k)) for r in rows)]
        if len(measures) >= 2:
            names = [(_group_name(r.get("_id")), r) for r in rows]
            h_charts, h_insights = _head_to_head(names, measures, _words(keys[0]) if len(keys) == 1 else "group")
            charts = h_charts + [c for c in charts if c["kind"] != "bars"]
            insights = h_insights + insights
    return {"title": label, "stats": stats[:4], "charts": charts[:4], "insights": insights}


def _head_to_head(entities, fields, noun="item"):
    """Comparison visuals for 2-6 named items ("compare A and B").

    ``entities`` is [(name, {field: number})]. Two items get an A-vs-B chart
    across every shared measure; 2-6 items get one ranked bar chart per
    measure. Every number is taken from the rows as they are.
    """

    entities = [(str(n), v) for n, v in entities if n not in (None, "")]
    if not 2 <= len(entities) <= 6 or not fields:
        return [], []
    charts, insights = [], []
    if len(entities) == 2:
        (a, va), (b, vb) = entities
        rows = [{"label": _pretty(f), "value": float(va[f]), "baseline": float(vb[f]), "format": _format_of(f)}
                for f in fields[:6] if _numeric(va.get(f)) and _numeric(vb.get(f)) and float(vb[f]) > 0]
        if rows:
            charts.append({"kind": "compare", "title": f"{a} vs {b}", "baseline_label": b, "rows": rows})
            top = max(rows, key=lambda r: abs(math.log(max(r["value"], 1e-9) / r["baseline"])))
            ratio = top["value"] / top["baseline"]
            gap = f"{ratio:.1f}× {b}" if ratio >= 1 else f"{1 - ratio:.0%} below {b}"
            insights.append({"kind": "jump" if ratio >= 1 else "drop",
                             "title": f"{a}: {top['label'].lower()} is {gap}",
                             "value": f"{ratio:.1f}×" if ratio >= 1 else f"−{1 - ratio:.0%}",
                             "detail": f"{_short(top['value'])} vs {_short(top['baseline'])}"})
    for f in fields[:3]:
        bars = sorted(({"label": n, "value": round(float(v[f]), 2)} for n, v in entities if _numeric(v.get(f))),
                      key=lambda r: -r["value"])
        if len(bars) >= 2:
            charts.append({"kind": "bars", "title": f"{_pretty(f)} by {noun}", "format": _format_of(f), "rows": bars})
    return charts, insights


def _group_name(key):
    if isinstance(key, dict):
        return " · ".join(str(v) for v in key.values() if v is not None)
    return key



def _document_analysis(collection, rows):
    docs = [r for r in rows if isinstance(r, dict)]
    if not docs:
        return None
    keys = [k for k in docs[0] if k != "_id"]
    numeric = [k for k in keys if all(_numeric(d.get(k)) for d in docs)
               and not _NOT_CATEGORY.search(k) and k not in {"year", "month"}]
    numeric.sort(key=lambda k: not _PREFERRED_METRIC.search(k))
    text = [k for k in keys if all(isinstance(d.get(k), str) for d in docs)]
    name_key = next((k for k in text if re.search(r"name|title", k, re.IGNORECASE)), None)
    source = collection or "the result"
    stats = [{"label": "Records", "value": len(docs), "format": "number", "hint": f"from {source}"}]
    charts, insights = [], []

    metric = numeric[0] if numeric else None
    if name_key and 2 <= len(docs) <= 6 and numeric:
        h_charts, h_insights = _head_to_head([(d.get(name_key), d) for d in docs], numeric,
                                             re.sub(r"[ _]?name$", "", name_key).replace("_", " ") or "item")
        charts += h_charts
        insights += h_insights
    if len(docs) == 1:
        stats += [{"label": _pretty(f), "value": float(docs[0][f]), "format": _format_of(f), "hint": "this record"}
                  for f in numeric[:3]]
    elif metric:
        values = [float(d[metric]) for d in docs]
        fmt = _format_of(metric)
        stats.append({"label": f"Total {_words(metric)}", "value": sum(values), "format": fmt,
                      "hint": f"{len(docs)} records"})
        stats.append({"label": f"Average {_words(metric)}", "value": statistics.fmean(values), "format": fmt,
                      "hint": f"median {_short(statistics.median(values))}"})
        if name_key and len(docs) >= 2:
            ranked = sorted(docs, key=lambda d: d[metric], reverse=True)
            if len(docs) > 6:
                charts.append({"kind": "bars", "title": f"{_pretty(metric)} by {_words(name_key)}", "format": fmt,
                               "rows": [{"label": str(d[name_key]), "value": float(d[metric])} for d in ranked[:12]]})
            if sum(values):
                insights.append({"kind": "leader", "title": f"{ranked[0][name_key]} is the largest",
                                 "value": f"{ranked[0][metric] / sum(values):.0%}",
                                 "detail": f"of total {_words(metric)} in this answer"})

    # A handful of records: put each number next to the collection average.
    if collection and len(docs) <= 3 and numeric:
        fields = numeric[:4]
        averages = _agg_rows(collection, [{"$group": {"_id": None, **{f: {"$avg": f"${f}"} for f in fields}}}])
        for d in docs if averages else []:
            compare = [{"label": _pretty(f), "value": float(d[f]), "baseline": round(float(averages[0][f]), 2),
                        "format": _format_of(f)} for f in fields if averages[0].get(f)]
            if not compare:
                continue
            who = d.get(name_key, "This record") if name_key else "This record"
            charts.append({"kind": "compare", "title": f"{who} vs the average", "rows": compare})
            top = max(compare, key=lambda r: abs(math.log(max(r["value"], 1e-9) / r["baseline"])))
            ratio = top["value"] / top["baseline"]
            gap = f"{ratio:.1f}× the average" if ratio >= 1 else f"{1 - ratio:.0%} below the average"
            insights.append({"kind": "jump" if ratio >= 1 else "drop",
                             "title": f"{who}: {top['label'].lower()} is {gap}",
                             "value": f"{ratio:.1f}×" if ratio >= 1 else f"−{1 - ratio:.0%}",
                             "detail": f"{_short(top['value'])} vs {_short(top['baseline'])} on average"})

    for field in [k for k in text if k != name_key and not _NOT_CATEGORY.search(k)]:
        if len(docs) < 4 or len(charts) >= 4:
            break
        sums = defaultdict(float)
        for d in docs:
            sums[d[field]] += float(d[metric]) if metric else 1
        if 2 <= len(sums) <= 15:
            parts = sorted(({"label": k, "value": round(v, 2)} for k, v in sums.items()), key=lambda r: -r["value"])
            charts.append({"kind": "donut" if len(parts) <= 6 else "bars",
                           "title": f"{_pretty(metric) if metric else 'Records'} by {_words(field)}",
                           "format": _format_of(metric) if metric else "number", "rows": parts})
            insights.append(_share_insight(field, parts, sum(r["value"] for r in parts)))

    if len(numeric) >= 2 and len(docs) >= 6:
        x_key, y_key = numeric[1], numeric[0]
        xs = [float(d[x_key]) for d in docs]
        ys = [float(d[y_key]) for d in docs]
        use_log = min(xs) > 0 and min(ys) > 0 and max(xs) / min(xs) > 50
        fx = [math.log10(v) for v in xs] if use_log else xs
        fy = [math.log10(v) for v in ys] if use_log else ys
        r = _pearson(fx, fy)
        slope, intercept = _fit(fx, fy)
        charts.append({"kind": "scatter", "title": f"{_pretty(y_key)} vs {_pretty(x_key)}",
                       "x_label": _pretty(x_key), "y_label": _pretty(y_key),
                       "x_format": _format_of(x_key), "y_format": _format_of(y_key), "log": use_log,
                       "r": round(r, 3), "slope": slope, "intercept": intercept,
                       "points": [{"label": str(d.get(name_key, "")) if name_key else "", "x": x, "y": y}
                                  for d, x, y in zip(docs, xs, ys)][:400]})
        strength = "Strong" if abs(r) >= 0.7 else "Moderate" if abs(r) >= 0.4 else "Weak"
        insights.append({"kind": "average", "title": f"{strength} link between {_words(x_key)} and {_words(y_key)}",
                         "value": f"r {r:.2f}",
                         "detail": f"{'higher' if r >= 0 else 'lower'} {_words(y_key)} goes with higher {_words(x_key)}"})
    if numeric and len(docs) >= 8:
        dist = _distribution([float(d[numeric[0]]) for d in docs])
        if dist:
            charts.append({"kind": "distribution", "title": f"How {_words(numeric[0])} is spread",
                           "format": _format_of(numeric[0]), **dist})
            if dist["outliers"]:
                insights.append({"kind": "outlier", "title": f"{dist['outliers']} unusual {_words(numeric[0])} value"
                                 f"{'s' if dist['outliers'] != 1 else ''}",
                                 "value": str(dist["outliers"]), "detail": "outside 1.5× the middle 50% range (IQR rule)"})
    if not charts:
        return None
    plural = "s" if len(docs) != 1 else ""
    return {"title": f"{len(docs)} record{plural} from {source}", "stats": stats[:4],
            "charts": charts[:5], "insights": insights[:4]}


def _distribution(values, bins=10):
    """Histogram plus box-plot summary (quartiles, mean, IQR outliers) of numbers."""

    values = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v))
    if len(values) < 8 or values[0] == values[-1]:
        return None

    def quantile(q):
        pos = (len(values) - 1) * q
        low = int(pos)
        high = min(low + 1, len(values) - 1)
        return values[low] + (values[high] - values[low]) * (pos - low)

    q1, median, q3 = quantile(0.25), quantile(0.5), quantile(0.75)
    iqr = q3 - q1
    lo_fence, hi_fence = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    width = (values[-1] - values[0]) / bins
    counts = [0] * bins
    for v in values:
        counts[min(int((v - values[0]) / width), bins - 1)] += 1
    return {
        "bins": [{"from": round(values[0] + i * width, 4), "to": round(values[0] + (i + 1) * width, 4), "count": c}
                 for i, c in enumerate(counts)],
        "box": {"min": values[0], "q1": round(q1, 4), "median": round(median, 4), "q3": round(q3, 4),
                "max": values[-1], "mean": round(sum(values) / len(values), 4),
                "whisker_low": min(v for v in values if v >= lo_fence),
                "whisker_high": max(v for v in values if v <= hi_fence)},
        "outliers": sum(1 for v in values if v < lo_fence or v > hi_fence) if iqr else 0,
        "n": len(values),
    }


_COUNT_KEY = re.compile(r"(count|total|number|^n$|companies|records|rows|customers|employees|accounts|orders)", re.IGNORECASE)


def _match_filters(query):
    """Simple field filters of a pipeline's leading $match (for context charts), else {}."""

    pipeline = query.get("pipeline") or []
    first = pipeline[0] if pipeline and isinstance(pipeline[0], dict) else {}
    match = first.get("$match") if isinstance(first.get("$match"), dict) else {}
    if any(str(key).startswith("$") for key in match):
        return {}
    return match


def _is_union(query):
    return any(isinstance(stage, dict) and "$unionWith" in stage for stage in query.get("pipeline") or [])


def _single_row_analysis(collection, query, row):
    """One-row aggregate answers (counts, totals, overviews): the answer's own
    numbers as headline stats, plus what the matching records look like."""

    numbers = {k: v for k, v in row.items() if k != "_id" and _numeric(v)}
    if not numbers:
        return None
    own = [{"label": _words(k)[:1].upper() + _words(k)[1:], "value": v, "format": _format_of(k), "hint": "from the answer"}
           for k, v in numbers.items()][:4]
    if not collection or _is_union(query):
        n = len([s for s in query.get("pipeline") or [] if isinstance(s, dict) and "$unionWith" in s]) + 1
        return {"title": "Answer at a glance", "stats": own, "charts": [],
                "insights": [{"kind": "concentration", "title": f"Combined across {n} datasets", "value": str(n),
                              "detail": "every matching record from each dataset is included"}]}
    filters = _match_filters(query)
    count_keys = [k for k, v in numbers.items() if isinstance(v, int) and _COUNT_KEY.search(k)]
    if count_keys:
        matched = numbers[count_keys[0]]
    else:
        try:
            matched = _count(collection, filters)
        except Exception:  # noqa: BLE001 - PII filter or timeout: no context charts
            return None
    result = _count_analysis(collection, filters, matched)
    context = [stat for stat in result["stats"] if stat["label"] != "Matching records"]
    result["stats"] = (own + context)[:6]
    result["title"] = "Answer at a glance"
    if not result["insights"]:
        key, value = next(iter(numbers.items()))
        result["insights"].append({"kind": "average", "title": _words(key)[:1].upper() + _words(key)[1:],
                                   "value": _short(value), "detail": f"from {matched:,} matching records"})
    return result


def _promote_label(rows):
    """Grouped rows whose label was renamed ({"country": "India", "n": 4}) -> {"_id": "India", "n": 4}."""

    if not rows or not all(isinstance(r, dict) for r in rows) or "_id" in rows[0] or len(rows) < 2:
        return rows
    text_keys = [k for k, v in rows[0].items() if isinstance(v, str)]
    has_number = any(_numeric(v) for v in rows[0].values())
    if len(text_keys) != 1 or not has_number:
        return rows
    key = text_keys[0]
    if not all(isinstance(r.get(key), str) for r in rows):
        return rows
    return [{"_id": r[key], **{k: v for k, v in r.items() if k != key}} for r in rows]


def answer_analysis(query, rows):
    """``visual_analysis`` tool result for any database answer, or None.

    Grouped results get trend + forecast, ranking, share, heatmap and
    concentration views; counts get their share of the collection and a
    breakdown of the matching records; lists get distributions, a ranking,
    comparisons with the collection average and correlations. Every number
    comes from MongoDB through the already-validated query.
    """

    if not rows or not isinstance(query, dict):
        return None
    from backend.validator import unsafe_anywhere

    # Every chart below re-reads the collection with the query's filters or
    # pipeline; refuse the whole analysis if they touch a personal-data field.
    if unsafe_anywhere(query.get("filters") or {}) or unsafe_anywhere(query.get("pipeline") or []):
        return None
    if query.get("operation") == "distinct" and is_pii_field(query.get("field")):
        return None
    schema = get_schema()
    collection = query.get("collection") if query.get("collection") in schema else None
    filters = query.get("filters") if isinstance(query.get("filters"), dict) else {}
    operation = query.get("operation")

    rows = _promote_label(rows) if operation == "aggregate" else rows

    if operation == "count":
        if not collection or not _numeric(rows[0].get("count")):
            return None
        result = _count_analysis(collection, filters, rows[0]["count"])
    elif operation == "aggregate" and len(rows) == 1 and isinstance(rows[0], dict) and rows[0].get("_id") is None:
        result = _single_row_analysis(collection, query, rows[0])
    elif operation == "distinct":
        field = query.get("field")
        if not collection or field not in schema[collection]:
            return None
        result = _distinct_analysis(collection, filters, field, rows)
    elif all(isinstance(r, dict) and "_id" in r for r in rows) and label_value_rows(rows)[0]:
        result = _grouped_analysis(rows, query)
    else:
        result = _document_analysis(collection, rows)

    if not result or not (result["charts"] or result["insights"]):
        result = _fallback_analysis(collection, query, rows)
    try:
        card = _summary_card(collection, rows) if collection else None
    except Exception:  # noqa: BLE001 - the answer's own analysis still stands
        card = None
    if card:
        result = _with_card(result, card)
    if not result or not (result["charts"] or result["insights"]):
        return None
    return {**result, "stats": _unique_stats(result.get("stats") or []), "operation": operation, "collection": collection}


# ---------------------------------------------------------------- data card (summary tables)

PROFILE_TOP = 5


def _dataset_meta(names):
    from backend.db import db

    return {d["name"]: d for d in db["app_datasets"].find(
        {"name": {"$in": list(names)}}, {"name": 1, "label": 1, "shape": 1, "tables": 1, "columns": 1})}


def _summary_measure(shape, rows):
    measures = shape.get("measures") or []
    present = [m for m in measures if any(_numeric(r.get(m)) for r in rows if isinstance(r, dict))]
    return (present or measures or [None])[0]


def _table_ranking(collection, dim, measure, match=None):
    """Every row of a summary table (or of one type of a long table) as (label, value), largest first."""

    docs = _agg_rows(collection, [{"$match": {**(match or {}), measure: {"$type": "number"}}},
                                  {"$project": {"_id": 0, "l": f"${dim}", "v": f"${measure}"}},
                                  {"$sort": {"v": -1}}, {"$limit": 5000}])
    return [(str(d.get("l")), float(d["v"])) for d in docs if d.get("l") not in (None, "")]


def _profile_block(collection, kind, measure):
    """Top names of one type with their share of that type's total (one Enlyft-style panel)."""

    ranking = _table_ranking(collection, "name", measure, {"type": kind})
    total = sum(v for _, v in ranking)
    if len(ranking) < 2 or total <= 0:
        return None
    rows = [{"label": l, "value": v, "share": v / total} for l, v in ranking[:PROFILE_TOP]]
    rest = total - sum(r["value"] for r in rows)
    if rest > 0 and len(ranking) > PROFILE_TOP:
        rows.append({"label": f"Other ({len(ranking) - PROFILE_TOP})", "value": rest, "share": rest / total, "other": True})
    return {"dataset": f"{collection}:{kind}", "title": kind, "measure": _words(measure), "total": total,
            "count": len(ranking), "rows": rows}


def _summary_card(collection, rows):
    """Context for an answer read from a summary table (one row per label with counts).

    Like a technology data card: what share of the whole the answer is, its
    rank, how concentrated the table is, ratios between its measures, and -
    for a long table of several count tables (Type | Name | counts) - the top
    of every other type (industry, country, size, revenue ...) as
    share-of-total panels. Every number is read from the stored rows; counts
    of different types are never added together.
    """

    meta = _dataset_meta([collection]).get(collection) or {}
    shape = meta.get("shape") or {}
    if shape.get("kind") != "summary" or not shape.get("dimension"):
        return None
    dim = shape["dimension"]
    partitioned = shape.get("partition") == "type"
    measures = [m for m in shape.get("measures") or [] if m not in ("type", "name")]
    measure = _summary_measure({"measures": measures}, rows)
    if not measure:
        return None
    dict_rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    kind, match = None, {}
    if partitioned:
        kinds = [r.get("type") for r in dict_rows if isinstance(r.get("type"), str)]
        if not kinds:
            return None
        kind = max(set(kinds), key=kinds.count)
        match = {"type": kind}
    ranking = _table_ranking(collection, dim, measure, match)
    total = sum(v for _, v in ranking)
    if not ranking or total <= 0:
        return None
    originals = {c["name"]: c.get("original") or c["name"] for c in meta.get("columns") or []}
    dim_word = (kind or originals.get(dim) or _pretty(dim)).lower()
    m_word = _words(measure)
    position = {label: i + 1 for i, (label, _) in enumerate(ranking)}

    answered = []
    for r in dict_rows:
        if kind and r.get("type") != kind:
            continue
        label = r.get(dim) if dim in r else (r.get("_id") if isinstance(r.get("_id"), str) else None)
        if label not in (None, "") and _numeric(r.get(measure)):
            answered.append((str(label), float(r[measure]), r))
    stats, insights = [], []
    subset = answered and len(answered) < len(ranking)
    if subset:
        part = sum(v for _, v, _ in answered)
        stats.append({"label": f"Share of all {m_word}", "value": part / total, "format": "percent",
                      "hint": f"{_short(part)} of {_short(total)}{f' ({kind})' if kind else ''}"})
        top_label, top_value, top_row = max(answered, key=lambda a: a[1])
        if top_label in position:
            stats.append({"label": "Rank", "value": position[top_label], "format": "number",
                          "hint": f"{top_label} among {len(ranking):,} {dim_word} values"})
        insights.append({"kind": "leader", "title": f"{top_label} holds {top_value / total:.1%} of all {m_word}",
                         "value": f"#{position.get(top_label, '?')}",
                         "detail": f"{_short(top_value)} of {_short(total)} across {len(ranking):,} {dim_word} values"})
        if len(answered) > 1:
            insights.append({"kind": "concentration", "title": f"These {len(answered)} rows together hold {part / total:.1%}",
                             "value": f"{part / total:.0%}", "detail": f"{_short(part)} {m_word} of {_short(total)}"})
        # Ratio between two measures (e.g. contacts per company) against the whole table.
        other = next((m for m in measures if m != measure and _numeric(top_row.get(m))), None)
        if other and top_value:
            whole = _agg_rows(collection, [{"$match": match}, {"$group": {"_id": None, "a": {"$sum": f"${other}"}}}])
            if whole and whole[0].get("a"):
                mine, base = float(top_row[other]) / top_value, whole[0]["a"] / total
                diff = mine / base - 1 if base else 0
                insights.append({"kind": "jump" if diff >= 0 else "drop",
                                 "title": f"{top_label}: {mine:,.1f} {_words(other)} per {_singular(m_word)}",
                                 "value": f"{diff:+.0%}", "detail": f"vs {base:,.1f} across all {dim_word} values"})
    stats.append({"label": f"Total {m_word}", "value": total, "format": "number",
                  "hint": f"all {len(ranking):,} {dim_word} values"})
    leader, lead_value = ranking[0]
    if len(ranking) >= 4:
        top3 = sum(v for _, v in ranking[:3])
        insights.append({"kind": "concentration", "title": f"Top 3 {dim_word} values hold {top3 / total:.0%} of {m_word}",
                         "value": f"{top3 / total:.0%}", "detail": ", ".join(l for l, _ in ranking[:3])})
    if len(ranking) >= 2 and ranking[1][1]:
        insights.append({"kind": "spread", "title": f"#1 {leader} is {lead_value / ranking[1][1]:.1f}× #2 {ranking[1][0]}",
                         "value": f"{lead_value / total:.0%}", "detail": f"{_short(lead_value)} vs {_short(ranking[1][1])} {m_word}"})

    profile = []
    if partitioned:
        for other_kind in [t.get("type") for t in meta.get("tables") or [] if t.get("type") != kind]:
            block = _profile_block(collection, other_kind, measure)
            if block:
                profile.append(block)
    focus = answered[0][0] if subset and len(answered) == 1 else None
    lead = (f"{focus} has {_short(answered[0][1])} {m_word} ({answered[0][1] / total:.1%} of {_short(total)}), "
            f"rank #{position.get(focus, '?')} of {len(ranking):,} {dim_word} values." if focus else
            f"{_short(total)} {m_word} across {len(ranking):,} {dim_word} values; {leader} leads with "
            f"{lead_value / total:.0%}.")
    if profile:
        lead += " Across the file, " + m_word + " are most often in " + ", ".join(
            f"{b['rows'][0]['label']} ({b['title']}, {b['rows'][0]['share']:.0%})" for b in profile[:4]) + "."
    return {"headline": lead, "stats": stats, "insights": insights, "profile": profile,
            "profile_note": ("Each panel is another Type in the same dataset, shown as share of its own total. "
                             "The file does not split these counts per row of this Type.") if profile else None}


def _singular(word):
    """'companies' -> 'company', 'contacts' -> 'contact' (for 'contacts per company')."""

    if word.endswith("ies"):
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _with_card(result, card):
    base = result or {"title": "Data card", "stats": [], "charts": [], "insights": []}
    return {**base,
            "headline": card["headline"],
            "stats": (base.get("stats") or [])[:3] + card["stats"],
            "insights": card["insights"] + (base.get("insights") or []),
            "profile": card["profile"],
            "profile_note": card.get("profile_note")}


def _unique_stats(stats):
    """Drop repeated headline stats (an answer's own total and the collection
    context can carry the same label); the first one, from the answer, wins."""

    seen, unique = set(), []
    for stat in stats:
        key = str(stat.get("label", "")).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(stat)
    return unique


def _fallback_analysis(collection, query, rows):
    """Answers the main builders cannot chart still get a visual:

    1. a "top 1" grouped answer -> the full ranking it was cut from;
    2. a list whose numbers are written as text ("8K+", "$1.2B") -> ranked by those numbers;
    3. any other list -> what the matching records look like (share + breakdowns).
    """

    pipeline = query.get("pipeline") or []
    if (query.get("operation") == "aggregate" and collection and len(rows) == 1 and isinstance(rows[0], dict)
            and rows[0].get("_id") is not None and any("$limit" in st for st in pipeline if isinstance(st, dict))):
        full = [st for st in pipeline if not (isinstance(st, dict) and "$limit" in st)] + [{"$limit": 30}]
        try:
            ranked = _agg_rows(collection, full)
        except Exception:  # noqa: BLE001 - the original answer stands
            ranked = []
        if len(ranked) > 1 and label_value_rows(ranked)[0]:
            result = _grouped_analysis(ranked, query)
            if result:
                result["title"] = f"{result.get('title', 'Ranking')} (full ranking)"
                return result

    ranking = _text_number_ranking(rows)
    if ranking:
        return ranking

    if collection and rows and not _is_union(query):
        filters = query.get("filters") if isinstance(query.get("filters"), dict) else {}
        filters = filters or _match_filters(query)
        try:
            matched = _count(collection, filters)
        except Exception:  # noqa: BLE001
            return None
        result = _count_analysis(collection, filters, matched)
        result["title"] = f"What the {matched:,} matching records look like"
        return result
    return None


def _text_number_ranking(rows):
    """Rank a list by a column of human-written numbers ("15,000+", "4.3/5", "$1.2B")."""

    from backend.data_catalog import parse_amount  # local: avoids a circular import at load time

    docs = [r for r in rows if isinstance(r, dict)][:200]
    if len(docs) < 2:
        return None
    keys = [k for k in docs[0] if k != "_id"]
    label_key = next((k for k in keys if all(isinstance(d.get(k), str) for d in docs)
                      and len({d.get(k) for d in docs}) >= 0.8 * len(docs)), None)
    if not label_key:
        return None
    for key in keys:
        if key == label_key:
            continue
        values = [d.get(key) for d in docs]
        if not all(isinstance(v, str) for v in values if v is not None):
            continue
        parsed = [(d[label_key], parse_amount(d[key])[0], d[key]) for d in docs if isinstance(d.get(key), str)]
        parsed = [(label, number, text) for label, number, text in parsed if number is not None]
        if len(parsed) >= max(2, 0.6 * len(docs)):
            parsed.sort(key=lambda t: -t[1])
            top = parsed[:15]
            name = _words(key)
            insights = [{"kind": "leader", "title": f"{top[0][0]} is highest", "value": top[0][2],
                         "detail": f"{name} (as written in the data)"}]
            if len(parsed) >= 3:
                insights.append({"kind": "spread", "title": "Highest vs lowest", "value": f"{top[0][2]} vs {parsed[-1][2]}",
                                 "detail": f"{parsed[0][0]} vs {parsed[-1][0]}"})
            return {"title": f"Ranked by {name}", "stats": [
                        {"label": "Rows", "value": len(docs), "format": "number", "hint": "in the answer"},
                        {"label": f"Highest {name}", "value": top[0][1], "format": "number", "hint": top[0][0]}],
                    "charts": [{"kind": "bars", "title": f"{name[:1].upper()}{name[1:]} (lower bound as written)",
                                "format": "number", "rows": [{"label": label, "value": number} for label, number, _ in top]}],
                    "insights": insights}
    return None
