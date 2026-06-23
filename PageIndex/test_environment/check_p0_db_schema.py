"""Inspect P0 SQLite tables.

Usage:
    python test_environment/check_p0_db_schema.py
"""
from __future__ import annotations

import sqlite3
from pathlib import Path


DB_PATH = Path("data/db/pageindex_local.sqlite3")
REQUIRED_TABLES = {"documents", "ingest_jobs", "search_cache"}


def main() -> int:
    if not DB_PATH.exists():
        print(f"ERROR: database not found: {DB_PATH}")
        return 1

    conn = sqlite3.connect(DB_PATH)
    tables = {
        row[0]
        for row in conn.execute("select name from sqlite_master where type='table'")
    }
    print("tables:", sorted(tables))

    missing = REQUIRED_TABLES - tables
    if missing:
        print("ERROR: missing tables:", sorted(missing))
        return 1

    for table in ("ingest_jobs", "search_cache"):
        columns = [row[1] for row in conn.execute(f"pragma table_info({table})")]
        print(f"{table} columns:", columns)

    print("P0 db schema ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
