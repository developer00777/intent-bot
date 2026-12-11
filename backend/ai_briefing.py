"""AI briefing for the Insights and Analytics lab pages.

The model never sees a record. It receives only the findings already
computed from the data (title, finding and supporting numbers of each card)
and writes a short executive summary, three takeaways and follow-up
questions. Every number it may use is in that input; when no model is
configured, or the call fails, a plain summary is built from the same
findings, so the page always gets a briefing.
"""

import json

from backend.config import settings
from backend.observability import logger

MAX_FINDINGS = 16

SYSTEM = (
    "You are a data analyst writing for a busy manager. You get findings that were computed from a dataset. "
    "Use only the numbers that appear in the findings; never invent, round differently or estimate any figure. "
    "Reply with JSON only: {\"summary\": \"2-3 plain sentences\", \"takeaways\": [\"...\", \"...\", \"...\"], "
    "\"questions\": [\"...\", \"...\", \"...\"]}. Takeaways are actions or things to watch, each under 25 words. "
    "Questions are follow-ups a person could ask a chatbot about this dataset."
)


def _digest(findings):
    out = []
    for item in findings[:MAX_FINDINGS]:
        numbers = "; ".join(f"{n.get('label')}: {n.get('value')}" for n in (item.get("numbers") or [])[:4])
        out.append({"title": item.get("title", ""), "finding": item.get("finding", ""), "numbers": numbers})
    return out


def fallback(label, findings, rows=None):
    """A summary built from the findings alone (no model)."""

    if not findings:
        return {"summary": f"{label} has no findings to summarise yet.", "takeaways": [], "questions": [],
                "source": "computed"}
    lead = findings[0]
    size = f"{rows:,} records" if rows else "the records"
    summary = f"Across {size} in {label}, the strongest finding is: {lead['title']}."
    if len(findings) > 1:
        summary += f" Next: {findings[1]['title'][:1].lower() + findings[1]['title'][1:]}."
    takeaways = [f.get("recommendation") or f["title"] for f in findings[:3] if f.get("recommendation") or f.get("title")]
    questions = [f["ask"] for f in findings if f.get("ask")][:3]
    return {"summary": summary, "takeaways": takeaways, "questions": questions, "source": "computed"}


def briefing(label, findings, rows=None):
    """{summary, takeaways, questions, source} for a list of computed findings."""

    if not findings or not settings.openrouter_api_key:
        return fallback(label, findings, rows)
    from backend.personal_agent import AgentError, llm, parse_json

    prompt = json.dumps({"dataset": label, "records": rows, "findings": _digest(findings)}, default=str)
    try:
        message = llm([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], max_tokens=700)
        parsed = parse_json(message.get("content") or "")
    except AgentError:
        logger.warning("AI briefing failed for %s; using the computed summary", label)
        return fallback(label, findings, rows)
    summary = parsed.get("summary") if isinstance(parsed, dict) else None
    if not isinstance(summary, str) or not summary.strip():
        return fallback(label, findings, rows)

    def strings(key):
        values = parsed.get(key) if isinstance(parsed.get(key), list) else []
        return [str(v).strip()[:300] for v in values if str(v).strip()][:3]

    return {"summary": summary.strip()[:900], "takeaways": strings("takeaways"), "questions": strings("questions"),
            "source": "ai", "model": settings.agent_model}
