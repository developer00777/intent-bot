"""Starter questions for the chat welcome screen, built from each dataset's real columns.

Only question text is produced here; asking one goes through the normal chat
pipeline, so it always uses the current data and the user's own permissions.
(The earlier prompt library, which stored people's own questions, was removed;
its old records in ``app_saved_questions`` stay hidden from chat.)
"""

from fastapi import APIRouter, Depends

from backend import projects
from backend.auth import require_user
from backend.config import settings
from backend.db import db, read_db

router = APIRouter(prefix="/api/suggestions", tags=["suggestions"])


def _words(name):
    from backend.auto_insights import _pretty

    return _pretty(name).lower()


def dataset_questions(collection, label, docs):
    """Questions this dataset can answer, built from its real columns (any dataset)."""

    from backend.auto_insights import _metric, profile_columns

    columns = profile_columns(docs)
    cats = [c for c, i in columns.items() if i["role"] == "category"]
    nums = [c for c, i in columns.items() if i["role"] == "numeric"]
    dates = [c for c, i in columns.items() if i["role"] == "date"]
    metric = _metric(columns)
    out = [f"How many records are in {label}?"]
    if cats and metric:
        out.append(f"What is the total {_words(metric)} by {_words(cats[0])} in {label}?")
        out.append(f"Which {_words(cats[0])} has the highest average {_words(metric)} in {label}?")
    elif cats:
        out.append(f"How many {label} records are there per {_words(cats[0])}?")
    if dates:
        out.append(f"Show {('total ' + _words(metric)) if metric else 'the number of records'} per month in {label}")
    if len(nums) >= 2:
        other = next((n for n in nums if n != metric), nums[1])
        out.append(f"Is there a relationship between {_words(other)} and {_words(metric or nums[0])} in {label}?")
    if len(cats) >= 2:
        out.append(f"Compare {_words(cats[1])} across {_words(cats[0])} in {label}")
    return out[:5]


@router.get("")
def suggestions(user=Depends(require_user)):
    """Starter questions for every dataset this user may read, from the actual columns."""

    allowed = sorted(projects.allowed_collections(user, None))
    labels = {d["name"]: d.get("label") for d in db["app_datasets"].find({"name": {"$in": allowed}}, {"name": 1, "label": 1})}
    groups = []
    for name in allowed[:15]:
        try:
            docs = list(read_db[name].find({}, {"_id": 0}, max_time_ms=settings.mongo_max_time_ms).limit(300))
        except Exception:  # noqa: BLE001 - a slow dataset only loses its suggestions
            continue
        if not docs:
            continue
        label = labels.get(name) or name.replace("_", " ").title()
        groups.append({"dataset": name, "label": label, "questions": dataset_questions(name, label, docs)})
    return {"groups": groups}
