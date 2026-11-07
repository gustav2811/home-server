#!/usr/bin/env python3
"""Report WD backup freshness separately from the off-site backup status."""
from datetime import datetime, timezone
import subprocess
import sys

SLUG = "home-server-wd-local-backup"
CONFIG = {"schedule": {"type": "crontab", "value": "0 10 * * *"},
          "timezone": "Africa/Johannesburg", "checkin_margin": 30,
          "max_runtime": 5, "failure_issue_threshold": 1, "recovery_threshold": 1}


def failures(result: str, completed_epoch: int, now_epoch: int) -> list[str]:
    if result != "success":
        return ["wd_backup_failed"]
    age = now_epoch - completed_epoch
    if completed_epoch <= 0 or age < -60 or age > 26 * 3600:
        return ["wd_backup_stale"]
    return []


def systemd_failures() -> list[str]:
    try:
        def field(name: str) -> str:
            return subprocess.check_output(
                ["systemctl", "show", "home-server-wd-backup.service", "-p", name, "--value"],
                text=True, timeout=5).strip()
        result = field("Result")
        completed = field("ExecMainExitTimestamp")
        epoch = int(subprocess.check_output(["date", "-d", completed, "+%s"], text=True, timeout=5))
        return failures(result, epoch, int(datetime.now(timezone.utc).timestamp()))
    except (OSError, ValueError, subprocess.SubprocessError):
        return ["wd_backup_status_unavailable"]


def main() -> int:
    sys.path.insert(0, "/opt/home-server-monitoring")
    from home_server_monitor import load_sentry, submit_checkin
    problems = systemd_failures()
    sentry = load_sentry()
    result = submit_checkin(sentry, SLUG, problems, CONFIG)
    if problems:
        print(",".join(problems), file=sys.stderr)
    return 0 if result else 1


if __name__ == "__main__":
    sys.exit(main())
