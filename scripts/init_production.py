"""Prepare a fresh, empty production database. Safe to run again at any time.

    MONGODB_URI=... MONGODB_DB=intentbot_prod_app python -m scripts.init_production

What it does:
  * refuses to run against a development or test database name;
  * creates the indexes every module needs (the same set the API creates at
    startup) and nothing else: no users, no datasets, no sample projects;
  * never deletes or changes a document, so re-running it on a live database
    is harmless;
  * prints what the database holds, so you can confirm it is fresh.

Accounts are created afterwards with the auth service:
    cd auth-service && node scripts/invite-admin.js --name "Full Name"
(the first invite is for the Super Admin; see also scripts/bootstrap-super-admin.js there)
"""

import argparse
import os
import sys

# Development and test database names that must never be initialised as production.
from backend.config import NON_PRODUCTION_DATABASES as PROTECTED  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only report, create nothing")
    args = parser.parse_args(argv)

    name = os.getenv("MONGODB_DB", "").strip()
    if not name:
        print("Set MONGODB_DB to the production database name (for example intentbot_prod_app).", file=sys.stderr)
        return 2
    if name in PROTECTED:
        print(f"Refusing: '{name}' is a development/test or system database name.", file=sys.stderr)
        return 2

    # Imported after the checks: backend modules connect on import.
    from backend import (account, admin_analytics, agent_api, artifacts, audit, auth, data_catalog, explorer,
                         feedback, monitors, projects, threads)
    from backend.config import INTERNAL_COLLECTIONS
    from backend.db import db, ping

    ping()
    if not args.check:
        for module in (auth, audit, admin_analytics, threads, account, feedback, artifacts, data_catalog,
                       explorer, projects, agent_api, monitors):
            module.ensure_indexes()

    names = sorted(db.list_collection_names())
    internal = [n for n in names if n in INTERNAL_COLLECTIONS or n.startswith(("app_", "system."))]
    business = [n for n in names if n not in internal and not n.endswith("__staging")]
    print(f"Database: {name}")
    print(f"  users (backend mirror): {db['app_users'].estimated_document_count()}")
    print(f"  conversations:          {db['chat_threads'].estimated_document_count()}")
    print(f"  registered datasets:    {db['app_datasets'].estimated_document_count()}")
    print(f"  projects:               {db['app_projects'].estimated_document_count()}")
    print(f"  dataset collections:    {', '.join(business) if business else 'none (fresh)'}")
    print("Indexes checked." if args.check else "Indexes created. No data was added or removed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
