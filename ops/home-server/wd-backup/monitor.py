#!/usr/bin/env python3
"""Report WD backup freshness to a dedicated Healthchecks.io check."""
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import sys
from zoneinfo import ZoneInfo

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
    from home_server_monitor import load_healthchecks_heartbeat_url, send_healthchecks_heartbeat
    problems = status_failures()
    endpoint = load_healthchecks_heartbeat_url()
    send_healthchecks_heartbeat(endpoint.rstrip("/") + ("/fail" if problems else ""))
    if problems:
        print(",".join(problems), file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
