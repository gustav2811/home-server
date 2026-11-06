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


def main(argv: list[str] | None = None, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> int:
    parser = argparse.ArgumentParser(prog="home-server-kernel-health")
    parser.add_argument("--controller", required=True)
    parser.add_argument("--output", default="/run/home-server-monitoring/kernel-health.json")
    args = parser.parse_args(argv)
    if not CONTROLLER.fullmatch(args.controller):
        result = {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["kernel_device_invalid"]}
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
