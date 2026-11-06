#!/usr/bin/env python3
"""Summarize recent kernel NVMe errors for the explicitly configured controller."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable

CONTROLLER = re.compile(r"^nvme[0-9]+$")
ROOT_SOURCE = re.compile(r"^/dev/(nvme[0-9]+)n[0-9]+(?:p[0-9]+)?$")
ERROR = re.compile(r"\b(?:I/O error|timeout|timed out|reset(?:ting)? controller|controller reset|critical medium error)\b", re.IGNORECASE)


def inspect_messages(controller: str, lines: str) -> dict[str, Any]:
    if not CONTROLLER.fullmatch(controller):
        return {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["kernel_device_invalid"]}
    matched = [line for line in lines.splitlines() if controller in line and ERROR.search(line)]
    return {
        "checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "ok": not matched,
        "failure_codes": [] if not matched else ["nvme_kernel_io_or_reset_error"],
    }


def root_controller(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sysfs_root: Path = Path("/sys/class/block"),
) -> str:
    """Resolve the one NVMe controller beneath the root filesystem source."""
    try:
        root = runner(
            ["/usr/bin/findmnt", "--noheadings", "--output=SOURCE", "--target", "/"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("root_mount_source_unavailable") from exc
    match = ROOT_SOURCE.fullmatch(root.stdout.strip()) if root.returncode == 0 else None
    if match is None:
        raise ValueError("root_mount_source_unavailable")
    # Resolve the partition's sysfs path rather than trusting only a device-name
    # prefix. This works within the unit's PrivateDevices sandbox because sysfs
    # remains read-only while host block devices are intentionally unavailable.
    resolved = (sysfs_root / root.stdout.strip().removeprefix("/dev/")).resolve()
    controllers = {part for part in resolved.parts if CONTROLLER.fullmatch(part)}
    if controllers != {match.group(1)}:
        raise ValueError("root_nvme_controller_ambiguous")
    return match.group(1)


def main(argv: list[str] | None = None, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> int:
    parser = argparse.ArgumentParser(prog="home-server-kernel-health")
    parser.add_argument("--controller", required=True)
    parser.add_argument("--output", default="/run/home-server-monitoring/kernel-health.json")
    args = parser.parse_args(argv)
    if not CONTROLLER.fullmatch(args.controller):
        result = {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["kernel_device_invalid"]}
    else:
        try:
            if root_controller(runner) != args.controller:
                raise ValueError("kernel_device_not_root_controller")
        except ValueError as exc:
            result = {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": [str(exc)]}
        else:
            command = ["/usr/bin/journalctl", "--dmesg", "--boot", "--since=10 minutes ago", "--grep", args.controller, "--output=cat", "--no-pager", "--quiet"]
            try:
                scan = runner(command, capture_output=True, text=True, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                scan = None
            if scan is None or scan.returncode not in (0, 1):
                result = {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["kernel_journal_unavailable"]}
            else:
                result = inspect_messages(args.controller, scan.stdout)
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(result, separators=(",", ":")) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o640)
    tmp.replace(path)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
