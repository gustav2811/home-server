#!/usr/bin/env python3
"""Fail when Beszel has stopped writing its one-minute metric records."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sqlite3
import sys


def newest(connection: sqlite3.Connection, table: str, system: str) -> datetime:
    value = connection.execute(
        f"SELECT created FROM {table} WHERE type = '1m' "
        "AND system = (SELECT id FROM systems WHERE name = ?) "
        "ORDER BY created DESC LIMIT 1",
        (system,),
    ).fetchone()
    if value is None:
        raise RuntimeError(f"{table}_samples_missing")
    return datetime.fromisoformat(value[0].replace("Z", "+00:00"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="/var/lib/home-server-monitoring/beszel/hub/data.db")
    parser.add_argument("--system", default="home-server")
    parser.add_argument("--max-age-seconds", type=int, default=300)
    args = parser.parse_args()
    if args.max_age_seconds < 60:
        print("max_age_too_short", file=sys.stderr)
        return 2
    try:
        with sqlite3.connect(f"file:{args.database}?mode=ro", uri=True) as connection:
            connection.execute("PRAGMA query_only=ON")
            observed = [newest(connection, table, args.system) for table in ("system_stats", "container_stats")]
        now = datetime.now(timezone.utc)
        ages = [(now - timestamp).total_seconds() for timestamp in observed]
        if any(age < 0 or age > args.max_age_seconds for age in ages):
            print("beszel_samples_stale", file=sys.stderr)
            return 1
    except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError):
        print("beszel_samples_unavailable", file=sys.stderr)
        return 1
    print("beszel_samples_fresh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
