#!/usr/bin/env python3
"""Build a local DuckDB-queryable Parquet projection from an exact archive."""
from __future__ import annotations

import argparse
import base64
from dataclasses import asdict
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import tempfile

import duckdb

from tapo_collector.archive import ArchiveError, verify_archive


OBSERVATION_COLUMNS = """
  archive_format_version INTEGER,
  archive_sha256 VARCHAR,
  collector_id VARCHAR,
  collector_generation BIGINT,
  batch_id VARCHAR,
  batch_body_sha256 VARCHAR,
  observation_id VARCHAR,
  device_id VARCHAR,
  method VARCHAR,
  query_revision BIGINT,
  observed_at VARCHAR,
  requested_interval_json VARCHAR,
  result_json VARCHAR
"""


def build_parquet(
    archive_path: str | Path,
    manifest_path: str | Path,
    output_path: str | Path,
) -> dict[str, object]:
    archive = Path(archive_path)
    manifest = verify_archive(archive, manifest_path)
    output = Path(output_path)
    if output.exists():
        raise ArchiveError(f"Parquet output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    temporary_jsonl = _temporary_jsonl(output.parent)
    temporary_output = _temporary_output(output.parent)
    observation_count = 0
    try:
        with temporary_jsonl.open("w", encoding="utf-8") as target:
            with gzip.open(archive, "rb") as compressed:
                for raw_line in compressed:
                    if not raw_line.strip():
                        continue
                    record = _record(json.loads(raw_line), "archive record")
                    body_encoded = _required_text(record.get("body_base64"), "body_base64")
                    body = base64.b64decode(body_encoded.encode("ascii"), validate=True)
                    batch = _record(json.loads(body), "batch")
                    observations = batch.get("observations")
                    if not isinstance(observations, list):
                        raise ArchiveError("batch observations are invalid")
                    for observation in observations:
                        item = _record(observation, "observation")
                        row = {
                            "archive_format_version": manifest.format_version,
                            "archive_sha256": manifest.archive_sha256,
                            "collector_id": _required_text(batch.get("collector_id"), "collector_id"),
                            "collector_generation": batch.get("collector_generation"),
                            "batch_id": _required_text(batch.get("batch_id"), "batch_id"),
                            "batch_body_sha256": _required_text(record.get("body_sha256"), "body_sha256"),
                            "observation_id": _required_text(item.get("observation_id"), "observation_id"),
                            "device_id": _required_text(item.get("device_id"), "device_id"),
                            "method": _required_text(item.get("method"), "method"),
                            "query_revision": item.get("query_revision"),
                            "observed_at": _required_text(item.get("observed_at"), "observed_at"),
                            "requested_interval_json": _json_text(item.get("requested_interval")),
                            "result_json": _json_text(item.get("result")),
                        }
                        if not isinstance(row["collector_generation"], int) or isinstance(row["collector_generation"], bool):
                            raise ArchiveError("collector generation is invalid")
                        if not isinstance(row["query_revision"], int) or isinstance(row["query_revision"], bool):
                            raise ArchiveError("query revision is invalid")
                        target.write(json.dumps(row, sort_keys=True, separators=(",", ":")))
                        target.write("\n")
                        observation_count += 1

        connection = duckdb.connect(":memory:")
        try:
            if observation_count:
                connection.execute(
                    "CREATE TABLE observations AS SELECT * FROM read_json_auto(?)",
                    [str(temporary_jsonl)],
                )
            else:
                connection.execute(f"CREATE TABLE observations ({OBSERVATION_COLUMNS})")
            connection.execute(
                "COPY observations TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",
                [str(temporary_output)],
            )
        finally:
            connection.close()
        temporary_output.replace(output)
    finally:
        temporary_jsonl.unlink(missing_ok=True)
        temporary_output.unlink(missing_ok=True)

    sidecar = Path(f"{output}.manifest.json")
    sidecar.write_text(
        json.dumps(
            {
                "archive_sha256": manifest.archive_sha256,
                "source_manifest": str(manifest_path),
                "observation_count": observation_count,
                "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "status": "written",
        "output": str(output),
        "sidecar": str(sidecar),
        "archive_sha256": manifest.archive_sha256,
        "observation_count": observation_count,
        "manifest": asdict(manifest),
    }


def _temporary_jsonl(directory: Path) -> Path:
    handle = tempfile.NamedTemporaryFile(
        dir=directory,
        prefix=".tapo-observations.",
        suffix=".jsonl",
        delete=False,
    )
    handle.close()
    return Path(handle.name)


def _temporary_output(directory: Path) -> Path:
    handle = tempfile.NamedTemporaryFile(
        dir=directory,
        prefix=".tapo-observations.",
        suffix=".parquet.tmp",
        delete=False,
    )
    handle.close()
    return Path(handle.name)


def _record(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ArchiveError(f"{name} must be an object")
    return value


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ArchiveError(f"{name} is invalid")
    return value


def _json_text(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build_parquet(args.archive, args.manifest, args.output), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
