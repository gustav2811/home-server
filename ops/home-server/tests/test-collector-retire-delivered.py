from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest

script = Path(__file__).resolve().parents[1] / "scripts" / "collector-retire-delivered.py"
spec = importlib.util.spec_from_file_location("collector_retire_delivered", script)
maintenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maintenance)


class RetentionTest(unittest.TestCase):
    def test_preserves_unacknowledged_quarantined_recent_and_unverified_data(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.sqlite"
            snapshot = Path(directory) / "snapshot.sqlite"
            with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(snapshot)) as saved:
                live.executescript("""
                    CREATE TABLE collector_state (key TEXT PRIMARY KEY, value TEXT);
                    INSERT INTO collector_state VALUES ('collector_id', 'fixture');
                    CREATE TABLE batches (batch_id TEXT PRIMARY KEY, body BLOB, body_sha256 TEXT,
                      status TEXT, delivered_at TEXT);
                    CREATE TABLE observations (observation_id TEXT PRIMARY KEY,
                      batch_id TEXT REFERENCES batches(batch_id), payload BLOB);
                    CREATE TABLE observation_quarantine (observation_id TEXT PRIMARY KEY
                      REFERENCES observations(observation_id));
                """)
                old = "2026-11-01T00:00:00Z"
                boundary = "2026-11-11T00:00:00Z"
                batches = [
                    ("expired", "delivered", old), ("pending", "pending", None),
                    ("quarantined", "quarantined", None), ("boundary", "delivered", boundary),
                    ("unverified", "delivered", old), ("protected", "delivered", old),
                ]
                with live:
                    live.executemany("INSERT INTO batches VALUES (?, x'AB', 'digest', ?, ?)", batches)
                    live.executemany("INSERT INTO observations VALUES (?, ?, x'CD')",
                                     [(batch, batch) for batch, _, _ in batches] + [("unbatched", None)])
                    live.execute("INSERT INTO observation_quarantine VALUES ('protected')")
                live.backup(saved)
                with saved:
                    saved.execute("UPDATE observations SET payload=x'AA' WHERE observation_id='unverified'")
                result = maintenance.retire(source, snapshot, boundary)
                self.assertEqual(result, {"deleted_batches": 1, "deleted_observations": 1})
                self.assertEqual(
                    {row[0] for row in live.execute("SELECT batch_id FROM batches")},
                    {"pending", "quarantined", "boundary", "unverified", "protected"},
                )
                self.assertEqual(live.execute("SELECT count(*) FROM observations WHERE batch_id IS NULL").fetchone()[0], 1)
                self.assertEqual(maintenance.retire(source, snapshot, boundary)["deleted_batches"], 0)


if __name__ == "__main__":
    unittest.main()
