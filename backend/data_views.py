"""Descriptive views of any dataset: one finding and one chart each.

``backend.auto_insights`` looks for *patterns* (trends, outliers, strong
correlations, segment gaps) and reports nothing when a dataset has none. The
views here describe what is always there: the shape of the data, how each
measure is distributed, what each category is made of, the biggest records,
how values vary, when records were created, and so on. They are what makes a
freshly uploaded file show a full page in Insights and the Analytics lab
instead of two or three cards.

Every number is counted from the records passed in; nothing is estimated.
Personal-data columns are never read. Each view is a dict:

    kind, category, title, finding, numbers, why, recommendation, method,
    limitations, columns, impact (0..1), chart, ask

Chart types (drawn by ``openui_test/src/components/lab/mini-charts.tsx``):
``donut``, ``gauge``, ``bars``, ``columns``, ``box``, ``trend``, ``heatmap``,
``pareto`` and ``scatter``.
"""

import math
import statistics
from collections import Counter, defaultdict

from backend.auto_insights import _as_date, _as_number, _fmt, _pct, _pretty, _quantile, pearson

MIN_GROUP = 3
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
ROLE_WORDS = {"numeric": "Numbers", "category": "Categories", "date": "Dates", "text": "Text",
              "id": "Identifiers", "flag": "Yes / no", "pii": "Personal data (hidden)"}


def _short(value):
    """Compact number for axis labels: 1,250 -> 1.3k, 2,400,000 -> 2.4M."""

    magnitude = abs(value)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if magnitude >= limit:
            return f"{value / limit:.1f}".rstrip("0").rstrip(".") + suffix
    if float(value).is_integer():
        return f"{int(value)}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _text(value):
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    return str(value).strip()


def _numbers_of(docs, col):
    return [x for x in (_as_number(d.get(col)) for d in docs) if x is not None]


def _labels_of(docs, col):
    return [_text(v) for v in (d.get(col) for d in docs) if v not in (None, "")]


def _view(kind, category, title, finding, numbers, why, recommendation, method, limitations, columns, impact,
          chart, ask=None):
    return {"kind": kind, "category": category, "title": title, "finding": finding, "numbers": numbers,
            "why": why, "recommendation": recommendation, "method": method, "limitations": limitations,
            "columns": columns, "impact": round(min(1.0, impact), 3), "chart": chart, "ask": ask}


def _by_role(columns, *roles):
    return [c for c, info in columns.items() if info["role"] in roles]


def _categories(columns, most=50):
    out = [c for c, info in columns.items() if info["role"] == "category" and 2 <= info["distinct"] <= most]
    return out + [c for c, info in columns.items() if info["role"] == "flag"]


# ---------------------------------------------------------------- always available


def profile_view(name, docs, columns):
    roles = Counter(info["role"] for info in columns.values())
    rows = [{"label": ROLE_WORDS.get(role, role.title()), "value": n} for role, n in roles.most_common()]
    usable = [c for c, info in columns.items() if info["role"] != "pii"]
    if not rows or not usable:
        return None
    measures, groups = roles.get("numeric", 0), roles.get("category", 0) + roles.get("flag", 0)
    return _view(
        "profile", "overview", f"{len(docs):,} records with {len(columns)} columns",
        f"The dataset holds {len(docs):,} records and {len(columns)} columns: {measures} measure(s) that can be "
        f"totalled or averaged, {groups} column(s) to group by and {roles.get('date', 0)} date column(s).",
        [{"label": "Records", "value": f"{len(docs):,}"}, {"label": "Columns", "value": str(len(columns))},
         {"label": "Measures", "value": str(measures)}, {"label": "Group-by columns", "value": str(groups)}],
        "The mix of column types decides which questions the data can answer: measures give totals and "
        "averages, categories give breakdowns, dates give trends.",
        "Ask for totals by any group-by column, or a trend if a date column exists.",
        "type detected for each column from its values", "Types are detected from the values, not declared.",
        usable[:6], 0.3, {"type": "donut", "rows": rows, "center": "Columns"},
        ask=f"What columns does {name} have and what can I ask about it?",
    )


def completeness_view(name, docs, columns):
    shown = {c: info for c, info in columns.items() if info["role"] != "pii"}
    cells = len(docs) * len(shown)
    if not cells:
        return None
    missing = sum(info["missing"] for info in shown.values())
    filled = 1 - missing / cells
    worst = sorted(shown.items(), key=lambda item: -item[1]["missing"])
    gaps = [(c, info["missing"] / len(docs)) for c, info in worst if info["missing"]]
    full = sum(1 for info in shown.values() if not info["missing"])
    finding = (f"{_pct(filled)} of the {cells:,} cells hold a value; {full} of {len(shown)} columns are complete"
               + (f" and {_pretty(gaps[0][0])} has the most gaps ({_pct(gaps[0][1])} empty)." if gaps else "."))
    return _view(
        "completeness", "data quality", f"{_pct(filled)} of all cells are filled", finding,
        [{"label": "Cells filled", "value": _pct(filled)}, {"label": "Empty cells", "value": f"{missing:,}"},
         {"label": "Complete columns", "value": f"{full} of {len(shown)}"}],
        "Empty cells are left out of totals, averages and groupings without any warning.",
        f"Fill the gaps in {_pretty(gaps[0][0])} before relying on it." if gaps else
        "No action needed: every column can be used as it is.",
        "count of empty or null cells in every column", "Placeholder text such as 'N/A' counts as filled.",
        [c for c, _ in gaps[:6]] or list(shown)[:6], 0.3 + (1 - filled) * 0.4,
        {"type": "gauge", "value": round(filled, 4), "label": "cells filled",
         "rows": [{"label": _pretty(c), "value": round(1 - share, 4)} for c, share in gaps[:6]]},
        ask=f"Which columns in {name} have missing values?",
    )


