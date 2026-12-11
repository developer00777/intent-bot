"""Automated insights for any dataset, computed from the actual records.

Unlike the chat's per-answer findings, this scans a whole dataset and
discovers, without hard-coding its structure:

* trends, growth/decline and unexpected period-over-period changes
* outliers (Tukey fences) and anomalous periods (robust z-score)
* correlations between numeric columns
* segment comparisons, top/bottom performers and concentration
* data-quality issues (missing values, duplicates, constant columns)
* a linear forecast where the trend is strong enough to support one

Every insight states what was found, the supporting numbers, why it
matters, the evidence (dataset, columns, method, an equivalent MongoDB
pipeline where one exists), a recommendation, a confidence level with its
reason, and its limitations. Insights are ranked by impact x confidence.

Personal-data columns are never analysed or shown. Statistics are plain
Python (no pandas/scipy dependency).
"""

import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime

from backend.db import read_db
from backend.guardrails import is_pii_field

MAX_ROWS = 50_000
MIN_GROUP = 5          # smallest segment used in a comparison
MIN_CORR_N = 20
ID_NAME = re.compile(r"(^|_)(id|uuid|guid|key|code|number|no|zip|postal|pincode)$", re.I)
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")

CONFIDENCE_WEIGHT = {"high": 1.0, "medium": 0.7, "low": 0.4}


# ---------------------------------------------------------------- helpers


def _pretty(name):
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))  # MonthlyIncome -> Monthly Income
    text = " ".join(text.replace("_", " ").replace(".", " ").split())
    return text[:1].upper() + text[1:].lower()


def _fmt(value):
    if value is None:
        return "—"
    if isinstance(value, float) and not value.is_integer():
        if abs(value) >= 100:
            return f"{value:,.0f}"
        return f"{value:,.2f}"
    return f"{int(value):,}"


def _pct(value):
    return f"{value * 100:.1f}%"


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _as_date(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str) and ISO_DATE.match(value):
        try:
            return datetime.fromisoformat(value[:19].replace("Z", ""))
        except ValueError:
            return None
    return None


def _quantile(sorted_values, q):
    if not sorted_values:
        return None
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def linear_fit(ys):
    """Least squares on 0..n-1. Returns slope, intercept, r2."""

    n = len(ys)
    if n < 3:
        return None
    xs = list(range(n))
    mx, my = (n - 1) / 2, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot else 0.0
    return {"slope": slope, "intercept": intercept, "r2": max(0.0, r2)}


def _confidence(n, strength):
    """Confidence from sample size and effect strength (0..1)."""

    if n >= 100 and strength >= 0.6:
        return "high", f"{n:,} records and a strong effect"
    if n >= 30 and strength >= 0.35:
        return "medium", f"{n:,} records and a moderate effect"
    return "low", f"only {n:,} records or a weak effect"


# ---------------------------------------------------------------- profiling


