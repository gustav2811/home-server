#!/usr/bin/env python3
"""Online SQLite backup; restore is deliberately offline and refuses replacement."""
from contextlib import closing
import argparse
import json
import os
import sqlite3
from pathlib import Path


def check(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        if db.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite integrity check failed")
        identity = db.execute("select value from collector_state where key='collector_id'").fetchone()
        if not identity:
            raise RuntimeError("missing persistent collector identity")
        return identity[0]


def backup(source, target):
    source, target = Path(source), Path(target)
    if target.exists():
        raise ValueError("destination already exists")
    os.umask(0o077)
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            dst.execute("pragma journal_mode=DELETE")
    check(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["backup", "restore", "verify"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if args.command == "verify":
        check(args.source)
    else:
        if args.destination is None:
            parser.error("destination required")
        if args.command == "restore":
            check(args.source)
        backup(args.source, args.destination)
    print(json.dumps({"status": "verified", "command": args.command}))


if __name__ == "__main__":
    main()
