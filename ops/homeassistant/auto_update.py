#!/usr/bin/env python3
"""Update Home Assistant to the newest stable release, or put the old one back.

Runs as root from homeassistant-update.timer, after the daily backup. It
updates only when a verified off-site backup is recent, copies the config while
Home Assistant is stopped, and restores that copy together with the old image
if the new release does not come up properly (Home Assistant cannot open a
database that a newer release has migrated). A release that failed is not tried
again. The first release of a month (x.y.0) is skipped until its first patch.
The running image is pinned by digest in /opt/homeassistant/.env.
"""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.request

IMAGE = "ghcr.io/home-assistant/home-assistant"
ROOT = Path("/opt/homeassistant")
STATE = Path("/var/lib/homeassistant-update/state.json")
VERIFIED = Path("/var/lib/homeassistant-backup/verified-at")
LOCK = Path("/run/lock/homeassistant-backup.lock")  # shared with backup-r2.sh
NTFY = Path("/etc/home-server-maintenance/ntfy-publisher.json")
CONTAINER = "homeassistant-homeassistant-1"
BACKUP_MAX_AGE = dt.timedelta(hours=26)
MIN_FREE_BYTES = 10 * 1024**3
HEALTH_SECONDS = 420
VERSION = re.compile(r"(\d{4})\.(\d{1,2})\.(\d+)")


class UpdateError(Exception):
    pass


def run(*cmd: str, timeout: int = 1200) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if out.returncode:
        raise UpdateError(f"{' '.join(cmd[:3])} failed: {out.stderr.strip()[-300:]}")
    return out.stdout.strip()


