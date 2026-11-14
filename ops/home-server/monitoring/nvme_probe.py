#!/usr/bin/env python3
"""Read SMART health for the one NVMe controller backing host / only."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable

CONTROLLER = re.compile(r"^/dev/nvme([0-9]+)$")
# Each reboot adds one harmless "Invalid Field in Command" entry (13,565 -> 13,566 on
# 9 November, -> 13,567 on 14 November). Alert on a burst, not on single entries.
ERROR_LOG_SLACK = 20
BASELINE_KEYS = {"media_errors", "num_err_log_entries", "unsafe_shutdowns"}
SMART_FIELDS = (
    "critical_warning",
    "available_spare",
    "available_spare_threshold",
    "percentage_used",
    "media_errors",
    "num_err_log_entries",
    "unsafe_shutdowns",
)


def failure(code: str) -> dict[str, Any]:
    return {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": [code]}


def controller_from_sysfs(root_source: str, stat_fn: Callable[[str], os.stat_result] = os.stat, sysfs_root: Path = Path("/sys/dev/block")) -> str:
    """Resolve the controller under root's backing block-device sysfs path."""
    try:
        info = stat_fn(root_source)
    except OSError as exc:
        raise ValueError("root_block_source_unavailable") from exc
    if not stat.S_ISBLK(info.st_mode):
        raise ValueError("root_block_source_not_a_device")
    link = sysfs_root / f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    try:
        resolved = link.resolve(strict=True)
    except OSError as exc:
        raise ValueError("root_block_sysfs_unavailable") from exc
    controllers = {part for part in resolved.parts if re.fullmatch(r"nvme[0-9]+", part)}
    if len(controllers) != 1:
        raise ValueError("root_nvme_controller_ambiguous")
    return f"/dev/{controllers.pop()}"


def validate_baseline(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or set(value) != BASELINE_KEYS:
        raise ValueError("nvme_baseline_invalid")
    baseline: dict[str, int] = {}
    for key in BASELINE_KEYS:
        field = value[key]
        if type(field) is not int or field < 0:
            raise ValueError("nvme_baseline_invalid")
        baseline[key] = field
    return baseline


def parse_smartctl(payload: Any, baseline: dict[str, int]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["nvme_smart_data_invalid"]}
    log = payload.get("nvme_smart_health_information_log")
    if not isinstance(log, dict) or any(type(log.get(field)) is not int or log[field] < 0 for field in SMART_FIELDS):
        return {"checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ok": False, "failure_codes": ["nvme_smart_data_invalid"]}
    failures: set[str] = set()
    smart_status = payload.get("smart_status")
    if not isinstance(smart_status, dict) or smart_status.get("passed") is not True:
        failures.add("nvme_smart_health_failed")
    if log["critical_warning"] != 0:
        failures.add("nvme_critical_warning")
    if log["available_spare"] <= log["available_spare_threshold"]:
        failures.add("nvme_available_spare_low")
    if log["media_errors"] > baseline["media_errors"]:
        failures.add("nvme_media_errors_increased")
    if log["num_err_log_entries"] > baseline["num_err_log_entries"] + ERROR_LOG_SLACK:
        failures.add("nvme_error_log_entries_increased")
    if log["unsafe_shutdowns"] > baseline["unsafe_shutdowns"]:
        failures.add("nvme_unsafe_shutdowns_increased")
    return {
        "checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "ok": not failures,
        "failure_codes": sorted(failures),
    }


def write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(temp_name)
    try:
        os.fchmod(fd, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(state, target, separators=(",", ":"), sort_keys=True)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def run(device: str, baseline_path: Path, output_path: Path, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> int:
    match = CONTROLLER.fullmatch(device)
    if not match:
        write_state(output_path, failure("nvme_device_invalid"))
        return 1
    try:
        root = runner(["/usr/bin/findmnt", "--noheadings", "--output=SOURCE", "--target", "/"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        write_state(output_path, failure("root_mount_source_unavailable"))
        return 1
    if root.returncode != 0 or not root.stdout.strip():
        write_state(output_path, failure("root_mount_source_unavailable"))
        return 1
    try:
        actual_device = controller_from_sysfs(root.stdout.strip())
        if actual_device != device:
            raise ValueError("nvme_device_not_root_controller")
        baseline = validate_baseline(json.loads(baseline_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        code = str(exc) if str(exc) in {"nvme_device_not_root_controller", "nvme_baseline_invalid", "root_nvme_controller_ambiguous"} else "nvme_preflight_failed"
        write_state(output_path, failure(code))
        return 1
    try:
        result = runner(["/usr/sbin/smartctl", "--json", "--all", device], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        write_state(output_path, failure("nvme_smart_query_failed"))
        return 1
    try:
        payload = json.loads(result.stdout)
    except (ValueError, TypeError):
        write_state(output_path, failure("nvme_smart_query_failed"))
        return 1
    state = parse_smartctl(payload, baseline)
    write_state(output_path, state)
    return 0 if state["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="home-server-nvme-probe")
    parser.add_argument("--device", required=True)
    parser.add_argument("--baseline", default="/etc/home-server-monitoring/nvme-baseline.json")
    parser.add_argument("--output", default="/run/home-server-monitoring/nvme-health.json")
    args = parser.parse_args(argv)
    return run(args.device, Path(args.baseline), Path(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