def profile_columns(docs):
    """Role of each column: numeric, category, date, text or id (PII skipped)."""

    values = defaultdict(list)
    for doc in docs:
        for key, value in doc.items():
            if key == "_id" or isinstance(value, (dict, list)):
                continue
            values[key].append(value)
    n = len(docs)
    columns = {}
    for name, vals in values.items():
        if is_pii_field(name):
            columns[name] = {"role": "pii", "missing": n - len(vals)}
            continue
        present = [v for v in vals if v not in (None, "")]
        missing = n - len(present)
        nums = [x for x in (_as_number(v) for v in present) if x is not None]
        dates = [d for d in (_as_date(v) for v in present) if d is not None] if len(nums) < len(present) * 0.9 else []
        distinct = len({str(v) for v in present})
        info = {"missing": missing, "distinct": distinct, "present": len(present)}
        if present and len(dates) >= len(present) * 0.9:
            role = "date"
        elif present and len(nums) >= len(present) * 0.9:
            integers = all(float(x).is_integer() for x in nums)
            # An unnamed id column is a run of distinct, near-consecutive integers
            # (1..n); distinct integers alone could be any measure.
            sequential = (integers and distinct >= len(present) * 0.98 and len(present) > 20
                          and max(nums) - min(nums) + 1 <= distinct * 1.5)
            if ID_NAME.search(name) or sequential:
                role = "id"
            elif distinct <= 2:
                role = "flag"
            else:
                role = "numeric"
        elif present and 2 <= distinct <= max(50, min(200, len(present) // 10)) and distinct < len(present) * 0.6:
            role = "category"
        elif present and distinct >= len(present) * 0.9:
            role = "id"
        else:
            role = "text"
        info["role"] = role
        columns[name] = info
    return columns


def _label_column(columns):
    """A human name column for examples (company_name, name, title...)."""

    for name, info in columns.items():
        if info["role"] in {"id", "text"} and re.search(r"name|title|label", name, re.I):
            return name
    return None


# ---------------------------------------------------------------- insight builders


def _insight(kind, category, title, finding, numbers, why, evidence, recommendation, confidence, reason,
             limitations, impact, chart=None):
    return {
        "kind": kind,
        "category": category,
        "title": title,
        "finding": finding,
        "numbers": numbers,
        "why_it_matters": why,
        "evidence": evidence,
        "recommendation": recommendation,
        "confidence": confidence,
        "confidence_reason": reason,
        "limitations": limitations,
        "impact": round(impact, 3),
        "priority": round(impact * CONFIDENCE_WEIGHT[confidence], 3),
        "chart": chart,
    }


def quality_insights(name, docs, columns):
    out = []
    n = len(docs)
    gaps = sorted(((c, i["missing"] / n) for c, i in columns.items() if n and i["missing"] / n >= 0.05),
                  key=lambda item: -item[1])
    if gaps:
        worst, share = gaps[0]
        out.append(_insight(
            "missing_values", "data quality",
            f"{len(gaps)} column{'s' if len(gaps) > 1 else ''} have missing values",
            f"{_pretty(worst)} is empty in {_pct(share)} of records"
            + (f"; {len(gaps) - 1} more column(s) are at least 5% empty." if len(gaps) > 1 else "."),
            [{"label": _pretty(c), "value": _pct(s)} for c, s in gaps[:6]],
            "Answers that filter, group or average on these columns silently leave out the empty records.",
            {"dataset": name, "columns": [c for c, _ in gaps[:6]], "method": "count of empty or null values per column",
             "pipeline": [{"$match": {worst: {"$in": [None, ""]}}}, {"$count": "missing"}]},
            f"Fill or confirm the gaps in {_pretty(worst)} at the source before relying on it.",
            "high", "counted directly on every analysed record",
            "Empty strings and nulls are counted; placeholder values like 'N/A' are not.",
            min(1.0, 0.4 + share),
            chart={"type": "bars", "rows": [{"label": _pretty(c), "value": round(s, 4)} for c, s in gaps[:10]],
                   "format": "percent"},
        ))
    keys = Counter(tuple(sorted((k, str(v)) for k, v in d.items() if k != "_id")) for d in docs)
    dupes = sum(c - 1 for c in keys.values() if c > 1)
    if dupes:
        out.append(_insight(
            "duplicates", "data quality", f"{dupes:,} duplicate records",
            f"{dupes:,} of {n:,} records ({_pct(dupes / n)}) repeat another record exactly.",
            [{"label": "Duplicate records", "value": f"{dupes:,}"}, {"label": "Share", "value": _pct(dupes / n)}],
            "Duplicates inflate counts and totals.",
            {"dataset": name, "columns": ["all columns"], "method": "exact match on every field except _id"},
            "Remove the duplicates or confirm they are genuine repeat events.",
            "high", "exact comparison of every field", "Near-duplicates (typos, spacing) are not detected.",
            min(1.0, 0.5 + dupes / n),
        ))
    constant = [c for c, i in columns.items() if i.get("distinct") == 1 and i.get("present", 0) == n and n > 10]
    if constant:
        out.append(_insight(
            "constant", "data quality", f"{len(constant)} column(s) hold a single value",
            ", ".join(_pretty(c) for c in constant[:5]) + " never vary, so they cannot explain any difference.",
            [{"label": _pretty(c), "value": "1 distinct value"} for c in constant[:5]],
            "Constant columns add noise to analysis and charts.",
            {"dataset": name, "columns": constant[:5], "method": "distinct value count"},
            "Hide them from dashboards or check whether the export dropped variation.",
            "high", "distinct count over every record", "Only exact equality is checked.", 0.25,
        ))
    return out


def outlier_insights(name, docs, columns, label):
    out = []
    for col, info in columns.items():
        if info["role"] != "numeric":
            continue
        pairs = [(x, d) for d in docs for x in [_as_number(d.get(col))] if x is not None]
        if len(pairs) < 20:
            continue
        vals = sorted(x for x, _ in pairs)
        q1, q3 = _quantile(vals, 0.25), _quantile(vals, 0.75)
        iqr = q3 - q1
        if iqr <= 0:
            continue
        hi, lo = q3 + 3 * iqr, q1 - 3 * iqr
        extreme = [(x, d) for x, d in pairs if x > hi or x < lo]
        if not extreme or len(extreme) > len(pairs) * 0.05:
            continue  # none, or so many that the distribution is just skewed
        extreme.sort(key=lambda p: -abs(p[0] - statistics.median(vals)))
        examples = [{"label": str(d.get(label) or f"record {i + 1}") if label else f"value {i + 1}", "value": x}
                    for i, (x, d) in enumerate(extreme[:5])]
        median = statistics.median(vals)
        top = extreme[0][0]
        ratio = top / median if median else None
        share = len(extreme) / len(pairs)
        out.append(_insight(
            "outlier", "anomaly",
            f"{len(extreme)} extreme value{'s' if len(extreme) > 1 else ''} in {_pretty(col)}",
            f"{len(extreme)} record(s) fall far outside the normal range of {_pretty(col)} "
            f"({_fmt(lo if lo > 0 else 0)}–{_fmt(hi)}); the most extreme is {_fmt(top)}"
            + (f", {ratio:.1f}× the median of {_fmt(median)}." if ratio and ratio > 1 else "."),
            [{"label": "Median", "value": _fmt(median)}, {"label": "Upper fence (Q3 + 3×IQR)", "value": _fmt(hi)},
             {"label": "Extreme records", "value": f"{len(extreme)} of {len(pairs):,}"}],
            "A few extreme records can dominate totals and averages, or point to data-entry errors.",
            {"dataset": name, "columns": [col] + ([label] if label else []), "method": "Tukey fences, 3 × IQR",
             "pipeline": [{"$match": {col: {"$gt": round(hi, 4)}}}, {"$sort": {col: -1}}, {"$limit": 10}]},
            "Check these records: correct them if they are errors, or report them separately if genuine.",
            "high" if len(pairs) >= 100 else "medium", f"{len(pairs):,} values, fixed statistical rule",
            "An extreme value is not necessarily wrong; the rule assumes most values are typical.",
            min(1.0, 0.45 + min(ratio or 1, 20) / 40 + share),
            chart={"type": "bars", "rows": [{"label": e["label"][:40], "value": e["value"]} for e in examples],
                   "reference": {"label": "median", "value": median}},
        ))
    return sorted(out, key=lambda i: -i["impact"])[:3]


def _fences(docs, col, k=3.0):
    vals = sorted(x for x in (_as_number(d.get(col)) for d in docs) if x is not None)
    if len(vals) < 4:
        return None
    q1, q3 = _quantile(vals, 0.25), _quantile(vals, 0.75)
    iqr = q3 - q1
    return (q1 - k * iqr, q3 + k * iqr) if iqr > 0 else None


def _inside(value, fence):
    return fence is None or fence[0] <= value <= fence[1]


def correlation_insights(name, docs, columns):
    numeric = [c for c, i in columns.items() if i["role"] == "numeric"][:12]
    fences = {c: _fences(docs, c) for c in numeric}
    found = []
    for i, a in enumerate(numeric):
        for b in numeric[i + 1:]:
            pairs = [(x, y) for d in docs for x, y in [(_as_number(d.get(a)), _as_number(d.get(b)))]
                     if x is not None and y is not None]
            if len(pairs) < MIN_CORR_N:
                continue
            # A handful of extreme values can create or hide a correlation, so
            # they are left out (and the exclusion is reported).
            kept = [p for p in pairs if _inside(p[0], fences[a]) and _inside(p[1], fences[b])]
            excluded = len(pairs) - len(kept)
            if len(kept) < MIN_CORR_N:
                continue
            r = pearson([p[0] for p in kept], [p[1] for p in kept])
            if r is None or abs(r) < 0.5 or abs(r) > 0.999:
                continue  # weak, or the same quantity in two units
            found.append((abs(r), r, a, b, kept, excluded))
    out = []
    for strength, r, a, b, pairs, excluded in sorted(found, key=lambda f: -f[0])[:3]:
        n = len(pairs)
        t = r * math.sqrt((n - 2) / max(1e-9, 1 - r * r))
        confidence, reason = _confidence(n, strength)
        if abs(t) < 3:
            confidence, reason = "low", f"r = {r:.2f} on {n} records is not clearly different from chance"
        direction = "rises" if r > 0 else "falls"
        sample = pairs[:: max(1, n // 300)][:300]
        out.append(_insight(
            "correlation", "correlation",
            f"{_pretty(b)} {direction} with {_pretty(a).lower()} (r = {r:.2f})",
            f"Across {n:,} records, higher {_pretty(a).lower()} goes with "
            f"{'higher' if r > 0 else 'lower'} {_pretty(b).lower()}; r = {r:.2f}, so {r * r:.0%} of the variation is shared.",
            [{"label": "Pearson r", "value": f"{r:.2f}"}, {"label": "Shared variation (r²)", "value": f"{r * r:.0%}"},
             {"label": "Records", "value": f"{n:,}"}],
            "Related measures can be used to predict or sanity-check each other.",
            {"dataset": name, "columns": [a, b], "method": "Pearson correlation on records with both values"},
            f"Use {_pretty(a).lower()} as a leading indicator for {_pretty(b).lower()}, after confirming the relationship holds by segment.",
            confidence, reason, "Correlation is not causation; one large segment can create or hide the pattern."
            + (f" {excluded} record(s) with extreme values were left out." if excluded else ""),
            0.35 + strength * 0.5,
            chart={"type": "scatter", "x": a, "y": b, "points": [{"x": x, "y": y} for x, y in sample]},
        ))
    return out


def _metric(columns):
    """Main business measure: the numeric column that looks most like money/volume."""

    numeric = [c for c, i in columns.items() if i["role"] == "numeric"]
    preferred = ["revenue", "sales", "amount", "spend", "income", "profit", "total", "value", "salary",
                 "cost", "price", "quantity", "qty"]
    for word in preferred:
        for c in numeric:
            if word in c.lower():
                return c
    return numeric[0] if numeric else None


def segment_insights(name, docs, columns, metric):
    out = []
    categories = [c for c, i in columns.items() if i["role"] == "category" and 2 <= i["distinct"] <= 50]
    for cat in categories[:6]:
        groups = defaultdict(list)
        for d in docs:
            key = d.get(cat)
            if key in (None, ""):
                continue
            groups[str(key)].append(_as_number(d.get(metric)) if metric else 1.0)
        if len(groups) < 2:
            continue
        if metric:
            totals = {k: sum(v for v in vals if v is not None) for k, vals in groups.items()}
        else:
            totals = {k: float(len(vals)) for k, vals in groups.items()}
        grand = sum(totals.values())
        if grand <= 0:
            continue
        ranked = sorted(totals.items(), key=lambda kv: -kv[1])
        top_k, top_v = ranked[0]
        share = top_v / grand
        k = len(ranked)
        top20 = max(1, round(k * 0.2))
        top20_share = sum(v for _, v in ranked[:top20]) / grand
        measure = f"total {_pretty(metric).lower()}" if metric else "records"
        n = sum(len(v) for v in groups.values())
        # A segment's share of the total is only a finding when it is out of
        # proportion to its share of records (otherwise it just restates size),
        # or when a few segments carry most of the total (Pareto).
        record_share = len(groups[top_k]) / n if n else 0
        lift = share / record_share if record_share else 0
        disproportionate = metric and share >= 0.25 and lift >= 1.3
        pareto = k >= 5 and top20_share >= 0.6
        dominant_count = not metric and k >= 3 and share >= max(0.4, 2 / k)
        if disproportionate or pareto or dominant_count:
            confidence, reason = ("high", f"exact totals over {n:,} records") if n >= 30 else ("medium", f"{n} records")
            if disproportionate:
                title = f"{top_k} holds {_pct(share)} of {measure} from {_pct(record_share)} of records"
            elif pareto:
                title = f"The top {top20} of {k} {_pretty(cat).lower()} values hold {_pct(top20_share)} of {measure}"
            else:
                title = f"{top_k} is {_pct(share)} of all records"
            out.append(_insight(
                "top_performer", "top and bottom performers", title,
                f"Of {k} {_pretty(cat).lower()} values, {top_k} holds {_pct(share)} of {measure} "
                f"({_fmt(top_v)} of {_fmt(grand)}) with {_pct(record_share)} of the records; "
                f"the lowest, {ranked[-1][0]}, holds {_pct(ranked[-1][1] / grand)}.",
                [{"label": top_k, "value": _fmt(top_v)}, {"label": "Share", "value": _pct(share)},
                 {"label": "Share of records", "value": _pct(record_share)},
                 {"label": f"Top {top20} of {k} share", "value": _pct(top20_share)}],
                "Heavy concentration is a dependency risk and shows where effort pays off most.",
                {"dataset": name, "columns": [cat] + ([metric] if metric else []), "method": "group totals",
                 "pipeline": [{"$group": {"_id": f"${cat}", "total": {"$sum": f"${metric}" if metric else 1}}},
                              {"$sort": {"total": -1}}]},
                f"Protect the {top_k} segment and test whether the approach that works there transfers to the next segments.",
                confidence, reason, "Totals reflect segment size as well as performance.",
                min(1.0, 0.35 + share * 0.4 + min(lift - 1, 1) * 0.25 if metric else 0.35 + share * 0.4),
                chart={"type": "bars", "rows": [{"label": kk, "value": round(v, 2)} for kk, v in ranked[:12]]},
            ))
        if metric:
            means = {kk: statistics.fmean([x for x in vals if x is not None])
                     for kk, vals in groups.items() if len([x for x in vals if x is not None]) >= MIN_GROUP}
            if len(means) >= 2:
                hi_k = max(means, key=means.get)
                lo_k = min(means, key=means.get)
                hi_vals = [x for x in groups[hi_k] if x is not None]
                lo_vals = [x for x in groups[lo_k] if x is not None]
                pooled = math.sqrt((statistics.pvariance(hi_vals) + statistics.pvariance(lo_vals)) / 2) or 0
                effect = (means[hi_k] - means[lo_k]) / pooled if pooled else 0
                if means[lo_k] > 0 and means[hi_k] / means[lo_k] >= 1.5 and effect >= 0.5:
                    confidence, reason = _confidence(min(len(hi_vals), len(lo_vals)) * 4, min(1.0, effect / 1.5))
                    out.append(_insight(
                        "segment_gap", "segment comparison",
                        f"{hi_k} averages {means[hi_k] / means[lo_k]:.1f}× the {_pretty(metric).lower()} of {lo_k}",
                        f"Average {_pretty(metric).lower()} is {_fmt(means[hi_k])} for {hi_k} ({len(hi_vals)} records) "
                        f"versus {_fmt(means[lo_k])} for {lo_k} ({len(lo_vals)} records); effect size d = {effect:.2f}.",
                        [{"label": hi_k, "value": _fmt(means[hi_k])}, {"label": lo_k, "value": _fmt(means[lo_k])},
                         {"label": "Effect size (Cohen's d)", "value": f"{effect:.2f}"}],
                        "A gap this large between segments is either an opportunity to lift the weak segment or a sign they need different treatment.",
                        {"dataset": name, "columns": [cat, metric], "method": "group averages, Cohen's d",
                         "pipeline": [{"$group": {"_id": f"${cat}", "avg": {"$avg": f"${metric}"}, "n": {"$sum": 1}}},
                                      {"$sort": {"avg": -1}}]},
                        f"Investigate what differs in {hi_k} and whether it can be applied to {lo_k}.",
                        confidence, reason, f"Segments with fewer than {MIN_GROUP} records are excluded; other factors may explain the gap.",
                        min(1.0, 0.35 + min(effect, 2) * 0.25),
                        chart={"type": "bars", "rows": [{"label": kk, "value": round(v, 2)}
                                                        for kk, v in sorted(means.items(), key=lambda kv: -kv[1])[:12]]},
                    ))
    return sorted(out, key=lambda i: -i["priority"])[:4]


def trend_insights(name, docs, columns, metric):
    out = []
    dates = [c for c, i in columns.items() if i["role"] == "date"]
    if not dates:
        return out
    col = dates[0]
    buckets = defaultdict(float)
    for d in docs:
        when = _as_date(d.get(col))
        if not when:
            continue
        value = _as_number(d.get(metric)) if metric else 1.0
        buckets[(when.year, when.month)] += value or 0.0
    if len(buckets) < 4:
        return out
    # Fill missing months with zero so gaps are visible, not skipped.
    first, last = min(buckets), max(buckets)
    periods = []
    y, m = first
    while (y, m) <= last and len(periods) < 240:
        periods.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    series = [buckets.get(p, 0.0) for p in periods]
    labels = [f"{y}-{m:02d}" for y, m in periods]
    # A partial final month would look like a collapse; leave it out of the trend.
    last_date = max(_as_date(d.get(col)) for d in docs if _as_date(d.get(col)))
    partial = last_date.day < 25 and len(series) > 4
    full_series, full_labels = (series[:-1], labels[:-1]) if partial else (series, labels)
    fit = linear_fit(full_series)
    measure = _pretty(metric).lower() if metric else "records"
    n_periods = len(full_series)
    if fit:
        mean = statistics.fmean(full_series) or 1
        monthly = fit["slope"] / mean
        half = n_periods // 2
        first_half, second_half = sum(full_series[:half]), sum(full_series[half:])
        change = (second_half - first_half) / first_half if first_half else None
        if fit["r2"] >= 0.3 and abs(monthly) >= 0.01:
            direction = "growing" if fit["slope"] > 0 else "declining"
            confidence = "high" if fit["r2"] >= 0.7 and n_periods >= 12 else "medium" if fit["r2"] >= 0.5 else "low"
            forecast = None
            if fit["r2"] >= 0.5 and n_periods >= 8:
                forecast = [{"label": f"+{h}", "value": round(fit["intercept"] + fit["slope"] * (n_periods - 1 + h), 2)}
                            for h in (1, 2, 3)]
            numbers = [{"label": "Change per month", "value": f"{fit['slope']:+,.2f}"},
                       {"label": "Trend fit (R²)", "value": f"{fit['r2']:.2f}"},
                       {"label": "Months", "value": str(n_periods)}]
            if change is not None:
                numbers.append({"label": "Second half vs first half", "value": f"{change:+.1%}"})
            out.append(_insight(
                "trend", "trend", f"{_pretty(measure)} is {direction} ({monthly:+.1%} of the average per month)",
                f"Monthly {measure} by {_pretty(col).lower()} shows a {direction} trend over {n_periods} months "
                f"({full_labels[0]} to {full_labels[-1]}); the line explains {fit['r2']:.0%} of the month-to-month variation.",
                numbers,
                "A sustained direction matters more than any single month for planning.",
                {"dataset": name, "columns": [col] + ([metric] if metric else []),
                 "method": "monthly totals, least-squares line" + ("; last partial month excluded" if partial else ""),
                 "pipeline": [{"$group": {"_id": {"y": {"$year": f"${col}"}, "m": {"$month": f"${col}"}},
                                          "total": {"$sum": f"${metric}" if metric else 1}}}, {"$sort": {"_id": 1}}]},
                "Plan capacity for the trend continuing." if fit["slope"] > 0 else "Find which segments drive the decline before it compounds.",
                confidence, f"R² = {fit['r2']:.2f} over {n_periods} months",
                "A straight line ignores seasonality; the forecast is a projection, not a guarantee." if forecast else
                "A straight line ignores seasonality.",
                min(1.0, 0.45 + abs(monthly) * 3 + fit["r2"] * 0.2),
                chart={"type": "trend", "rows": [{"label": lb, "value": round(v, 2)} for lb, v in zip(full_labels, full_series)],
                       "forecast": forecast},
            ))
    # Unexpected changes: month-over-month jumps far outside the usual change.
    diffs = [full_series[i] - full_series[i - 1] for i in range(1, n_periods)]
    if len(diffs) >= 6:
        med = statistics.median(diffs)
        mad = statistics.median([abs(x - med) for x in diffs]) or 0
        if mad > 0:
            scored = [(abs(d - med) / (1.4826 * mad), i + 1, d) for i, d in enumerate(diffs)]
            score, idx, diff = max(scored)
            if score >= 3.5:
                before = full_series[idx - 1]
                out.append(_insight(
                    "unexpected_change", "anomaly",
                    f"Unusual {'jump' if diff > 0 else 'drop'} in {full_labels[idx]}",
                    f"{_pretty(measure)} went from {_fmt(before)} to {_fmt(full_series[idx])} in {full_labels[idx]} "
                    f"({'+' if diff >= 0 else ''}{_fmt(diff)}), {score:.1f}× the typical monthly change.",
                    [{"label": "Previous month", "value": _fmt(before)}, {"label": full_labels[idx], "value": _fmt(full_series[idx])},
                     {"label": "Robust z-score", "value": f"{score:.1f}"}],
                    "Sudden changes usually have a specific cause: a campaign, an outage, a data load problem.",
                    {"dataset": name, "columns": [col] + ([metric] if metric else []),
                     "method": "month-over-month change, median absolute deviation"},
                    f"Look at the records for {full_labels[idx]} to explain the change.",
                    "medium" if n_periods >= 12 else "low", f"{n_periods} months of history",
                    "One month is a small sample; a known event may fully explain it.",
                    min(1.0, 0.5 + min(score, 10) / 20),
                    chart={"type": "trend", "rows": [{"label": lb, "value": round(v, 2)} for lb, v in zip(full_labels, full_series)],
                           "highlight": full_labels[idx]},
                ))
    return out


def tag_insights(insights):
    """Mark findings that are business opportunities or risk indicators (no new numbers)."""

    for ins in insights:
        tags = []
        if ins["kind"] == "segment_gap" and ins["confidence"] != "low":
            tags.append("opportunity")
        if ins["kind"] == "top_performer" and " holds " in ins["title"]:
            share = float(ins["numbers"][1]["value"].rstrip("%")) / 100
            if share >= 0.5:
                tags.append("risk")
                ins["why_it_matters"] = ("More than half the total depends on one segment; "
                                         "a change there moves the whole business.")
                ins["recommendation"] += " Monitor this segment as a KPI."
        if ins["kind"] == "trend" and ins["title"].find("declining") >= 0:
            tags.append("risk")
        if ins["kind"] == "trend" and ins["title"].find("growing") >= 0:
            tags.append("opportunity")
        if ins["category"] == "data quality":
            tags.append("data quality")
        ins["tags"] = tags
    return insights


def one_per_kind(insights):
    """The strongest insight of each kind, so every card on the page is a different type."""

    best = {}
    for ins in sorted(insights, key=lambda i: -i["priority"]):
        best.setdefault(ins["kind"], ins)
    return list(best.values())


def descriptive_insights(name, docs, columns, metric, label, patterns):
    """What the data looks like (backend.data_views), so every dataset gets a full, varied page.

    One card per kind: a view that repeats a pattern already reported (the
    same scatter as a strong correlation) is left out.
    """

    from backend import data_views

    try:
        views = data_views.build(name, docs, columns, metric, label)
    except Exception:  # noqa: BLE001 - the pattern insights are still returned
        from backend.observability import logger
        logger.warning("descriptive insights failed for %s", name, exc_info=True)
        return []
    views.sort(key=lambda v: -v["impact"])
    out = []
    for view in data_views.pick(views, exclude={i["kind"] for i in patterns}):
        ins = _insight(
            view["kind"], view["category"], view["title"], view["finding"], view["numbers"], view["why"],
            {"dataset": name, "columns": view["columns"], "method": view["method"]},
            view["recommendation"], "high", "counted directly on every analysed record",
            view["limitations"], view["impact"] * 0.9, chart=view["chart"],
        )
        ins["tags"] = ["data quality"] if view["category"] == "data quality" else []
        ins["ask"] = view["ask"]
        out.append(ins)
    return out


# ---------------------------------------------------------------- entry point


def load(collection, max_rows=MAX_ROWS):
    coll = read_db[collection]
    total = coll.estimated_document_count()
    if total > max_rows:
        docs = list(coll.aggregate([{"$sample": {"size": max_rows}}, {"$project": {"_id": 0}}], allowDiskUse=False))
        return docs, total, True
    return list(coll.find({}, {"_id": 0}).limit(max_rows)), total, False


def analyze(collection, docs=None, max_rows=MAX_ROWS, descriptive=True):
    """All insights for one dataset, ranked. ``docs`` can be passed for tests.

    ``descriptive`` adds the data_views cards (new chart types). The API only
    sends them to clients that ask (``views=1``), so an older deployed
    frontend, which draws bars, trend and scatter only, keeps working.
    """

    if docs is None:
        docs, total, sampled = load(collection, max_rows)
    else:
        total, sampled = len(docs), False
    if not docs:
        return {"dataset": collection, "rows_analyzed": 0, "total_rows": total, "sampled": False,
                "columns": {}, "insights": [], "note": "The dataset is empty."}
    columns = profile_columns(docs)
    label = _label_column(columns)
    metric = _metric(columns)
    found = []
    for builder in (
        lambda: quality_insights(collection, docs, columns),
        lambda: outlier_insights(collection, docs, columns, label),
        lambda: correlation_insights(collection, docs, columns),
        lambda: segment_insights(collection, docs, columns, metric),
        lambda: trend_insights(collection, docs, columns, metric),
    ):
        try:
            found.extend(builder())
        except Exception:  # noqa: BLE001 - one failing analysis never hides the others
            from backend.observability import logger
            logger.warning("insight builder failed for %s", collection, exc_info=True)
    tag_insights(found)
    found = one_per_kind(found)
    if descriptive:
        found.extend(descriptive_insights(collection, docs, columns, metric, label, found))
    if sampled:
        for ins in found:
            ins["limitations"] += f" Computed on a random sample of {len(docs):,} of {total:,} records."
            if ins["confidence"] == "high":
                ins["confidence"] = "medium"
    found.sort(key=lambda i: -i["priority"])
    for rank, ins in enumerate(found, 1):
        ins["rank"] = rank
        ins["id"] = f"{collection}:{ins['kind']}:{rank}"
    return {
        "dataset": collection,
        "rows_analyzed": len(docs),
        "total_rows": total,
        "sampled": sampled,
        "metric": metric,
        "columns": {c: {"role": i["role"], "missing": i["missing"]} for c, i in columns.items()},
        "insights": found,
        "trust": "verified",
        "note": "Computed directly from the dataset's records; each insight lists its columns and method.",
    }