def uniqueness_view(name, docs, columns):
    shown = [(c, info) for c, info in columns.items() if info["role"] != "pii" and info.get("distinct")]
    if len(shown) < 2:
        return None
    ranked = sorted(shown, key=lambda item: -item[1]["distinct"])
    top, info = ranked[0]
    unique = [c for c, i in shown if i["distinct"] == i.get("present") == len(docs) and len(docs) > 1]
    low = [c for c, i in shown if i["distinct"] <= 5]
    return _view(
        "uniqueness", "overview", f"{_pretty(top)} has the most distinct values ({info['distinct']:,})",
        f"{len(unique)} column(s) hold a different value in every record and {len(low)} hold five values or fewer. "
        f"Columns with few values are the natural ones to group and filter by.",
        [{"label": "Unique per record", "value": str(len(unique))}, {"label": "Five values or fewer", "value": str(len(low))},
         {"label": f"Distinct in {_pretty(top)}", "value": f"{info['distinct']:,}"}],
        "A column that is different in every record identifies a row; one with a handful of values segments the data.",
        f"Group by {_pretty(low[0])} for a first breakdown." if low else "Look for a column to group by before summarising.",
        "distinct value count per column", "Values that differ only by spelling or spacing count as different.",
        [c for c, _ in ranked[:6]], 0.22,
        {"type": "bars", "rows": [{"label": _pretty(c), "value": i["distinct"]} for c, i in ranked[:10]]},
        ask=f"How many distinct values does each column in {name} have?",
    )


# ---------------------------------------------------------------- measures


def histogram(values, bins=12):
    """(rows, clipped): counts in equal-width bins, extreme values left out."""

    values = sorted(values)
    lo, hi = values[0], values[-1]
    q1, q3 = _quantile(values, 0.25), _quantile(values, 0.75)
    iqr = q3 - q1
    if iqr > 0:
        lo, hi = max(lo, q1 - 3 * iqr), min(hi, q3 + 3 * iqr)
    if hi <= lo:
        return None, 0
    inside = [v for v in values if lo <= v <= hi]
    whole = all(float(v).is_integer() for v in inside)
    if whole and hi - lo < bins:
        counts = Counter(int(v) for v in inside)
        return [{"label": str(k), "value": counts.get(k, 0)} for k in range(int(lo), int(hi) + 1)], len(values) - len(inside)
    width = (hi - lo) / bins
    counts = [0] * bins
    for v in inside:
        counts[min(bins - 1, int((v - lo) / width))] += 1
    rows = [{"label": f"{_short(lo + i * width)}–{_short(lo + (i + 1) * width)}", "value": n}
            for i, n in enumerate(counts)]
    return rows, len(values) - len(inside)


def distribution_views(name, docs, columns, metric):
    out = []
    for col in _by_role(columns, "numeric"):
        values = _numbers_of(docs, col)
        if len(values) < 8:
            continue
        rows, clipped = histogram(values)
        if not rows:
            continue
        mean, median = statistics.fmean(values), statistics.median(values)
        spread = statistics.pstdev(values)
        skew = 3 * (mean - median) / spread if spread else 0.0
        label = _pretty(col)
        if skew > 0.5:
            shape = "right-skewed"
            finding = (f"Most records sit below the average: the typical {label.lower()} is {_fmt(median)} but a few "
                       f"high values lift the average to {_fmt(mean)}.")
        elif skew < -0.5:
            shape = "left-skewed"
            finding = (f"Most records sit above the average: the typical {label.lower()} is {_fmt(median)} but a few "
                       f"low values pull the average down to {_fmt(mean)}.")
        else:
            shape = "evenly spread"
            finding = (f"Values are balanced around the middle: the typical {label.lower()} is {_fmt(median)} and "
                       f"the average is {_fmt(mean)}.")
        out.append(_view(
            "distribution", "distribution", f"{label} is {shape} around {_fmt(median)}",
            finding + f" Values run from {_fmt(min(values))} to {_fmt(max(values))}.",
            [{"label": "Median", "value": _fmt(median)}, {"label": "Average", "value": _fmt(mean)},
             {"label": "Lowest", "value": _fmt(min(values))}, {"label": "Highest", "value": _fmt(max(values))}],
            "When the average and the typical value differ, the average misleads; the median describes a normal record.",
            f"Report the median of {label.lower()} alongside the average." if shape != "evenly spread" else
            f"The average of {label.lower()} is a fair summary here.",
            "equal-width histogram, mean, median and standard deviation",
            f"{clipped} extreme value(s) are outside the chart." if clipped else "Bin edges are chosen automatically.",
            [col], 0.3 + min(abs(skew), 1.0) * 0.1 + (0.06 if col == metric else 0),
            {"type": "columns", "rows": rows, "x": label, "y": "records",
             "markers": [{"label": "median", "value": _fmt(median)}, {"label": "average", "value": _fmt(mean)}]},
            ask=f"Show the distribution of {label.lower()} in {name}",
        ))
    return sorted(out, key=lambda v: -v["impact"])


