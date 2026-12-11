"""Empty the application data of ONE database, keeping every account.

Removes: conversations, artifacts, ratings, saved questions, KPI monitors,
usage counters, agent query log, query events, import jobs, stored original
files, projects, catalog metadata, dataset edits and versions, and every
dataset that was uploaded through the app.
Keeps:   users, API keys, audit log, and any collection
that was not uploaded through the app (it is listed, not touched).

Dry run by default. To actually delete, name the database twice:

    MONGODB_DB=intentbot_prod_app python -m scripts.reset_app_data
    MONGODB_DB=intentbot_prod_app python -m scripts.reset_app_data --execute --confirm intentbot_prod_app

The development database (queryable_chatbot) is refused outright.
"""

import argparse
import os
import sys

APP_DATA = (
    "chat_threads", "app_artifacts", "app_feedback", "app_saved_questions", "app_monitors", "app_usage",
    "agent_query_log", "app_projects", "app_catalog_meta", "app_dataset_edits", "app_dataset_versions",
    "app_query_events", "app_import_jobs", "app_dataset_files.files", "app_dataset_files.chunks",
)
KEEP = ("app_users", "app_api_keys", "audit_log")
REFUSED = {"queryable_chatbot", "admin", "local", "config"}


def plan(db):
    uploaded = sorted(set(db["app_datasets"].distinct("name")) & set(db.list_collection_names()))
    counts = {name: db[name].estimated_document_count() for name in APP_DATA}
    return uploaded, counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--execute", action="store_true", help="really delete (default: dry run)")
    parser.add_argument("--confirm", default="", help="the database name again, required with --execute")
    args = parser.parse_args(argv)

    name = os.getenv("MONGODB_DB", "").strip()
    if not name:
        print("Set MONGODB_DB to the database to reset.", file=sys.stderr)
        return 2
    if name in REFUSED:
        print(f"Refusing to reset '{name}' (development or system database).", file=sys.stderr)
        return 2
    if args.execute and args.confirm != name:
        print(f"Refusing: pass --confirm {name} to confirm the database name.", file=sys.stderr)
        return 2

    from backend.db import db, invalidate_project_cache
    from backend.schema_discovery import clear_schema_cache

    uploaded, counts = plan(db)
    others = sorted(n for n in db.list_collection_names()
                    if n not in uploaded and n not in APP_DATA and n not in KEEP
                    and not n.startswith(("app_", "system.")) and n != "app_datasets")
    print(f"Database: {name}  ({'EXECUTE' if args.execute else 'dry run'})")
    for collection, count in counts.items():
        print(f"  empty {collection:<22} {count} document(s)")
    print(f"  drop uploaded datasets: {', '.join(uploaded) or 'none'}")
    print(f"  keep accounts: {', '.join(KEEP)}")
    if others:
        print(f"  not touched (not uploaded through the app): {', '.join(others)}")
    if not args.execute:
        print("Dry run: nothing was changed.")
        return 0

    for collection in uploaded:
        db.drop_collection(collection)
        db.drop_collection(f"{collection}__staging")
    db["app_datasets"].delete_many({})
    for collection in APP_DATA:
        db[collection].delete_many({})
    clear_schema_cache()
    invalidate_project_cache()
    print("Application data removed. Accounts were kept.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
