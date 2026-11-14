#!/usr/bin/env python3
"""Bound local derived Parquet history without touching exact R2 archives."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re


ARCHIVE_HASH = re.compile(r"^[0-9a-f]{64}$")


def expired(directory: str | Path, before: datetime) -> list[tuple[Path, Path]]:
    root = Path(directory)
    result: list[tuple[Path, Path]] = []
    for sidecar in sorted(root.glob("*.parquet.manifest.json")):
        parquet = Path(str(sidecar)[: -len(".manifest.json")])
        if not parquet.is_file():
            continue
        try:
            metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            archive_sha256 = metadata["archive_sha256"]
            generated_at = datetime.fromisoformat(
                str(metadata["generated_at"]).replace("Z", "+00:00")
            )
        except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if (
            isinstance(archive_sha256, str)
            and ARCHIVE_HASH.fullmatch(archive_sha256)
            and generated_at < before
        ):
            result.append((parquet, sidecar))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--before", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    before = datetime.fromisoformat(args.before.replace("Z", "+00:00"))
    if before.tzinfo is None:
        parser.error("before must include a timezone")
    targets = expired(args.directory, before.astimezone(timezone.utc))
    if args.apply:
        for parquet, sidecar in targets:
            parquet.unlink()
            sidecar.unlink()
    print(
        json.dumps(
            {
                "status": "applied" if args.apply else "planned",
                "expired": len(targets),
                "files": [str(path) for pair in targets for path in pair],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
