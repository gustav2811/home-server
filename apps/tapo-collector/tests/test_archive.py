import base64
import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from tapo_collector.archive import ArchiveError, extract_archive, export_delivered_batches, verify_archive
from tapo_collector.model import Observation
from tapo_collector.store import Outbox
from tapo_collector.wire import body_sha256, canonical_json


class ArchiveTest(unittest.TestCase):
    def test_exports_delivered_batches_with_exact_body_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = Outbox(root / "collector.sqlite3", "collector-1", "test")
            outbox.record(self._observation("one"))
            [delivered_id] = outbox.create_pending_batches()
            delivered_body = bytes(outbox.pending()[0]["body"])
            outbox.mark_delivered(delivered_id, body_sha256(delivered_body))
            outbox.record(self._observation("two"))
            outbox.create_pending_batches()

            result = export_delivered_batches(
                root / "collector.sqlite3",
                "collector-1",
                root / "archive",
                datetime.now(timezone.utc) + timedelta(days=1),
            )

            self.assertEqual(result.manifest.batch_count, 1)
            self.assertEqual(result.manifest.observation_count, 1)
            restored = extract_archive(
                result.archive_path,
                result.manifest_path,
                root / "restore",
            )
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0].read_bytes(), delivered_body)
            outbox.register_archive(result.manifest, result.archive_path)
            pruned = outbox.prune_archived_delivered(
                result.manifest.cutoff,
                result.manifest.archive_sha256,
            )
            self.assertEqual(pruned, {"deleted_batches": 1, "deleted_observations": 1})
            self.assertEqual(len(outbox.pending()), 1)

    def test_pending_and_quarantined_batches_are_not_exported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = Outbox(root / "collector.sqlite3", "collector-1", "test")
            outbox.record(self._observation("pending"))
            [pending_id] = outbox.create_pending_batches()
            outbox.quarantine(pending_id, "test quarantine")

            result = export_delivered_batches(
                root / "collector.sqlite3",
                "collector-1",
                root / "archive",
                datetime.now(timezone.utc) + timedelta(days=1),
            )

            self.assertEqual(result.manifest.batch_count, 0)
            self.assertEqual(result.manifest.observation_count, 0)
            self.assertEqual(verify_archive(result.archive_path, result.manifest_path), result.manifest)

    def test_export_is_idempotent_and_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = Outbox(root / "collector.sqlite3", "collector-1", "test")
            outbox.record(self._observation("one"))
            [batch_id] = outbox.create_pending_batches()
            body = bytes(outbox.pending()[0]["body"])
            outbox.mark_delivered(batch_id, body_sha256(body))
            cutoff = datetime.now(timezone.utc) + timedelta(days=1)

            first = export_delivered_batches(root / "collector.sqlite3", "collector-1", root / "archive", cutoff)
            second = export_delivered_batches(root / "collector.sqlite3", "collector-1", root / "archive", cutoff)
            self.assertEqual(first.manifest, second.manifest)

            first.archive_path.write_bytes(first.archive_path.read_bytes() + b"tampered")
            with self.assertRaises(ArchiveError):
                verify_archive(first.archive_path, first.manifest_path)

    def test_extract_rejects_path_traversal_batch_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive_path = root / "malicious.jsonl.gz"
            manifest_path = root / "malicious.manifest.json"
            body = canonical_json(
                {
                    "v": 1,
                    "collector_id": "collector-1",
                    "collector_generation": 1,
                    "batch_id": "../escape",
                    "created_at": "2026-10-18T00:00:00Z",
                    "collector_version": "test",
                    "observations": [],
                }
            )
            record = {
                "batch_id": "../escape",
                "body_sha256": body_sha256(body),
                "created_at": "2026-10-18T00:00:00Z",
                "delivered_at": "2026-10-18T00:00:01Z",
                "body_base64": base64.b64encode(body).decode("ascii"),
            }
            with archive_path.open("wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
                    compressed.write(canonical_json(record) + b"\n")
            archive_bytes = archive_path.read_bytes()
            manifest_path.write_text(
                json.dumps(
                    {
                        "format_version": 1,
                        "collector_id": "collector-1",
                        "collector_generation": 1,
                        "cutoff": "2026-10-19T00:00:00Z",
                        "archive_sha256": hashlib.sha256(archive_bytes).hexdigest(),
                        "archive_bytes": len(archive_bytes),
                        "batch_count": 1,
                        "observation_count": 0,
                        "min_created_at": "2026-10-18T00:00:00Z",
                        "max_created_at": "2026-10-18T00:00:00Z",
                        "batches": [
                            {
                                "batch_id": "../escape",
                                "body_sha256": body_sha256(body),
                                "created_at": "2026-10-18T00:00:00Z",
                                "delivered_at": "2026-10-18T00:00:01Z",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaises(ArchiveError):
                extract_archive(archive_path, manifest_path, root / "restore")

    @staticmethod
    def _observation(identifier: str) -> Observation:
        return Observation(
            f"tapo:energy_daily:device:{identifier}",
            "device",
            1,
            "energy_daily",
            "2026-10-17T00:11:00Z",
            {"start": "2026-10-16T22:00:00Z", "end": "2026-10-17T22:00:00Z"},
            {"energy_wh": 9},
        )


if __name__ == "__main__":
    unittest.main()
