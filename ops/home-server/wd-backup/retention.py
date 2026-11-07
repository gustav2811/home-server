#!/usr/bin/env python3
"""Plan removal of old, fully named WD backups; the caller checks the mount."""
import os
import hashlib
from pathlib import Path
import re
import sys

PATTERNS = {
    "collector": re.compile(r"home-collector-\d{8}T\d{6}Z\.tar\.age"),
    "homeassistant": re.compile(r"homeassistant-\d{8}T\d{6}Z\.tar\.gz\.age"),
}


def valid_checksum(path: Path) -> bool:
    sidecar = path.with_name(path.name + ".sha256")
    if sidecar.is_symlink() or not sidecar.is_file():
        return False
    try:
        record = sidecar.read_text(encoding="ascii").strip()
        expected, separator, name = record.partition("  ")
        if not separator or name != path.name or not re.fullmatch(r"[0-9a-f]{64}", expected):
            return False
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == expected
    except (OSError, UnicodeError):
        return False


def plan(directory: Path, kind: str, keep: int = 14) -> list[Path]:
    if kind not in PATTERNS or keep < 1 or directory.is_symlink():
        raise ValueError("invalid backup directory or retention")
    candidates = sorted((p for p in directory.iterdir()
                         if PATTERNS[kind].fullmatch(p.name)
                         and p.is_file() and not p.is_symlink()
                         and valid_checksum(p)),
                        key=lambda p: p.name, reverse=True)
    result = []
    for path in candidates[keep:]:
        result.append(path)
        sidecar = path.with_name(path.name + ".sha256")
        if sidecar.is_file() and not sidecar.is_symlink():
            result.append(sidecar)
    return result


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: retention.py <directory> <collector|homeassistant>")
    for entry in plan(Path(sys.argv[1]), sys.argv[2]):
        os.write(1, os.fsencode(entry) + b"\0")
