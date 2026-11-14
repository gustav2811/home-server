from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
import fcntl
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .archive import ArchiveManifest
from .model import Observation, utc_now
from .wire import body_sha256, canonical_json

MAX_OBSERVATIONS = 200
MAX_BODY_BYTES = 128 * 1024


class Outbox:
    """SQLite is the source of delivery truth; batches are immutable once created."""

    def __init__(self, path: str | Path, collector_id: str, collector_version: str) -> None:
        self.path = Path(path)
        self.collector_id = collector_id
        self.collector_version = collector_version
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_handle = None
        self._init()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=5000")
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def _init(self) -> None:
        with self._connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS collector_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS query_revisions (
                  device_id TEXT NOT NULL, revision_key TEXT NOT NULL, revision INTEGER NOT NULL,
                  PRIMARY KEY (device_id, revision_key)
                );
                CREATE TABLE IF NOT EXISTS observations (
                  observation_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, method TEXT NOT NULL,
                  query_revision INTEGER NOT NULL CHECK(query_revision > 0), observed_at TEXT NOT NULL,
                  payload BLOB NOT NULL, batch_id TEXT REFERENCES batches(batch_id), created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS batches (
                  batch_id TEXT PRIMARY KEY, body BLOB NOT NULL, body_sha256 TEXT NOT NULL,
                  status TEXT NOT NULL CHECK(status IN ('pending','delivered','quarantined')),
                  created_at TEXT NOT NULL, delivered_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                  next_attempt_at TEXT, quarantine_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS diagnostics (
                  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observation_quarantine (
                  observation_id TEXT PRIMARY KEY REFERENCES observations(observation_id), reason TEXT NOT NULL, quarantined_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS archive_exports (
                  archive_sha256 TEXT PRIMARY KEY CHECK(length(archive_sha256) = 64),
                  cutoff TEXT NOT NULL,
                  archive_path TEXT NOT NULL,
                  archive_bytes INTEGER NOT NULL CHECK(archive_bytes >= 0),
                  batch_count INTEGER NOT NULL CHECK(batch_count >= 0),
                  observation_count INTEGER NOT NULL CHECK(observation_count >= 0),
                  verified_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS archive_export_batches (
                  archive_sha256 TEXT NOT NULL REFERENCES archive_exports(archive_sha256) ON DELETE CASCADE,
                  batch_id TEXT NOT NULL,
                  body_sha256 TEXT NOT NULL CHECK(length(body_sha256) = 64),
                  PRIMARY KEY (archive_sha256, batch_id)
                );
                """
            )
            existing = con.execute("SELECT value FROM collector_state WHERE key='collector_id'").fetchone()
            if existing and existing[0] != self.collector_id:
                raise ValueError("collector_id differs from the persistent spool identity")
            con.execute("INSERT OR IGNORE INTO collector_state(key,value) VALUES('collector_id',?)", (self.collector_id,))
            con.execute("INSERT OR IGNORE INTO collector_state(key,value) VALUES('collector_generation','1')")

    def acquire_singleton(self) -> None:
        """Only one scheduler may mutate a spool; lock survives process lifetime."""
        if self._lock_handle is not None:
            return
        handle = open(str(self.path) + ".lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise RuntimeError("another collector owns this SQLite spool")
        self._lock_handle = handle

    def collector_generation(self) -> int:
        with self._connection() as con:
            return int(con.execute("SELECT value FROM collector_state WHERE key='collector_generation'").fetchone()[0])

    def set_diagnostic(self, key: str, value: str) -> None:
        with self._connection() as con:
            con.execute("INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (key, value, utc_now()))

    def diagnostic(self, key: str) -> tuple[str, str] | None:
        with self._connection() as con:
            row = con.execute("SELECT value,updated_at FROM diagnostics WHERE key=?", (key,)).fetchone()
            return (row[0], row[1]) if row else None

    def next_revision(self, device_id: str, revision_key: str) -> int:
        with self._connection() as con:
            row = con.execute("SELECT revision FROM query_revisions WHERE device_id=? AND revision_key=?", (device_id, revision_key)).fetchone()
            revision = (int(row[0]) if row else 0) + 1
            con.execute("INSERT INTO query_revisions(device_id,revision_key,revision) VALUES(?,?,?) ON CONFLICT(device_id,revision_key) DO UPDATE SET revision=excluded.revision", (device_id, revision_key, revision))
            return revision

    def record(self, observation: Observation) -> bool:
        payload = canonical_json(observation.payload())
        with self._connection() as con:
            cursor = con.execute(
                "INSERT OR IGNORE INTO observations(observation_id,device_id,method,query_revision,observed_at,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                (observation.observation_id, observation.device_id, observation.method, observation.query_revision, observation.observed_at, payload, utc_now()),
            )
            return cursor.rowcount == 1

    def create_pending_batches(self, limit: int = MAX_OBSERVATIONS, byte_limit: int = MAX_BODY_BYTES, health: dict[str, object] | None = None) -> list[str]:
        """Atomically assign unbatched observations to one or more immutable bodies."""
        made: list[str] = []
        with self._connection() as con:
            rows = con.execute("SELECT o.observation_id,o.payload FROM observations o LEFT JOIN observation_quarantine q ON q.observation_id=o.observation_id WHERE o.batch_id IS NULL AND q.observation_id IS NULL ORDER BY o.created_at,o.observation_id").fetchall()
            current: list[sqlite3.Row] = []
            for row in rows:
                candidate = current + [row]
                body = self._body_for(candidate, health)
                if len(body) > byte_limit and current:
                    made.append(self._save_batch(con, current, health))
                    current = [row]
                elif len(body) > byte_limit:
                    raise ValueError(f"observation {row['observation_id']} exceeds batch byte limit")
                else:
                    current = candidate
                if len(current) == limit:
                    made.append(self._save_batch(con, current, health))
                    current = []
            if current:
                made.append(self._save_batch(con, current, health))
        return made

    def create_health_batch(self, health: dict[str, object]) -> str:
        with self._connection() as con:
            return self._save_batch(con, [], health)

    def _body_for(self, rows: list[sqlite3.Row], health: dict[str, object] | None = None) -> bytes:
        observations = [json.loads(bytes(row["payload"])) for row in rows]
        # A provisional ID is only used for sizing; actual body is built with the final ID below.
        envelope = {"v": 1, "collector_id": self.collector_id, "collector_generation": self.collector_generation(), "batch_id": "0" * 36, "created_at": "2000-01-01T00:00:00Z", "collector_version": self.collector_version, "observations": observations}
        if health is not None: envelope["health"] = health
        return canonical_json(envelope)

    def _save_batch(self, con: sqlite3.Connection, rows: list[sqlite3.Row], health: dict[str, object] | None = None) -> str:
        batch_id = str(uuid.uuid4())
        envelope = {
            "v": 1, "collector_id": self.collector_id, "collector_generation": self.collector_generation(), "batch_id": batch_id,
            "created_at": utc_now(), "collector_version": self.collector_version,
            "observations": [json.loads(bytes(row["payload"])) for row in rows],
        }
        if health is not None: envelope["health"] = health
        body = canonical_json(envelope)
        if len(body) > MAX_BODY_BYTES:
            raise AssertionError("sizing must include the final envelope")
        con.execute("INSERT INTO batches(batch_id,body,body_sha256,status,created_at,next_attempt_at) VALUES(?,?,?,'pending',?,?)", (batch_id, body, body_sha256(body), utc_now(), utc_now()))
        con.executemany("UPDATE observations SET batch_id=? WHERE observation_id=?", [(batch_id, row["observation_id"]) for row in rows])
        return batch_id

    def pending(self, now: str | None = None) -> list[sqlite3.Row]:
        with self._connection() as con:
            return con.execute("SELECT * FROM batches WHERE status='pending' AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY created_at", (now or utc_now(),)).fetchall()

    def mark_delivered(self, batch_id: str, response_hash: str) -> None:
        with self._connection() as con:
            row = con.execute("SELECT body_sha256 FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
            if not row or row[0] != response_hash:
                raise ValueError("acknowledgement does not match persisted batch")
            con.execute("UPDATE batches SET status='delivered', delivered_at=?, attempts=attempts+1 WHERE batch_id=? AND status='pending'", (utc_now(), batch_id))

    def retry_later(self, batch_id: str, seconds: int) -> None:
        from datetime import timedelta
        when = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._connection() as con:
            con.execute("UPDATE batches SET attempts=attempts+1,next_attempt_at=? WHERE batch_id=? AND status='pending'", (when, batch_id))

    def quarantine(self, batch_id: str, reason: str) -> None:
        with self._connection() as con:
            con.execute("UPDATE batches SET status='quarantined',quarantine_reason=?,attempts=attempts+1 WHERE batch_id=? AND status='pending'", (reason[:500], batch_id))

    def register_archive(self, manifest: ArchiveManifest, archive_path: str | Path) -> None:
        """Persist proof that exact delivered batch bodies were verified off-box."""
        if manifest.archive_sha256 != manifest.archive_sha256.lower():
            raise ValueError("archive hash must be lowercase")
        with self._connection() as con:
            existing = con.execute(
                """
                SELECT cutoff, archive_path, archive_bytes, batch_count, observation_count
                FROM archive_exports
                WHERE archive_sha256=?
                """,
                (manifest.archive_sha256,),
            ).fetchone()
            values = (
                manifest.cutoff,
                str(archive_path),
                manifest.archive_bytes,
                manifest.batch_count,
                manifest.observation_count,
            )
            if existing and tuple(existing) != values:
                raise ValueError("archive hash is already registered with different metadata")
            for batch in manifest.batches:
                stored = con.execute(
                    "SELECT status, body_sha256 FROM batches WHERE batch_id=?",
                    (batch.batch_id,),
                ).fetchone()
                if not stored or stored["status"] != "delivered":
                    raise ValueError(f"archive batch is not delivered: {batch.batch_id}")
                if stored["body_sha256"] != batch.body_sha256:
                    raise ValueError(f"archive batch hash mismatch: {batch.batch_id}")
            con.execute(
                """
                INSERT INTO archive_exports(
                  archive_sha256, cutoff, archive_path, archive_bytes,
                  batch_count, observation_count, verified_at
                ) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(archive_sha256) DO UPDATE SET
                  verified_at=excluded.verified_at
                """,
                (manifest.archive_sha256, *values, utc_now()),
            )
            con.executemany(
                """
                INSERT INTO archive_export_batches(archive_sha256, batch_id, body_sha256)
                VALUES(?,?,?)
                ON CONFLICT(archive_sha256, batch_id) DO UPDATE SET
                  body_sha256=excluded.body_sha256
                """,
                [
                    (manifest.archive_sha256, batch.batch_id, batch.body_sha256)
                    for batch in manifest.batches
                ],
            )

    def archive_verified(self, archive_sha256: str) -> bool:
        with self._connection() as con:
            return con.execute(
                "SELECT 1 FROM archive_exports WHERE archive_sha256=?",
                (archive_sha256,),
            ).fetchone() is not None

    def prune_archived_delivered(
        self,
        before: str,
        archive_sha256: str,
    ) -> dict[str, int]:
        """Delete only delivered rows covered by one verified archive."""
        if not re.fullmatch(r"[0-9a-f]{64}", archive_sha256):
            raise ValueError("archive hash is invalid")
        with self._connection() as con:
            verified = con.execute(
                "SELECT 1 FROM archive_exports WHERE archive_sha256=?",
                (archive_sha256,),
            ).fetchone()
            if not verified:
                raise ValueError("archive hash has not been verified")
            batch_ids = [
                row[0]
                for row in con.execute(
                    """
                    SELECT b.batch_id
                    FROM batches b
                    JOIN archive_export_batches a
                      ON a.batch_id=b.batch_id
                    WHERE a.archive_sha256=?
                      AND b.status='delivered'
                      AND b.delivered_at < ?
                    """,
                    (archive_sha256, before),
                ).fetchall()
            ]
            if not batch_ids:
                return {"deleted_batches": 0, "deleted_observations": 0}
            placeholders = ",".join("?" for _ in batch_ids)
            observations = con.execute(
                f"SELECT count(*) FROM observations WHERE batch_id IN ({placeholders})",
                batch_ids,
            ).fetchone()[0]
            con.execute(
                f"DELETE FROM observations WHERE batch_id IN ({placeholders})",
                batch_ids,
            )
            con.execute(
                f"DELETE FROM batches WHERE batch_id IN ({placeholders}) AND status='delivered'",
                batch_ids,
            )
            return {
                "deleted_batches": len(batch_ids),
                "deleted_observations": int(observations),
            }

    def retry_quarantined(self, batch_id: str, reason: str) -> None:
        """Operator-only retry that never changes an immutable batch identity/body."""
        if not reason or len(reason) > 500:
            raise ValueError("retry reason must be 1-500 characters")
        with self._connection() as con:
            row = con.execute("SELECT body,body_sha256,status FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
            if not row or row["status"] != "quarantined":
                raise ValueError("batch is not quarantined")
            if body_sha256(bytes(row["body"])) != row["body_sha256"]:
                raise ValueError("persisted batch hash is corrupt")
            con.execute("UPDATE batches SET status='pending',next_attempt_at=?,quarantine_reason=? WHERE batch_id=?", (utc_now(), f"operator retry: {reason}", batch_id))
            con.execute("INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (f"operator_retry:{batch_id}", reason, utc_now()))

    def reconcile_generation(self, *, expected_old: int, new: int, receipt: dict[str, object]) -> None:
        """Operator-only restore path. Old bytes/evidence remain exportable and untouched."""
        if new <= expected_old or expected_old < 1 or self.collector_generation() != expected_old:
            raise ValueError("persistent collector generation does not match expected old generation")
        expected = {"collector_id": self.collector_id, "prior_generation": expected_old, "new_generation": new, "status": "reconciled"}
        if any(receipt.get(key) != value for key, value in expected.items()) or ("generation" in receipt and receipt["generation"] != new):
            raise ValueError("server reconciliation receipt does not match collector generations")
        # Seal old unbatched evidence under the old generation before advancing.
        self.create_pending_batches()
        with self._connection() as con:
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite integrity check failed")
            con.execute("UPDATE collector_state SET value=? WHERE key='collector_generation'", (str(new),))

    def status(self) -> dict[str, object]:
        with self._connection() as con:
            pending = con.execute("SELECT count(*),coalesce(sum(length(body)),0),min(created_at) FROM batches WHERE status='pending'").fetchone()
            quarantined = con.execute("SELECT count(*) FROM batches WHERE status='quarantined'").fetchone()[0]
            latest = con.execute("SELECT max(observed_at) FROM observations").fetchone()[0]
            ack = con.execute("SELECT max(delivered_at) FROM batches WHERE status='delivered'").fetchone()[0]
            archive = con.execute(
                "SELECT count(*),max(verified_at) FROM archive_exports"
            ).fetchone()
        stat = os.statvfs(self.path.parent)
        backup, tick, backup_error = self.diagnostic("offdevice_backup"), self.diagnostic("internal_tick"), self.diagnostic("offdevice_backup_error")
        spool_utilization = self.diagnostic("spool_utilization")
        backup_age = None
        if backup:
            backup_age = int((datetime.now(timezone.utc) - datetime.fromisoformat(backup[1].replace("Z", "+00:00"))).total_seconds())
        oldest_pending_age = 0
        if pending[2]:
            oldest_pending_age = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(pending[2].replace("Z", "+00:00"))).total_seconds()))
        time_sync_path = self.path.parent / "time-sync-status.json"
        try:
            time_sync_status = json.loads(time_sync_path.read_text(encoding="ascii"))
            checked_at = datetime.fromisoformat(str(time_sync_status["checked_at"]).replace("Z", "+00:00"))
            fresh = 0 <= (datetime.now(timezone.utc) - checked_at).total_seconds() <= 180
            time_sync = str(time_sync_status["status"]) if fresh else "unknown"
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            time_sync = "unknown"
        if time_sync not in {"synchronized", "unsynchronized"}:
            time_sync = "unknown"
        return {"collector_id": self.collector_id, "collector_generation": self.collector_generation(), "latest_durable_observation": latest, "pending_batches": pending[0], "quarantined_batches": quarantined, "pending_bytes": pending[1], "oldest_pending_at": pending[2], "oldest_pending_age_seconds": oldest_pending_age, "last_cloud_acknowledgement": ack, "verified_archive_count": archive[0], "last_verified_archive_at": archive[1], "disk_free_bytes": stat.f_bavail * stat.f_frsize, "spool_bytes": self.spool_bytes(), "spool_utilization": spool_utilization[0] if spool_utilization else None, "last_internal_tick": tick[1] if tick else None, "time_sync": time_sync, "offdevice_backup": backup[0] if backup else "unknown", "offdevice_backup_updated_at": backup[1] if backup else None, "offdevice_backup_error": backup_error[0] if backup_error else None, "offdevice_backup_age_seconds": backup_age, "offdevice_backup_healthy": bool(backup and not backup_error and backup[0] == "verified" and backup_age is not None and backup_age <= 86400)}

    def spool_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists(): total += candidate.stat().st_size
        return total
