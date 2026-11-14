from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import duckdb

from build_parquet import build_parquet
from archive_parquet_retention import expired
from tapo_collector.archive import export_delivered_batches
from tapo_collector.model import Observation
from tapo_collector.store import Outbox
from tapo_collector.wire import body_sha256


class BuildParquetTest(unittest.TestCase):
    def test_builds_compressed_queryable_projection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = Outbox(root / "collector.sqlite3", "collector-1", "test")
            outbox.record(
                Observation(
                    "observation-1",
                    "device-1",
                    1,
                    "current_power",
                    "2026-10-17T00:11:00Z",
                    None,
                    {"watts": 42},
                )
            )
            [batch_id] = outbox.create_pending_batches()
            body = bytes(outbox.pending()[0]["body"])
            outbox.mark_delivered(batch_id, body_sha256(body))
            archive = export_delivered_batches(
                root / "collector.sqlite3",
                "collector-1",
                root / "archive",
                datetime.now(timezone.utc) + timedelta(days=1),
            )

            output = root / "observations.parquet"
            result = build_parquet(archive.archive_path, archive.manifest_path, output)

            self.assertEqual(result["observation_count"], 1)
            with duckdb.connect(":memory:") as connection:
                self.assertEqual(
                    connection.execute(
                        "select method, result_json from read_parquet(?)",
                        [str(output)],
                    ).fetchone(),
                    ("current_power", '{"watts":42}'),
                )

    def test_parquet_retention_only_selects_verified_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parquet = root / "observations.parquet"
            sidecar = root / "observations.parquet.manifest.json"
            parquet.write_bytes(b"parquet")
            sidecar.write_text(
                '{"archive_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
                '"generated_at":"2026-10-01T00:00:00Z"}',
                encoding="utf-8",
            )
            (root / "untracked.parquet").write_bytes(b"keep")

            self.assertEqual(
                expired(root, datetime(2026, 10, 2, tzinfo=timezone.utc)),
                [(parquet, sidecar)],
            )


if __name__ == "__main__":
    unittest.main()
