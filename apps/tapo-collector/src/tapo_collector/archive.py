from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Iterator, Mapping

from .wire import body_sha256, canonical_json

ARCHIVE_FORMAT_VERSION = 1
_SAFE_BATCH_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class ArchiveError(ValueError):
    """Raised when an archive cannot be safely exported or verified."""


@dataclass(frozen=True)
class BatchManifest:
    batch_id: str
    body_sha256: str
    created_at: str
    delivered_at: str


@dataclass(frozen=True)
class ArchiveManifest:
    format_version: int
    collector_id: str
    collector_generation: int
    cutoff: str
    archive_sha256: str
    archive_bytes: int
    batch_count: int
    observation_count: int
    min_created_at: str | None
    max_created_at: str | None
    batches: tuple[BatchManifest, ...]

    def as_json(self) -> dict[str, object]:
        value = asdict(self)
        value["batches"] = [asdict(batch) for batch in self.batches]
        return value


@dataclass(frozen=True)
class ArchiveResult:
    archive_path: Path
    manifest_path: Path
    manifest: ArchiveManifest


def export_delivered_batches(
    database: str | Path,
    collector_id: str,
    output_directory: str | Path,
    before: datetime,
    collector_generation: int | None = None,
) -> ArchiveResult:
    """Write a deterministic archive of delivered batches before ``before``."""
    cutoff = _utc_timestamp(before)
    if collector_generation is not None and collector_generation < 1:
        raise ArchiveError("collector generation is invalid")
    safe_collector_id = _safe_component(collector_id, "collector_id")
    output = Path(output_directory)
    output.mkdir(parents=True, exist_ok=True)
    generation_suffix = f"-g{collector_generation}" if collector_generation is not None else ""
    stem = f"tapo-batches-{safe_collector_id}{generation_suffix}-{_compact_timestamp(cutoff)}"
    archive_path = output / f"{stem}.jsonl.gz"
    manifest_path = output / f"{stem}.manifest.json"

    if archive_path.exists() or manifest_path.exists():
        if not archive_path.is_file() or not manifest_path.is_file():
            raise ArchiveError("archive has only one of its two artifact files")
        manifest = verify_archive(archive_path, manifest_path)
        if (
            manifest.collector_id != collector_id
            or manifest.cutoff != cutoff
            or (
                collector_generation is not None
                and manifest.collector_generation != collector_generation
            )
        ):
            raise ArchiveError("existing archive identity differs from requested export")
        return ArchiveResult(archive_path, manifest_path, manifest)

    temporary_archive = _temporary_path(output, archive_path.name)
    try:
        batch_manifests: list[BatchManifest] = []
        observation_count = 0
        generation: int | None = None
        with temporary_archive.open("wb") as raw:
            with gzip.GzipFile(
                fileobj=raw,
                mode="wb",
                filename="",
                mtime=0,
            ) as compressed:
                for row in _read_batches(database, cutoff):
                    body = _body_bytes(row["body"])
                    stored_hash = _required_text(row["body_sha256"], "body_sha256")
                    actual_hash = body_sha256(body)
                    if stored_hash != actual_hash:
                        raise ArchiveError(
                            f"persisted body hash mismatch for batch {row['batch_id']}"
                        )
                    batch = _batch_from_body(
                        body,
                        expected_batch_id=_required_text(row["batch_id"], "batch_id"),
                        expected_collector_id=collector_id,
                    )
                    if (
                        collector_generation is not None
                        and batch[0] != collector_generation
                    ):
                        continue
                    if generation is None:
                        generation = batch[0]
                    elif generation != batch[0]:
                        raise ArchiveError("one archive spans collector generations")
                    batch_id, observations = batch[1], batch[2]
                    record = {
                        "batch_id": batch_id,
                        "body_sha256": stored_hash,
                        "created_at": _required_text(row["created_at"], "created_at"),
                        "delivered_at": _required_text(row["delivered_at"], "delivered_at"),
                        "body_base64": base64.b64encode(body).decode("ascii"),
                    }
                    compressed.write(canonical_json(record))
                    compressed.write(b"\n")
                    batch_manifests.append(
                        BatchManifest(
                            batch_id=batch_id,
                            body_sha256=stored_hash,
                            created_at=record["created_at"],
                            delivered_at=record["delivered_at"],
                        )
                    )
                    observation_count += observations
            raw.flush()

        if generation is None and collector_generation is not None:
            generation = collector_generation
        if generation is None:
            generation = _collector_generation(database)
        archive_hash, archive_bytes = _file_digest(temporary_archive)
        manifest = ArchiveManifest(
            format_version=ARCHIVE_FORMAT_VERSION,
            collector_id=collector_id,
            collector_generation=generation,
            cutoff=cutoff,
            archive_sha256=archive_hash,
            archive_bytes=archive_bytes,
            batch_count=len(batch_manifests),
            observation_count=observation_count,
            min_created_at=min(
                (batch.created_at for batch in batch_manifests),
                default=None,
            ),
            max_created_at=max(
                (batch.created_at for batch in batch_manifests),
                default=None,
            ),
            batches=tuple(batch_manifests),
        )
        _write_atomic(manifest_path, canonical_json(manifest.as_json()) + b"\n")
        temporary_archive.replace(archive_path)
        verified = verify_archive(archive_path, manifest_path)
        return ArchiveResult(archive_path, manifest_path, verified)
    finally:
        temporary_archive.unlink(missing_ok=True)


