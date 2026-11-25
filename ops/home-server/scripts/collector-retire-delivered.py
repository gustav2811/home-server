#!/usr/bin/env python3
"""Retire expired delivered batches after a verified off-device SQLite backup."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3


def retire(source: Path, verified_snapshot: Path, cutoff: str) -> dict[str, int]:
    if not source.is_file() or not verified_snapshot.is_file() or source.samefile(verified_snapshot):
        raise ValueError("A distinct existing collector database and verified snapshot are required")

    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS snapshot", (verified_snapshot.resolve().as_uri() + "?mode=ro",))
        with db:
            db.execute("BEGIN IMMEDIATE")
            live = db.execute("SELECT value FROM main.collector_state WHERE key='collector_id'").fetchone()
            saved = db.execute("SELECT value FROM snapshot.collector_state WHERE key='collector_id'").fetchone()
            if not live or live != saved:
                raise ValueError("Snapshot collector identity does not match")

            # The existing foreign key has no child index on old spools.
            # SQLite otherwise scans every observation for every batch delete.
            db.execute(
                "CREATE INDEX IF NOT EXISTS collector_observations_batch_id_idx "
                "ON observations(batch_id)"
            )
            db.execute(
                """
                CREATE TEMP TABLE expired_batches AS
                SELECT b.batch_id
                FROM main.batches b
                JOIN snapshot.batches s ON s.batch_id=b.batch_id AND s.body_sha256=b.body_sha256
                  AND s.status='delivered' AND s.body=b.body AND s.delivered_at=b.delivered_at
                WHERE b.status='delivered' AND b.delivered_at < ?
                  AND b.batch_id NOT IN (
                    SELECT o.batch_id FROM main.observations o
                    LEFT JOIN snapshot.observations saved_observation
                      ON saved_observation.observation_id=o.observation_id
                      AND saved_observation.batch_id=o.batch_id AND saved_observation.payload=o.payload
                    LEFT JOIN main.observation_quarantine q ON q.observation_id=o.observation_id
                    WHERE o.batch_id IS NOT NULL
                      AND (saved_observation.observation_id IS NULL OR q.observation_id IS NOT NULL)
                  )
                """,
                (cutoff,),
            )
            observations = db.execute(
                "DELETE FROM main.observations WHERE batch_id IN (SELECT batch_id FROM expired_batches)"
            ).rowcount
            batches = db.execute(
                "DELETE FROM main.batches WHERE batch_id IN (SELECT batch_id FROM expired_batches)"
            ).rowcount
            return {"deleted_batches": batches, "deleted_observations": observations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("verified_snapshot", type=Path)
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    if args.days < 7:
        parser.error("--days must be at least 7")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(json.dumps(retire(args.source, args.verified_snapshot, cutoff), sort_keys=True))


if __name__ == "__main__":
    main()
