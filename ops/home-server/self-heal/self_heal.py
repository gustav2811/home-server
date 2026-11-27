#!/usr/bin/env python3
"""Bounded, deterministic self-healing for the home server (runs as root).

Every run: (1) restart the owning unit or container of anything Docker reports
unhealthy for several consecutive runs, capped per target per window; (2) free
disposable disk (dangling images, build cache, old journal) when the root
filesystem is nearly full. It never touches volumes, bind mounts, the collector
(own watchdog) or any user data.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path("/var/lib/home-server-self-heal/state.json")
UNHEALTHY_RUNS = 3          # consecutive 5-minute runs before acting
MAX_RESTARTS = 3            # per target per window
WINDOW_SECONDS = 6 * 3600
DISK_USED_PERCENT = 85
EXCLUDED_PROJECTS = {"home-collector"}
# Compose project -> systemd unit that supervises it. Others use docker restart.
UNITS = {
    "immich": "immich.service",
    "media-arr": "media-arr.service",
    "jellyfin": "jellyfin.service",
    "bookkeep": "bookkeep.service",
    "ebooks": "ebooks.service",
    "home-server-network": "home-server-network.service",
}


def plan(unhealthy: list[dict], state: dict, now: float) -> tuple[list[tuple[str, str]], dict]:
    """Return ([(kind, target)], new_state). kind is 'unit' or 'container'."""
    counts, history = {}, state.get("history", {})
    actions: list[tuple[str, str]] = []
    targets = {}
    for c in unhealthy:
        if c["project"] in EXCLUDED_PROJECTS:
            continue
        unit = UNITS.get(c["project"])
        targets[unit or c["name"]] = ("unit", unit) if unit else ("container", c["name"])
    for key, (kind, target) in targets.items():
        counts[key] = state.get("counts", {}).get(key, 0) + 1
        recent = [t for t in history.get(key, []) if now - t < WINDOW_SECONDS]
        history[key] = recent
        if counts[key] >= UNHEALTHY_RUNS and len(recent) < MAX_RESTARTS:
            actions.append((kind, target))
            history[key] = recent + [now]
            counts[key] = 0
    return actions, {"counts": counts, "history": history}


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def unhealthy_containers() -> list[dict]:
    out = run("docker", "ps", "--filter", "health=unhealthy", "--format",
              '{{.Names}}\t{{.Label "com.docker.compose.project"}}')
    rows = []
    for line in out.stdout.splitlines():
        name, _, project = line.partition("\t")
        rows.append({"name": name, "project": project})
    return rows


def free_disk() -> None:
    usage = shutil.disk_usage("/")
    if usage.used * 100 // usage.total < DISK_USED_PERCENT:
        return
    print("root filesystem above threshold; pruning disposable data", flush=True)
    run("docker", "image", "prune", "-f")
    run("docker", "builder", "prune", "-f")
    run("journalctl", "--vacuum-size=200M")


def main() -> int:
    if run("systemctl", "is-system-running").stdout.strip() in {"stopping", "starting"}:
        return 0
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    actions, new_state = plan(unhealthy_containers(), state, time.time())
    for kind, target in actions:
        print(f"restarting {kind} {target}", flush=True)
        run(*(("systemctl", "restart", target) if kind == "unit" else ("docker", "restart", target)))
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new_state))
    free_disk()
    return 0


if __name__ == "__main__":
    sys.exit(main())