def parse(version: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(version)
    if not match:
        raise UpdateError(f"not a stable version: {version!r}")
    return tuple(int(part) for part in match.groups())


def decide(current: str, candidate: str, failed: list[str]) -> str | None:
    """Return why the candidate should be skipped, or None to install it."""
    new = parse(candidate)
    if new <= parse(current):
        return "already up to date"
    if candidate in failed:
        return "this release failed before; waiting for the next one"
    if new[2] == 0:
        return "first release of the month; waiting for its first patch"
    return None


def pull(reference: str) -> tuple[str, str]:
    """Pull an image by digest and return (version, reference).

    Never pull the moving tag itself: that strips the name from the image it
    pointed to before, and a nameless image can be pruned.
    """
    if not re.fullmatch(re.escape(IMAGE) + r"@sha256:[0-9a-f]{64}", reference):
        raise UpdateError(f"not a pinned Home Assistant image: {reference!r}")
    run("docker", "pull", "--quiet", reference)
    labels = json.loads(run("docker", "image", "inspect", reference))[0]["Config"]["Labels"]
    return labels["io.hass.version"], reference


def stable_reference() -> str:
    manifest = json.loads(run("docker", "buildx", "imagetools", "inspect", "--format",
                              "{{json .Manifest}}", f"{IMAGE}:stable", timeout=60))
    return f"{IMAGE}@{manifest['digest']}"


def check_backup(now: dt.datetime) -> None:
    try:
        stamp = dt.datetime.fromisoformat(VERIFIED.read_text().strip())
        age = now - stamp
    except (OSError, ValueError, TypeError) as exc:
        raise UpdateError("no verified backup") from exc
    if not dt.timedelta(minutes=-5) <= age <= BACKUP_MAX_AGE:
        raise UpdateError(f"the last verified backup is too old ({stamp:%Y-%m-%d %H:%M} UTC)")


def pin(reference: str) -> None:
    tmp = ROOT / ".env.tmp"
    tmp.write_text(f"# Written by homeassistant-update. Overrides the digest in compose.yaml.\n"
                   f"HOMEASSISTANT_IMAGE={reference}\n")
    tmp.chmod(0o644)
    os.replace(tmp, ROOT / ".env")


def compose(*args: str) -> None:
    run("docker", "compose", "--project-directory", str(ROOT), "-f", str(ROOT / "compose.yaml"), *args)


def wait_healthy(version: str, deadline_seconds: int = HEALTH_SECONDS) -> None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        state = json.loads(run("docker", "inspect", CONTAINER))[0]
        if state["RestartCount"] > 1:
            raise UpdateError("it keeps restarting")
        if state["State"].get("Health", {}).get("Status") == "healthy":
            break
        time.sleep(5)
    else:
        raise UpdateError("it did not become healthy in time")
    # Recovery mode also answers HTTP, so a healthy container is not enough.
    logs = subprocess.run(["docker", "logs", CONTAINER], capture_output=True, text=True, timeout=60)
    if "recovery mode" in (logs.stdout + logs.stderr).lower():
        raise UpdateError("it started in recovery mode")
    if (ROOT / "config/.HA_VERSION").read_text().strip() != version:
        raise UpdateError("it reports the wrong version")


def copy_tree(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    run("cp", "-a", "--", str(source), str(target))


def install(old: tuple[str, str], new: tuple[str, str]) -> None:
    rollback = ROOT / "rollback"
    rollback.mkdir(mode=0o700, exist_ok=True)
    rollback.chmod(0o700)
    snapshot, failed = rollback / "config", rollback / "failed-config"
    config = ROOT / "config"
    copied = False
    try:
        compose("stop")
        copy_tree(config, snapshot)
        copied = True
        pin(new[1])
        compose("up", "-d")
        wait_healthy(new[0])
    except Exception as exc:
        try:
            compose("stop")
            if copied:
                if failed.exists():
                    shutil.rmtree(failed)
                config.rename(failed)
                run("cp", "-a", "--", str(snapshot), str(config))
            pin(old[1])
            compose("up", "-d")
            wait_healthy(old[0])
        except Exception as second:
            raise UpdateError(f"{new[0]} failed ({exc}) and going back to {old[0]} also failed "
                              f"({second}). Home Assistant may be down.") from exc
        raise UpdateError(f"{new[0]} failed: {exc}. {old[0]} is running again.") from exc


def notify(message: str) -> None:
    config = json.loads(NTFY.read_text())
    body = json.dumps({"topic": config["topic"], "title": "Home Assistant update", "message": message})
    request = urllib.request.Request("https://ntfy.sh/", data=body.encode(), headers={
        "Authorization": f"Bearer {config['token']}", "Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=15).close()


def update(check_only: bool) -> str:
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    failed = state.get("failed", [])
    running = json.loads(run("docker", "inspect", CONTAINER))[0]
    if not running["State"]["Running"]:
        raise UpdateError("Home Assistant is not running; not touching it")
    if shutil.disk_usage(ROOT).free < MIN_FREE_BYTES:
        raise UpdateError("less than 10 GB of disk space free")
    new = pull(stable_reference())
    # Also confirms the image a rollback needs is on disk before anything stops.
    old = pull(running["Config"]["Image"])
    reason = decide(old[0], new[0], failed)
    if reason:
        return f"{old[0]} running, {new[0]} available: {reason}"
    check_backup(dt.datetime.now(dt.timezone.utc))
    if check_only:
        return f"would update {old[0]} to {new[0]}"
    STATE.parent.mkdir(parents=True, exist_ok=True)
    try:
        install(old, new)
    except UpdateError:
        STATE.write_text(json.dumps({**state, "failed": failed + [new[0]]}))
        raise
    # Keep the image just replaced for a manual rollback; drop the one before it.
    stale = state.get("previous_image")
    if stale and stale not in (old[1], new[1]):
        subprocess.run(["docker", "image", "rm", stale], capture_output=True, timeout=120)
    STATE.write_text(json.dumps({"failed": failed, "previous_image": old[1], "previous_version": old[0]}))
    return f"updated {old[0]} to {new[0]}"


def main() -> int:
    check_only = sys.argv[1:] == ["--check"]
    if sys.argv[1:] and not check_only:
        print("usage: auto_update.py [--check]", file=sys.stderr)
        return 2
    os.umask(0o077)
    try:
        with LOCK.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(update(check_only), flush=True)
        return 0
    except Exception as exc:
        message = "a backup or update is already running" if isinstance(exc, BlockingIOError) else str(exc)
        print(f"update failed: {message}", file=sys.stderr, flush=True)
        if not check_only:
            try:
                notify(message[:500])
            except Exception as error:
                print(f"could not send the alert ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