def variability_view(name, docs, columns):
    rows = []
    for col in _by_role(columns, "numeric"):
        values = _numbers_of(docs, col)
        if len(values) < 8:
            continue
        mean = statistics.fmean(values)
        if mean == 0:
            continue
        rows.append((col, statistics.pstdev(values) / abs(mean)))
    if len(rows) < 2:
        return None
    rows.sort(key=lambda item: -item[1])
    top, steady = rows[0], rows[-1]
    return _view(
        "variability", "distribution", f"{_pretty(top[0])} varies the most from record to record",
        f"{_pretty(top[0])} swings {_pct(top[1])} around its average, while {_pretty(steady[0]).lower()} "
        f"stays within {_pct(steady[1])}.",
        [{"label": _pretty(c), "value": _pct(v)} for c, v in rows[:4]],
        "A measure that varies widely is where records really differ; a steady one says little about any single record.",
        f"Segment by {_pretty(top[0]).lower()} to separate the records; treat {_pretty(steady[0]).lower()} as near constant.",
        "coefficient of variation (standard deviation ÷ average)",
        "Measures with an average near zero are left out; the ratio is unstable there.",
        [c for c, _ in rows[:6]], 0.27,
        {"type": "bars", "format": "percent", "rows": [{"label": _pretty(c), "value": round(v, 4)} for c, v in rows[:10]]},
        ask=f"Which numeric columns in {name} vary the most?",
    )


def top_records_view(name, docs, columns, metric, label):
    if not metric:
        return None
    pairs = [(x, i, d) for i, d in enumerate(docs) for x in [_as_number(d.get(metric))] if x is not None]
    if len(pairs) < 5:
        return None
    pairs.sort(key=lambda p: -p[0])
    median = statistics.median(p[0] for p in pairs)
    total = sum(p[0] for p in pairs)

    def named(i, d):
        return str(d.get(label))[:40] if label and d.get(label) not in (None, "") else f"Record {i + 1}"

    rows = [{"label": named(i, d), "value": round(x, 2)} for x, i, d in pairs[:8]]
    if len({r["label"] for r in rows}) < len(rows):
        rows = [{"label": f"{r['label']} (#{n + 1})", "value": r["value"]} for n, r in enumerate(rows)]
    best = pairs[0][0]
    top5 = sum(p[0] for p in pairs[:5])
    measure = _pretty(metric)
    return _view(
        "top_records", "ranking", f"{rows[0]['label']} leads on {measure.lower()} with {_fmt(best)}",
        f"The five largest records hold {_fmt(top5)} of {measure.lower()}"
        + (f", {_pct(top5 / total)} of the total across {len(pairs):,} records." if total > 0 else ".")
        + (f" The leader is {best / median:.1f}× the typical record." if median > 0 else ""),
        [{"label": "Largest", "value": _fmt(best)}, {"label": "Typical (median)", "value": _fmt(median)},
         {"label": "Top 5 share", "value": _pct(top5 / total) if total > 0 else "—"}],
        "The biggest records are where a small change has the largest effect on the total.",
        "Review the leading records first; they carry the most weight.",
        f"records sorted by {metric}, largest first", "Records without a value are left out of the ranking.",
        [metric] + ([label] if label else []), 0.34,
        {"type": "bars", "rows": rows, "reference": {"label": "median", "value": round(median, 2)}},
        ask=f"Show the top 10 records in {name} by {measure.lower()}",
    )


