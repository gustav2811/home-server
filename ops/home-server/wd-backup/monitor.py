#!/usr/bin/env python3
"""Report persistent WD backup freshness separately from off-site status."""
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import sys
from zoneinfo import ZoneInfo

SLUG = "home-server-wd-local-backup"
CONFIG = {"schedule": {"type": "crontab", "value": "0 10 * * *"},
          "timezone": "Africa/Johannesburg", "checkin_margin": 30,
          "max_runtime": 5, "failure_issue_threshold": 1, "recovery_threshold": 1}
STATUS = Path("/var/lib/home-server-wd-backup/status")


def failures(state: str, completed_epoch: int, now_epoch: int) -> list[str]:
    if state != "success":
        return ["wd_backup_failed"]
    age = now_epoch - completed_epoch
    zone = ZoneInfo("Africa/Johannesburg")
    previous = datetime.fromtimestamp(completed_epoch, zone).date()
    today = datetime.fromtimestamp(now_epoch, zone).date()
    if completed_epoch <= 0 or age < -60 or age > 26 * 3600 or previous != today:
        return ["wd_backup_stale"]
    return []


def status_failures(path: Path = STATUS) -> list[str]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 32:
                return ["wd_backup_status_invalid"]
            state = source.read(33).decode("ascii").strip()
        return failures(state, int(info.st_mtime), int(datetime.now(timezone.utc).timestamp()))
    except (OSError, ValueError, UnicodeError, OverflowError):
        return ["wd_backup_status_unavailable"]


def main() -> int:
    sys.path.insert(0, "/opt/home-server-monitoring")
    from home_server_monitor import load_sentry, submit_checkin
    problems = status_failures()
    result = submit_checkin(load_sentry(), SLUG, problems, CONFIG)
    if problems:
        print(",".join(problems), file=sys.stderr)
    return 0 if result else 1


if __name__ == "__main__":
    sys.exit(main())