def verify_archive(
    archive_path: str | Path,
    manifest_path: str | Path,
) -> ArchiveManifest:
    """Verify archive bytes, manifest metadata, and every exact batch body."""
    archive = Path(archive_path)
    manifest = _read_manifest(Path(manifest_path))
    actual_hash, actual_bytes = _file_digest(archive)
    if actual_hash != manifest.archive_sha256 or actual_bytes != manifest.archive_bytes:
        raise ArchiveError("archive file hash or size does not match its manifest")

    expected = {batch.batch_id: batch for batch in manifest.batches}
    seen: set[str] = set()
    observed_count = 0
    generation: int | None = None
    with gzip.open(archive, "rb") as compressed:
        for raw_line in compressed:
            if not raw_line.strip():
                continue
            record = _record_from_json(raw_line)
            batch_id = _required_text(record.get("batch_id"), "batch_id")
            if batch_id in seen:
                raise ArchiveError(f"duplicate batch {batch_id}")
            seen.add(batch_id)
            listed = expected.get(batch_id)
            if listed is None:
                raise ArchiveError(f"batch {batch_id} is missing from the manifest")
            if any(
                record.get(field) != getattr(listed, field)
                for field in ("body_sha256", "created_at", "delivered_at")
            ):
                raise ArchiveError(f"manifest metadata mismatch for batch {batch_id}")
            encoded = record.get("body_base64")
            if not isinstance(encoded, str):
                raise ArchiveError(f"batch {batch_id} has no encoded body")
            try:
                body = base64.b64decode(encoded.encode("ascii"), validate=True)
            except (ValueError, UnicodeEncodeError) as exc:
                raise ArchiveError(f"batch {batch_id} has invalid body encoding") from exc
            if body_sha256(body) != listed.body_sha256:
                raise ArchiveError(f"body hash mismatch for batch {batch_id}")
            body_generation, body_batch_id, body_observations = _batch_from_body(
                body,
                expected_batch_id=batch_id,
                expected_collector_id=manifest.collector_id,
            )
            if generation is None:
                generation = body_generation
            elif generation != body_generation:
                raise ArchiveError("archive contains multiple collector generations")
            observed_count += body_observations

    if seen != set(expected):
        raise ArchiveError("manifest contains batches absent from archive")
    if len(seen) != manifest.batch_count:
        raise ArchiveError("manifest batch count is incorrect")
    if observed_count != manifest.observation_count:
        raise ArchiveError("manifest observation count is incorrect")
    if generation is not None and generation != manifest.collector_generation:
        raise ArchiveError("manifest collector generation is incorrect")
    return manifest


def extract_archive(
    archive_path: str | Path,
    manifest_path: str | Path,
    destination: str | Path,
) -> tuple[Path, ...]:
    """Restore exact batch bodies into a safe, operator-selected directory."""
    manifest = verify_archive(archive_path, manifest_path)
    destination_path = Path(destination)
    destination_path.mkdir(parents=True, exist_ok=True)
    restored: list[Path] = []
    with gzip.open(archive_path, "rb") as compressed:
        for raw_line in compressed:
            if not raw_line.strip():
                continue
            record = _record_from_json(raw_line)
            batch_id = _required_text(record.get("batch_id"), "batch_id")
            _safe_component(batch_id, "batch_id")
            encoded = record.get("body_base64")
            if not isinstance(encoded, str):
                raise ArchiveError(f"batch {batch_id} has no encoded body")
            body = base64.b64decode(encoded.encode("ascii"), validate=True)
            target = destination_path / f"{batch_id}.json"
            if target.exists():
                if target.read_bytes() != body:
                    raise ArchiveError(f"restore target differs for batch {batch_id}")
            else:
                _write_atomic(target, body)
            restored.append(target)
    if len(restored) != manifest.batch_count:
        raise ArchiveError("restored batch count is incorrect")
    return tuple(restored)