def relationship_view(name, docs, columns):
    """Scatter of the two most related measures (also when the link is modest)."""

    numeric = _by_role(columns, "numeric")[:8]
    best = None
    for i, a in enumerate(numeric):
        for b in numeric[i + 1:]:
            pairs = [(x, y) for d in docs for x, y in [(_as_number(d.get(a)), _as_number(d.get(b)))]
                     if x is not None and y is not None]
            if len(pairs) < 10:
                continue
            r = pearson([p[0] for p in pairs], [p[1] for p in pairs])
            if r is not None and abs(r) < 0.999 and (best is None or abs(r) > abs(best[0])):
                best = (r, a, b, pairs)
    if not best:
        return None
    r, a, b, pairs = best
    strength = "strongly" if abs(r) >= 0.7 else "moderately" if abs(r) >= 0.4 else "weakly"
    sample = pairs[:: max(1, len(pairs) // 300)][:300]
    return _view(
        "relationship", "correlation", f"{_pretty(a)} and {_pretty(b).lower()} are {strength} related (r = {r:.2f})",
        f"Across {len(pairs):,} records, {_pretty(b).lower()} tends to {'rise' if r > 0 else 'fall'} as "
        f"{_pretty(a).lower()} rises. Of every pair of measures, this is the closest link.",
        [{"label": "Pearson r", "value": f"{r:.2f}"}, {"label": "Shared variation", "value": f"{r * r:.0%}"},
         {"label": "Records", "value": f"{len(pairs):,}"}],
        "Related measures can be used to check or estimate each other.",
        "Confirm the link holds inside each segment before acting on it.",
        "Pearson correlation on records with both values", "Correlation is not causation.",
        [a, b], 0.25 + abs(r) * 0.2,
        {"type": "scatter", "x": a, "y": b, "points": [{"x": x, "y": y} for x, y in sample]},
        ask=f"How are {_pretty(a).lower()} and {_pretty(b).lower()} related in {name}?",
    )


# ---------------------------------------------------------------- categories


def composition_views(name, docs, columns):
    out = []
    for col in _categories(columns):
        labels = _labels_of(docs, col)
        if len(labels) < 4 or _yes_value(docs, col):
            continue  # yes/no columns are shown as a rate (flag_rate), not a donut
        counts = Counter(labels)
        k, n = len(counts), len(labels)
        if k < 2:
            continue
        ranked = counts.most_common()
        top, top_n = ranked[0]
        share = top_n / n
        entropy = -sum((c / n) * math.log(c / n) for c in counts.values())
        evenness = entropy / math.log(k)
        label = _pretty(col)
        rows = [{"label": key[:32], "value": c} for key, c in ranked[:5]]
        rest = n - sum(r["value"] for r in rows)
        if rest:
            rows.append({"label": f"Other ({k - 5})", "value": rest})
        if evenness >= 0.97:
            title = f"{label} is evenly split across {k} values"
        else:
            title = f"{top} is the most common {label.lower()} ({_pct(share)})"
        top3 = sum(c for _, c in ranked[:3]) / n
        out.append(_view(
            "composition", "composition", title,
            f"{label} takes {k} values. {top} appears in {top_n:,} of {n:,} records ({_pct(share)}); the least "
            f"common, {ranked[-1][0]}, appears in {ranked[-1][1]:,}. The top three cover {_pct(top3)}.",
            [{"label": "Distinct values", "value": str(k)}, {"label": f"{top[:18]}", "value": _pct(share)},
             {"label": "Top 3 share", "value": _pct(top3)}, {"label": "Balance", "value": f"{evenness:.2f}"}],
            "The mix shows which groups dominate the data and which are too small to compare reliably.",
            f"Compare other measures by {label.lower()}, keeping the small groups in mind." if evenness < 0.97 else
            f"{label} groups are the same size, so they compare fairly.",
            "count of records per value; balance is normalised entropy (1 = perfectly even)",
            "Values that differ only by spelling count as separate groups.",
            [col], 0.26 + (1 - evenness) * 0.12 + (0.04 if 3 <= k <= 8 else 0),
            {"type": "donut", "rows": rows, "center": label[:14]},
            ask=f"Break down {name} by {label.lower()}",
        ))
    return sorted(out, key=lambda v: -v["impact"])


def _box(values):
    values = sorted(values)
    return {"min": values[0], "q1": _quantile(values, 0.25), "median": _quantile(values, 0.5),
            "q3": _quantile(values, 0.75), "max": values[-1], "n": len(values)}


def segment_profile_views(name, docs, columns, metric):
    out = []
    if not metric:
        return out
    for col in _categories(columns, most=30)[:6]:
        groups = defaultdict(list)
        for d in docs:
            key, value = d.get(col), _as_number(d.get(metric))
            if key not in (None, "") and value is not None:
                groups[_text(key)].append(value)
        kept = {k: v for k, v in groups.items() if len(v) >= MIN_GROUP}
        if len(kept) < 2:
            continue
        largest = sorted(kept.items(), key=lambda kv: -len(kv[1]))[:7]
        rows = sorted(({"label": k[:28], **{key: round(val, 2) if key != "n" else val for key, val in _box(v).items()}}
                       for k, v in largest), key=lambda r: -r["median"])
        hi, lo = rows[0], rows[-1]
        gap = hi["median"] / lo["median"] if lo["median"] > 0 else None
        measure, group = _pretty(metric), _pretty(col)
        out.append(_view(
            "segment_profile", "segment comparison",
            f"{hi['label']} has the highest typical {measure.lower()} by {group.lower()}",
            f"The median {measure.lower()} is {_fmt(hi['median'])} for {hi['label']} and {_fmt(lo['median'])} for "
            f"{lo['label']}" + (f", a {gap:.1f}× difference." if gap and gap >= 1.05 else "; the groups are close."),
            [{"label": hi["label"], "value": _fmt(hi["median"])}, {"label": lo["label"], "value": _fmt(lo["median"])},
             {"label": "Groups compared", "value": str(len(rows))}],
            "Comparing the typical record per group shows real differences without a few large records distorting them.",
            f"Look at what sets {hi['label']} apart from {lo['label']}.",
            "median and quartiles per group (box plot)",
            f"Groups with fewer than {MIN_GROUP} records are left out; the largest {len(rows)} groups are shown.",
            [col, metric], 0.3 + (min(gap, 3) / 3 * 0.1 if gap else 0),
            {"type": "box", "rows": rows, "measure": measure},
            ask=f"Compare {measure.lower()} across {group.lower()} in {name}",
        ))
    return sorted(out, key=lambda v: -v["impact"])


def pareto_view(name, docs, columns, metric):
    best = None
    for col in [c for c, info in columns.items() if info["role"] == "category" and 4 <= info["distinct"] <= 50][:6]:
        totals = defaultdict(float)
        for d in docs:
            key = d.get(col)
            if key in (None, ""):
                continue
            value = _as_number(d.get(metric)) if metric else 1.0
            totals[_text(key)] += value or 0.0
        grand = sum(totals.values())
        if grand <= 0 or len(totals) < 4 or any(v < 0 for v in totals.values()):
            continue
        ranked = sorted(totals.items(), key=lambda kv: -kv[1])
        running, needed = 0.0, len(ranked)
        for index, (_, value) in enumerate(ranked, 1):
            running += value
            if running / grand >= 0.8:
                needed = index
                break
        score = 1 - needed / len(ranked)
        if needed >= len(ranked) - 1 and len(ranked) <= 6:
            continue  # "4 of 4 make up 80%" says nothing
        if best is None or score > best[0]:
            best = (score, col, ranked, grand, needed)
    if not best:
        return None
    _, col, ranked, grand, needed = best
    measure = f"total {_pretty(metric).lower()}" if metric else "records"
    rows, running = [], 0.0
    for key, value in ranked[:12]:
        running += value
        rows.append({"label": key[:24], "value": round(value, 2), "cumulative": round(running / grand, 4)})
    group = _pretty(col)
    return _view(
        "pareto", "concentration", f"{needed} of {len(ranked)} {group.lower()} values make up 80% of {measure}",
        f"Ranked from largest to smallest, the first {needed} {group.lower()} value(s) reach 80% of {measure}; "
        f"{ranked[0][0]} alone holds {_pct(ranked[0][1] / grand)}.",
        [{"label": "Values for 80%", "value": f"{needed} of {len(ranked)}"},
         {"label": ranked[0][0][:18], "value": _pct(ranked[0][1] / grand)}, {"label": "Total", "value": _fmt(grand)}],
        "When a few groups carry most of the total, effort spent on them pays back the most.",
        f"Focus first on the {needed} leading {group.lower()} value(s).",
        "group totals sorted largest first, cumulative share", "Groups with no value are left out.",
        [col] + ([metric] if metric else []), 0.3 + (1 - needed / len(ranked)) * 0.12,
        {"type": "pareto", "rows": rows, "threshold": 0.8},
        ask=f"Which {group.lower()} values make up most of {measure} in {name}?",
    )


def association_view(name, docs, columns):
    """The two category columns that depend on each other most (Cramér's V)."""

    cats = [c for c, info in columns.items() if info["role"] in {"category", "flag"} and 2 <= info["distinct"] <= 12][:6]
    best = None
    for i, a in enumerate(cats):
        for b in cats[i + 1:]:
            table = Counter()
            for d in docs:
                x, y = d.get(a), d.get(b)
                if x not in (None, "") and y not in (None, ""):
                    table[(_text(x), _text(y))] += 1
            n = sum(table.values())
            rows = Counter()
            cols = Counter()
            for (x, y), c in table.items():
                rows[x] += c
                cols[y] += c
            k = min(len(rows), len(cols))
            if n < 30 or k < 2:
                continue
            chi = sum((table.get((x, y), 0) - rows[x] * cols[y] / n) ** 2 / (rows[x] * cols[y] / n)
                      for x in rows for y in cols)
            v = math.sqrt(chi / (n * (k - 1)))
            if v < 0.98 and (best is None or v > best[0]):
                best = (v, a, b, table, rows, cols, n)
    if not best or best[0] < 0.1:
        return None
    v, a, b, table, rows, cols, n = best
    row_names = [k for k, _ in rows.most_common(6)]
    col_names = [k for k, _ in cols.most_common(6)]
    cells = [[table.get((x, y), 0) for y in col_names] for x in row_names]
    lifts = [(table[(x, y)] / (rows[x] * cols[y] / n), x, y, table[(x, y)])
             for x in row_names for y in col_names if table.get((x, y), 0) >= 5]
    strength = "strongly" if v >= 0.5 else "moderately" if v >= 0.25 else "weakly"
    finding = f"{_pretty(a)} and {_pretty(b).lower()} are not independent across {n:,} records."
    if lifts:
        lift, x, y, c = max(lifts)
        finding += f" {x} with {y} occurs {c:,} times, {lift:.1f}× what chance alone would give."
    return _view(
        "association", "correlation", f"{_pretty(a)} and {_pretty(b).lower()} are {strength} linked (V = {v:.2f})",
        finding,
        [{"label": "Cramér's V", "value": f"{v:.2f}"}, {"label": "Records", "value": f"{n:,}"},
         {"label": "Combinations", "value": str(len(table))}],
        "Linked categories overlap: a pattern seen in one may really belong to the other.",
        f"When comparing by {_pretty(a).lower()}, check the result also holds within each {_pretty(b).lower()}.",
        "cross-tabulation, chi-square, Cramér's V (0 = unrelated, 1 = fully determined)",
        "Small groups make the measure unstable; the six most common values of each column are shown.",
        [a, b], 0.25 + v * 0.2,
        {"type": "heatmap", "rows": row_names, "cols": col_names, "cells": cells, "x": _pretty(b), "y": _pretty(a)},
        ask=f"How does {_pretty(a).lower()} relate to {_pretty(b).lower()} in {name}?",
    )


def group_totals_views(name, docs, columns, metric):
    """Total (or count) per group, as ranked bars, for the categories not shown as a donut."""

    out = []
    for col in [c for c, info in columns.items() if info["role"] == "category" and 3 <= info["distinct"] <= 50][:6]:
        totals, counts = defaultdict(float), Counter()
        for d in docs:
            key = d.get(col)
            if key in (None, ""):
                continue
            value = _as_number(d.get(metric)) if metric else 1.0
            if value is None:
                continue
            totals[_text(key)] += value
            counts[_text(key)] += 1
        if len(totals) < 3:
            continue
        ranked = sorted(totals.items(), key=lambda kv: -kv[1])
        grand = sum(totals.values())
        averages = {k: totals[k] / counts[k] for k in totals if counts[k]}
        best_avg = max(averages, key=averages.get)
        measure = f"total {_pretty(metric).lower()}" if metric else "records"
        group = _pretty(col)
        out.append(_view(
            "group_totals", "ranking", f"{ranked[0][0]} leads {group.lower()} on {measure}",
            f"{ranked[0][0]} has {_fmt(ranked[0][1])} of {measure}"
            + (f" ({_pct(ranked[0][1] / grand)})" if grand > 0 else "")
            + f", ahead of {ranked[1][0]} with {_fmt(ranked[1][1])}."
            + (f" Per record, {best_avg} averages the most ({_fmt(averages[best_avg])})." if metric else ""),
            [{"label": ranked[0][0][:20], "value": _fmt(ranked[0][1])}, {"label": ranked[1][0][:20], "value": _fmt(ranked[1][1])},
             {"label": "Groups", "value": str(len(ranked))}],
            "Totals show where the volume is; averages per record show where each record is worth most.",
            f"Compare {ranked[0][0]} with {best_avg} to separate size from performance." if metric and best_avg != ranked[0][0]
            else f"Treat {ranked[0][0]} as the reference group for {group.lower()}.",
            f"{'sum of ' + metric if metric else 'count of records'} per {col}",
            "Large groups lead on totals partly because they are large.",
            [col] + ([metric] if metric else []), 0.29,
            {"type": "bars", "rows": [{"label": k[:32], "value": round(v, 2)} for k, v in ranked[:10]]},
            ask=f"Show {measure} by {group.lower()} in {name}",
        ))
    return out


YES_WORDS = {"yes", "true", "1", "y", "active", "won", "left", "churned"}


def _yes_value(docs, col):
    """The 'yes' spelling of a two-valued column, or None when it is not a yes/no column."""

    counts = Counter(v.lower() for v in _labels_of(docs, col))
    return next((k for k in counts if k in YES_WORDS), None) if len(counts) == 2 else None


def outcome_rate_view(name, docs, columns):
    """The yes-rate of a yes/no column in each group of a category column."""

    flags = [c for c, info in columns.items() if info["role"] in {"flag", "category"} and info.get("distinct") == 2
             and _yes_value(docs, c)]
    groups = [c for c, info in columns.items() if info["role"] == "category" and 3 <= info["distinct"] <= 20]
    best = None
    for flag in flags[:3]:
        yes = _yes_value(docs, flag)
        for col in groups[:6]:
            tally = defaultdict(lambda: [0, 0])
            for d in docs:
                key, value = d.get(col), d.get(flag)
                if key in (None, "") or value in (None, ""):
                    continue
                tally[_text(key)][0] += 1
                tally[_text(key)][1] += _text(value).lower() == yes
            rates = {k: h / n for k, (n, h) in tally.items() if n >= 5}
            if len(rates) < 2:
                continue
            spread = max(rates.values()) - min(rates.values())
            if best is None or spread > best[0]:
                best = (spread, flag, col, rates, tally)
    if not best:
        return None
    spread, flag, col, rates, tally = best
    ranked = sorted(rates.items(), key=lambda kv: -kv[1])
    overall = sum(h for _, h in tally.values()) / max(1, sum(n for n, _ in tally.values()))
    outcome, group = _pretty(flag), _pretty(col)
    return _view(
        "outcome_rate", "segment comparison", f"{outcome} is highest for {ranked[0][0]} ({_pct(ranked[0][1])})",
        f"The {outcome.lower()} rate is {_pct(ranked[0][1])} in {ranked[0][0]} and {_pct(ranked[-1][1])} in "
        f"{ranked[-1][0]}, against {_pct(overall)} overall, a gap of {spread * 100:.1f} points across {group.lower()}.",
        [{"label": ranked[0][0][:20], "value": _pct(ranked[0][1])}, {"label": ranked[-1][0][:20], "value": _pct(ranked[-1][1])},
         {"label": "Overall", "value": _pct(overall)}],
        "An outcome that differs by group shows where to act first.",
        f"Look at what is different in {ranked[0][0]} to explain its higher {outcome.lower()} rate.",
        f"share of '{_yes_value(docs, flag)}' in {flag} per {col}", "Groups with fewer than 5 records are left out.",
        [flag, col], 0.3 + min(spread, 0.5) * 0.4,
        {"type": "bars", "format": "percent", "rows": [{"label": k[:32], "value": round(v, 4)} for k, v in ranked[:10]],
         "reference": {"label": "overall", "value": round(overall, 4)}},
        ask=f"What is the {outcome.lower()} rate by {group.lower()} in {name}?",
    )


def flag_rate_views(name, docs, columns):
    """Share of 'yes' for every two-valued column (churn, returned, active...)."""

    rows = []
    for col, info in columns.items():
        if info["role"] not in {"flag", "category"} or info.get("distinct") != 2:
            continue
        values = _labels_of(docs, col)
        counts = Counter(v.lower() for v in values)
        yes = _yes_value(docs, col)
        if not yes or len(values) < 5:
            continue
        rows.append((col, counts[yes] / len(values), len(values)))
    if not rows:
        return None
    rows.sort(key=lambda r: -r[1])
    col, rate, n = rows[0]
    return _view(
        "flag_rate", "composition", f"{_pct(rate)} of records are marked yes for {_pretty(col).lower()}",
        f"Of {n:,} records with a value, {_pct(rate)} say yes to {_pretty(col).lower()}"
        + (f"; {len(rows) - 1} other yes/no column(s) are shown too." if len(rows) > 1 else "."),
        [{"label": _pretty(c), "value": _pct(r)} for c, r, _ in rows[:4]],
        "Yes/no columns are usually outcomes (churned, returned, active); their rate is a headline KPI.",
        f"Break the {_pretty(col).lower()} rate down by group to see where it is highest.",
        "share of 'yes' values among records with a value", "Empty values are left out of the rate.",
        [c for c, _, _ in rows[:6]], 0.31,
        {"type": "gauge", "value": round(rate, 4), "label": _pretty(col).lower(),
         "rows": [{"label": _pretty(c), "value": round(r, 4)} for c, r, _ in rows[1:6]]},
        ask=f"What share of records in {name} have {_pretty(col).lower()} = yes, by group?",
    )


def measure_ranges_view(name, docs, columns):
    """Every measure side by side: lowest, quartiles, median and highest."""

    rows = []
    for col in _by_role(columns, "numeric")[:10]:
        values = _numbers_of(docs, col)
        if len(values) >= 4:
            rows.append({"label": _pretty(col)[:28], **{k: round(v, 2) if k != "n" else v for k, v in _box(values).items()}})
    if not rows:
        return None
    widest = max(rows, key=lambda r: (r["max"] - r["min"]) / (abs(r["median"]) or 1))
    return _view(
        "measure_ranges", "overview", f"{len(rows)} measure(s) at a glance",
        f"Each line runs from the lowest to the highest value, with the box covering the middle half of records. "
        f"{widest['label']} has the widest range relative to its typical value ({_fmt(widest['min'])} to {_fmt(widest['max'])}).",
        [{"label": r["label"], "value": f"{_fmt(r['median'])} typical"} for r in rows[:4]],
        "Seeing every measure's range together shows the scale of the data and which columns hold unusual values.",
        "Use the median, not the extremes, when describing a normal record.",
        "minimum, quartiles, median and maximum of each numeric column",
        "Each measure has its own scale; compare shapes, not lengths, across lines.",
        [r["label"] for r in rows[:6]], 0.26,
        {"type": "ranges", "rows": rows},
        ask=f"Summarise every numeric column in {name}: minimum, median and maximum",
    )


def rare_values_view(name, docs, columns):
    """Category values seen only once or twice: often typos or one-off entries."""

    found = []
    for col in [c for c, info in columns.items() if info["role"] == "category"]:
        counts = Counter(_labels_of(docs, col))
        rare = [k for k, c in counts.items() if c <= 2]
        if rare and len(counts) >= 4 and len(rare) < len(counts) * 0.6:
            found.append((col, len(rare), len(counts), rare))
    if not found:
        return None
    found.sort(key=lambda f: -f[1])
    col, n_rare, k, rare = found[0]
    return _view(
        "rare_values", "data quality", f"{n_rare} rare value(s) in {_pretty(col).lower()}",
        f"{n_rare} of {k} {_pretty(col).lower()} values appear in only one or two records, for example "
        + ", ".join(f"'{r[:24]}'" for r in rare[:3]) + ". Rare values are often spelling variants of common ones.",
        [{"label": _pretty(c), "value": f"{r} of {kk} rare"} for c, r, kk, _ in found[:4]],
        "A misspelled value splits one group into two, so its totals come out too small.",
        f"Check the rare {_pretty(col).lower()} values and merge any that are variants.",
        "values that occur at most twice per category column", "Some rare values are genuine.",
        [c for c, *_ in found[:6]], 0.24,
        {"type": "bars", "rows": [{"label": _pretty(c), "value": r} for c, r, _, _ in found[:10]]},
        ask=f"Which {_pretty(col).lower()} values appear only once or twice in {name}?",
    )


def text_terms_view(name, docs, columns):
    """Most frequent words in free-text columns (names, notes, descriptions)."""

    stop = {"the", "and", "for", "with", "from", "this", "that", "are", "was", "not", "but", "you", "your",
            "our", "has", "have", "had", "will", "all", "any", "can", "into", "per", "its", "of", "to", "in", "a", "an"}
    words, cols = Counter(), []
    for col in _by_role(columns, "text", "id"):
        texts = [v for v in (d.get(col) for d in docs) if isinstance(v, str) and len(v) > 3 and " " in v.strip()]
        if len(texts) < 5:
            continue
        cols.append(col)
        for text in texts:
            for word in {w.strip(".,;:()[]'\"!?").lower() for w in text.split()}:
                if len(word) >= 3 and word not in stop and not word.isdigit():
                    words[word] += 1
    common = [(w, c) for w, c in words.most_common(12) if c >= 2]
    if len(common) < 3:
        return None
    return _view(
        "text_terms", "text", f"'{common[0][0]}' is the most frequent word in the text columns",
        f"Across {', '.join(_pretty(c).lower() for c in cols[:3])}, '{common[0][0]}' appears in {common[0][1]:,} records, "
        f"followed by '{common[1][0]}' and '{common[2][0]}'.",
        [{"label": w, "value": f"{c:,} records"} for w, c in common[:4]],
        "Recurring words show what the free text is mostly about, without reading every record.",
        f"Search for records mentioning '{common[0][0]}' to see them together.",
        "words of 3+ letters counted once per record, common filler words removed",
        "Synonyms and plurals are counted separately.",
        cols[:6], 0.23,
        {"type": "bars", "rows": [{"label": w, "value": c} for w, c in common[:10]]},
        ask=f"Which records in {name} mention '{common[0][0]}'?",
    )


# ---------------------------------------------------------------- dates


def _dates_of(docs, columns):
    for col in _by_role(columns, "date"):
        dated = [(when, d) for d in docs for when in [_as_date(d.get(col))] if when]
        if len(dated) >= 4:
            return col, dated
    return None, []


def activity_view(name, docs, columns):
    col, dated = _dates_of(docs, columns)
    if not col:
        return None
    buckets = Counter((when.year, when.month) for when, _ in dated)
    if len(buckets) < 2:
        return None
    first, last = min(buckets), max(buckets)
    periods, (y, m) = [], first
    while (y, m) <= last and len(periods) < 240:
        periods.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    rows = [{"label": f"{y}-{m:02d}", "value": buckets.get((y, m), 0)} for y, m in periods]
    busiest = max(rows, key=lambda r: r["value"])
    empty = sum(1 for r in rows if not r["value"])
    start, end = min(w for w, _ in dated), max(w for w, _ in dated)
    return _view(
        "activity", "timeline", f"Records span {start:%b %Y} to {end:%b %Y} ({len(rows)} months)",
        f"{len(dated):,} records carry a {_pretty(col).lower()}. The busiest month is {busiest['label']} with "
        f"{busiest['value']:,} records" + (f"; {empty} month(s) in the range have none." if empty else "."),
        [{"label": "First record", "value": f"{start:%d %b %Y}"}, {"label": "Latest record", "value": f"{end:%d %b %Y}"},
         {"label": "Busiest month", "value": busiest["label"]}, {"label": "Records per month", "value": _fmt(len(dated) / len(rows))}],
        "The period covered sets how far back any trend or comparison can go, and gaps show missing loads.",
        "Check the empty months before comparing periods." if empty else "Any month in the range can be compared with any other.",
        f"records counted per month of {col}", "Records without a date are left out.",
        [col], 0.3, {"type": "trend", "rows": rows},
        ask=f"How many records per month are in {name}?",
    )


def seasonality_view(name, docs, columns, metric):
    col, dated = _dates_of(docs, columns)
    if not col or len(dated) < 28:
        return None
    days = {when.date() for when, _ in dated}
    by_weekday = len(days) >= 20 and len({day.day for day in days}) > 3
    months = {(when.year, when.month) for when, _ in dated}
    if not by_weekday and len(months) < 12:
        return None
    totals, names = Counter(), (WEEKDAYS if by_weekday else MONTHS)
    for when, d in dated:
        value = _as_number(d.get(metric)) if metric else 1.0
        totals[when.weekday() if by_weekday else when.month - 1] += value or 0.0
    grand = sum(totals.values())
    if grand <= 0:
        return None
    rows = [{"label": names[i], "value": round(totals.get(i, 0.0), 2)} for i in range(len(names))]
    hi, lo = max(rows, key=lambda r: r["value"]), min(rows, key=lambda r: r["value"])
    measure = _pretty(metric).lower() if metric else "records"
    unit = "day of the week" if by_weekday else "month of the year"
    return _view(
        "seasonality", "timeline", f"{hi['label']} is the strongest {unit} for {measure}",
        f"{hi['label']} holds {_pct(hi['value'] / grand)} of {measure} and {lo['label']} holds "
        f"{_pct(lo['value'] / grand)}; an even split would be {_pct(1 / len(names))} each.",
        [{"label": f"Strongest: {hi['label']}", "value": _pct(hi["value"] / grand)},
         {"label": f"Weakest: {lo['label']}", "value": _pct(lo["value"] / grand)},
         {"label": "Even share", "value": _pct(1 / len(names))}],
        "A repeating rhythm explains swings that would otherwise look like real change.",
        f"Compare like with like: {hi['label']} against {hi['label']}, not against {lo['label']}.",
        f"total {measure} per {unit} of {col}",
        "The pattern mixes every year in the data; a single unusual period can tilt it.",
        [col] + ([metric] if metric else []), 0.28 + (hi["value"] / grand - 1 / len(names)) * 0.6,
        {"type": "columns", "rows": rows, "x": unit.capitalize(), "y": measure},
        ask=f"Which {unit} has the most {measure} in {name}?",
    )


# ---------------------------------------------------------------- entry point


def build(name, docs, columns, metric=None, label=None):
    """Every view this dataset supports, most informative first within each kind."""

    views = []
    builders = (
        lambda: profile_view(name, docs, columns),
        lambda: completeness_view(name, docs, columns),
        lambda: distribution_views(name, docs, columns, metric),
        lambda: composition_views(name, docs, columns),
        lambda: top_records_view(name, docs, columns, metric, label),
        lambda: segment_profile_views(name, docs, columns, metric),
        lambda: flag_rate_views(name, docs, columns),
        lambda: outcome_rate_view(name, docs, columns),
        lambda: group_totals_views(name, docs, columns, metric),
        lambda: pareto_view(name, docs, columns, metric),
        lambda: activity_view(name, docs, columns),
        lambda: seasonality_view(name, docs, columns, metric),
        lambda: association_view(name, docs, columns),
        lambda: relationship_view(name, docs, columns),
        lambda: variability_view(name, docs, columns),
        lambda: uniqueness_view(name, docs, columns),
        lambda: measure_ranges_view(name, docs, columns),
        lambda: rare_values_view(name, docs, columns),
        lambda: text_terms_view(name, docs, columns),
    )
    for builder in builders:
        try:
            result = builder()
        except Exception:  # noqa: BLE001 - one failing view never hides the others
            from backend.observability import logger
            logger.warning("data view failed for %s", name, exc_info=True)
            continue
        if isinstance(result, list):
            views.extend(result)
        elif result:
            views.append(result)
    return views


# Kinds that say the same thing as a pattern from backend.auto_insights; the
# descriptive one is dropped when the pattern is already on the page.
SAME_AS = {"relationship": "correlation", "completeness": "missing_values",
           "segment_profile": "segment_gap", "group_totals": "top_performer", "activity": "trend"}


def pick(views, exclude=()):
    """One view per kind (the first, i.e. most informative), never a repeat."""

    chosen, seen = [], set(exclude)
    for view in views:
        if view["kind"] in seen or SAME_AS.get(view["kind"]) in seen:
            continue
        seen.add(view["kind"])
        chosen.append(view)
    return chosen
