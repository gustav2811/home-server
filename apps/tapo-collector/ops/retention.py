#!/usr/bin/env python3
"""Retain seven daily and four weekly verified collector archives."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

PATTERN = re.compile(r'home-collector-(\d{8}T\d{6}Z)\.tar\.age')


def expired(directory):
    records = []
    for path in Path(directory).iterdir():
        match = PATTERN.fullmatch(path.name)
        if path.is_file() and not path.is_symlink() and match:
            records.append((datetime.strptime(match[1], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc), path))
    records.sort(reverse=True)
    days, weeks, keep = set(), set(), set()
    for stamp, path in records:
        day, week = stamp.date(), stamp.isocalendar()[:2]
        if day not in days and len(days) < 7:
            days.add(day)
            keep.add(path)
        if week not in weeks and len(weeks) < 4:
            weeks.add(week)
            keep.add(path)
    return [path for _, path in records if path not in keep]


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.apply and not Path('/etc/home-collector/restore-qualified').is_file():
        parser.error('actual encrypted off-device restore must be qualified before retention')
    targets = expired(args.directory)
    if args.apply:
        for target in targets:
            target.unlink()
    print(json.dumps({'expired': len(targets), 'applied': args.apply}))