def _read_batches(
    database: str | Path,
    cutoff: str,
) -> Iterator[sqlite3.Row]:
    connection = sqlite3.connect(f"file:{Path(database)}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    try:
        connection.execute("BEGIN")
        rows = connection.execute(
            """
            select batch_id, body, body_sha256, created_at, delivered_at
            from batches
            where status = 'delivered'
              and delivered_at is not null
              and delivered_at < ?
            order by delivered_at, batch_id
            """,
            (cutoff,),
        )
        yield from rows
    finally:
        connection.rollback()
        connection.close()


def _collector_generation(database: str | Path) -> int:
    connection = sqlite3.connect(f"file:{Path(database)}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "select value from collector_state where key = 'collector_generation'"
        ).fetchone()
    finally:
        connection.close()
    if not row:
        raise ArchiveError("collector generation is missing")
    try:
        generation = int(row[0])
    except (TypeError, ValueError) as exc:
        raise ArchiveError("collector generation is invalid") from exc
    if generation < 1:
        raise ArchiveError("collector generation is invalid")
    return generation


def _batch_from_body(
    body: bytes,
    *,
    expected_batch_id: str,
    expected_collector_id: str,
) -> tuple[int, str, int]:
    try:
        value = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ArchiveError(f"batch {expected_batch_id} is not valid JSON") from exc
    record = _record(value, f"batch {expected_batch_id}")
    batch_id = _required_text(record.get("batch_id"), "batch_id")
    collector_id = _required_text(record.get("collector_id"), "collector_id")
    if batch_id != expected_batch_id:
        raise ArchiveError(f"batch ID mismatch for {expected_batch_id}")
    if collector_id != expected_collector_id:
        raise ArchiveError(f"collector ID mismatch for batch {batch_id}")
    generation = record.get("collector_generation")
    if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
        raise ArchiveError(f"collector generation is invalid for batch {batch_id}")
    observations = record.get("observations")
    if not isinstance(observations, list):
        raise ArchiveError(f"observations are invalid for batch {batch_id}")
    return generation, batch_id, len(observations)


def _read_manifest(path: Path) -> ArchiveManifest:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArchiveError("manifest cannot be read") from exc
    record = _record(value, "manifest")
    format_version = record.get("format_version")
    collector_generation = record.get("collector_generation")
    batch_count = record.get("batch_count")
    observation_count = record.get("observation_count")
    archive_bytes = record.get("archive_bytes")
    if any(
        not isinstance(item, int) or isinstance(item, bool) or item < 0
        for item in (
            format_version,
            collector_generation,
            batch_count,
            observation_count,
            archive_bytes,
        )
    ):
        raise ArchiveError("manifest numeric field is invalid")
    if collector_generation < 1:
        raise ArchiveError("manifest collector generation is invalid")
    if format_version != ARCHIVE_FORMAT_VERSION:
        raise ArchiveError("unsupported archive format")
    batches_value = record.get("batches")
    if not isinstance(batches_value, list):
        raise ArchiveError("manifest batches are invalid")
    batches = tuple(_batch_manifest(item) for item in batches_value)
    if len(batches) != batch_count:
        raise ArchiveError("manifest batch count is incorrect")
    return ArchiveManifest(
        format_version=format_version,
        collector_id=_required_text(record.get("collector_id"), "collector_id"),
        collector_generation=collector_generation,
        cutoff=_required_text(record.get("cutoff"), "cutoff"),
        archive_sha256=_required_hash(record.get("archive_sha256"), "archive_sha256"),
        archive_bytes=archive_bytes,
        batch_count=batch_count,
        observation_count=observation_count,
        min_created_at=_optional_text(record.get("min_created_at"), "min_created_at"),
        max_created_at=_optional_text(record.get("max_created_at"), "max_created_at"),
        batches=batches,
    )


def _batch_manifest(value: object) -> BatchManifest:
    record = _record(value, "batch manifest")
    return BatchManifest(
        batch_id=_required_text(record.get("batch_id"), "batch_id"),
        body_sha256=_required_hash(record.get("body_sha256"), "body_sha256"),
        created_at=_required_text(record.get("created_at"), "created_at"),
        delivered_at=_required_text(record.get("delivered_at"), "delivered_at"),
    )


def _record_from_json(raw_line: bytes) -> Mapping[str, object]:
    try:
        return _record(json.loads(raw_line), "archive record")
    except json.JSONDecodeError as exc:
        raise ArchiveError("archive contains invalid JSON") from exc


def _record(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ArchiveError(f"{name} must be an object")
    return value


def _body_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, memoryview):
        return value.tobytes()
    raise ArchiveError("persisted batch body is not bytes")


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ArchiveError(f"{name} is invalid")
    return value


def _optional_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, name)


def _required_hash(value: object, name: str) -> str:
    result = _required_text(value, name)
    if not re.fullmatch(r"[0-9a-f]{64}", result):
        raise ArchiveError(f"{name} is invalid")
    return result


def _safe_component(value: str, name: str) -> str:
    if not _SAFE_BATCH_ID.fullmatch(value):
        raise ArchiveError(f"{name} contains unsafe path characters")
    return value


def _utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise ArchiveError("cutoff must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _compact_timestamp(value: str) -> str:
    return value.replace("-", "").replace(":", "").replace("+00:00", "").replace("Z", "Z")


def _file_digest(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _temporary_path(directory: Path, name: str) -> Path:
    handle = tempfile.NamedTemporaryFile(
        dir=directory,
        prefix=f".{name}.",
        suffix=".tmp",
        delete=False,
    )
    handle.close()
    return Path(handle.name)


def _write_atomic(path: Path, content: bytes) -> None:
    temporary = _temporary_path(path.parent, path.name)
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
