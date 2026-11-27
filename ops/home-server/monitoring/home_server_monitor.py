#!/usr/bin/env python3
"""Read-only local health checks and Healthchecks.io reporting."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_STATUS_BYTES = 16 * 1024
MAX_HA_RESPONSE_BYTES = 16 * 1024
FUTURE_TOLERANCE = timedelta(seconds=30)
GIB = 1024**3
MAINTENANCE_MONITOR = "home-server-maintenance"
MONITORS = (
    "home-server-applications",
    "home-server-data-freshness",
    "home-server-backups",
    "home-server-storage",
    MAINTENANCE_MONITOR,
)
HEARTBEAT_MONITOR = "home-server-heartbeat"
SAFE_FAILURE_CODE = re.compile(r"^[a-z0-9_]{1,64}$")
HEALTHCHECKS_HOST = "hc-ping.com"
MAX_HEALTHCHECKS_CREDENTIAL_BYTES = 4096
# The home link slows to multi-second TCP connects while qBittorrent saturates it.
# Each attempt gets room for that, and one fresh connection retries network errors.
HEALTHCHECKS_TIMEOUT_SECONDS = 15
HEALTHCHECKS_ATTEMPTS = 2


class CheckFailure(Exception):
    """A sanitized health failure code safe to show in a service result."""

    def __init__(self, code: str) -> None:
        if not SAFE_FAILURE_CODE.fullmatch(code):
            raise ValueError("invalid health failure code")
        super().__init__(code)
        self.code = code


def int_setting(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    try:
        value = default if raw is None else int(raw)
    except ValueError as exc:
        raise CheckFailure("monitor_configuration_invalid") from exc
    if value < minimum:
        raise CheckFailure("monitor_configuration_invalid")
    return value


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: Any, now: datetime | None = None) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise CheckFailure("collector_timestamp_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CheckFailure("collector_timestamp_invalid") from exc
    if parsed.tzinfo is None:
        raise CheckFailure("collector_timestamp_invalid")
    parsed = parsed.astimezone(timezone.utc)
    current = now or now_utc()
    if parsed > current + FUTURE_TOLERANCE:
        raise CheckFailure("collector_timestamp_in_future")
    return parsed


def age_seconds(value: Any, now: datetime | None = None) -> float:
    return max(0.0, ((now or now_utc()) - parse_timestamp(value, now)).total_seconds())


def validate_collector_status(payload: Any, now: datetime | None = None) -> dict[str, Any]:
    """Accept only the diagnostics v1 fields used by C2."""
    required = {"schema_version", "generated_at", "freshness", "collector", "delivery", "storage", "host_checks"}
    collector_keys = {"version", "last_internal_tick", "latest_durable_observation_at", "last_cloud_acknowledgement_at"}
    delivery_keys = {"pending_batches", "quarantined_batches", "oldest_pending_age_seconds"}
    storage_keys = {"spool_bytes", "spool_utilization", "disk_free_bytes"}
    host_check_keys = {"time_sync", "offdevice_backup", "offdevice_backup_age_seconds"}
    if not isinstance(payload, dict) or set(payload) != required:
        raise CheckFailure("collector_status_schema_invalid")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise CheckFailure("collector_status_schema_invalid")
    if payload["freshness"] != "current":
        raise CheckFailure("collector_snapshot_stale")
    for key, expected in (
        ("collector", collector_keys),
        ("delivery", delivery_keys),
        ("storage", storage_keys),
        ("host_checks", host_check_keys),
    ):
        if not isinstance(payload[key], dict) or set(payload[key]) != expected:
            raise CheckFailure("collector_status_schema_invalid")
    generated_age = age_seconds(payload["generated_at"], now)
    if generated_age > int_setting("COLLECTOR_TICK_MAX_AGE_SECONDS", 180):
        raise CheckFailure("collector_snapshot_stale")
    for key in ("last_internal_tick", "latest_durable_observation_at", "last_cloud_acknowledgement_at"):
        value = payload["collector"][key]
        if value is not None:
            parse_timestamp(value, now)
    backup_age = payload["host_checks"]["offdevice_backup_age_seconds"]
    if backup_age is not None and (type(backup_age) is not int or backup_age < 0):
        raise CheckFailure("collector_status_schema_invalid")
    backup_state = payload["host_checks"]["offdevice_backup"]
    if not isinstance(backup_state, str) or backup_state not in {"verified", "failed", "unknown"}:
        raise CheckFailure("collector_status_schema_invalid")
    return payload


def check_collector_data(payload: dict[str, Any], now: datetime | None = None) -> list[str]:
    failures: list[str] = []
    fields = (
        ("last_internal_tick", int_setting("COLLECTOR_TICK_MAX_AGE_SECONDS", 180), "collector_tick_stale"),
        ("latest_durable_observation_at", int_setting("COLLECTOR_OBSERVATION_MAX_AGE_SECONDS", 600), "collector_observation_stale"),
        ("last_cloud_acknowledgement_at", int_setting("COLLECTOR_ACK_MAX_AGE_SECONDS", 900), "collector_acknowledgement_stale"),
    )
    for field, threshold, failure in fields:
        timestamp = payload["collector"][field]
        if timestamp is None or age_seconds(timestamp, now) > threshold:
            failures.append(failure)
    return failures


def check_collector_backup(payload: dict[str, Any]) -> list[str]:
    host_checks = payload["host_checks"]
    if host_checks["offdevice_backup"] != "verified":
        return ["collector_backup_not_verified"]
    age = host_checks["offdevice_backup_age_seconds"]
    if age is None or age > int_setting("BACKUP_MAX_AGE_SECONDS", 108000):
        return ["collector_backup_stale"]
    return []


def local_get(port: int, path: str, limit: int, timeout: float = 3.0) -> tuple[int, bytes]:
    """GET a fixed loopback endpoint and read at most limit + 1 bytes."""
    if not 1 <= port <= 65535 or not path.startswith("/") or "\r" in path or "\n" in path:
        raise CheckFailure("monitor_configuration_invalid")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        response = connection.getresponse()
        body = response.read(limit + 1)
        if len(body) > limit:
            raise CheckFailure("local_response_too_large")
        return response.status, body
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        raise CheckFailure("local_service_unavailable") from exc
    finally:
        connection.close()


def fetch_collector_status(now: datetime | None = None) -> dict[str, Any]:
    status, body = local_get(int_setting("COLLECTOR_PORT", 8765), "/v1/status", MAX_STATUS_BYTES)
    if status != 200:
        raise CheckFailure("collector_status_unavailable")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise CheckFailure("collector_status_invalid") from exc
    return validate_collector_status(payload, now)


def collector_process_check() -> list[str]:
    try:
        status, body = local_get(int_setting("COLLECTOR_PORT", 8765), "/healthz", 1024)
    except CheckFailure:
        return ["collector_process_unavailable"]
    if status != 200 or body != b'{"status":"ok"}':
        return ["collector_process_unavailable"]
    return []


BACKUP_UNITS = (
    "homeassistant-backup.service",
    "home-collector-backup.service",
    "home-server-wd-backup.service",
)


def systemd_properties(unit: str, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> dict[str, str]:
    if unit not in BACKUP_UNITS:
        raise CheckFailure("monitor_configuration_invalid")
    try:
        result = runner(
            ["/usr/bin/systemctl", "show", unit, "--property=ActiveState", "--property=ActiveEnterTimestamp", "--property=Result", "--property=ExecMainStatus", "--property=ExecMainExitTimestamp"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailure("homeassistant_backup_status_unavailable") from exc
    if result.returncode != 0:
        raise CheckFailure("homeassistant_backup_status_unavailable")
    values: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value
    return values


def parse_systemd_timestamp(value: str, timezone_name: str | None = None) -> datetime:
    match = re.fullmatch(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?: [A-Z0-9+_-]+)?", value.strip())
    if not match:
        raise CheckFailure("homeassistant_backup_timestamp_invalid")
    try:
        zone = ZoneInfo(timezone_name or os.environ.get("MONITOR_TIMEZONE", "Africa/Johannesburg"))
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone).astimezone(timezone.utc)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise CheckFailure("homeassistant_backup_timestamp_invalid") from exc


def homeassistant_backup_check(
    now: datetime | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    verification_dir: Path = Path("/var/lib/homeassistant-backup"),
) -> list[str]:
    try:
        values = systemd_properties("homeassistant-backup.service", runner)
    except CheckFailure as exc:
        return [exc.code]
    current = now or now_utc()
    if values.get("ActiveState") == "active":
        try:
            active_age = age_seconds(parse_systemd_timestamp(values.get("ActiveEnterTimestamp", "")), current)
        except CheckFailure as exc:
            return [exc.code]
        if active_age > int_setting("HOMEASSISTANT_BACKUP_MAX_RUNTIME_SECONDS", 1200):
            return ["homeassistant_backup_running_too_long"]
        # The existing backup briefly stops Home Assistant, then waits for its
        # HTTP endpoint before declaring success. Suppress availability only
        # while that exact systemd service is active.
        return []
    if values.get("Result") != "success" or values.get("ExecMainStatus") != "0":
        return ["homeassistant_backup_not_successful"]
    if verification_dir.exists():
        try:
            recorded = (verification_dir / "verified-at").read_text(encoding="ascii").strip()
            completed_at = datetime.strptime(recorded, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (OSError, ValueError):
            return ["homeassistant_backup_verification_missing_or_invalid"]
    else:
        # Retain the current-boot evidence until the new backup writer runs.
        try:
            completed_at = parse_systemd_timestamp(values.get("ExecMainExitTimestamp", ""))
        except CheckFailure as exc:
            return [exc.code]
    if completed_at > current:
        return ["homeassistant_backup_timestamp_invalid"]
    if (current - completed_at).total_seconds() > int_setting("BACKUP_MAX_AGE_SECONDS", 108000):
        return ["homeassistant_backup_stale"]
    return []


def homeassistant_check(backup_active: bool) -> list[str]:
    if backup_active:
        return []
    try:
        status, _ = local_get(int_setting("HOMEASSISTANT_PORT", 8123), "/", MAX_HA_RESPONSE_BYTES)
    except CheckFailure:
        return ["homeassistant_unavailable"]
    if status != 200:
        return ["homeassistant_unavailable"]
    return []


def media_application_checks() -> list[str]:
    failures = []
    for name, port, path in (
        ("jellyfin", 8096, "/health"),
        ("sonarr", 8989, "/ping"),
        ("radarr", 7878, "/ping"),
        ("immich", 2283, "/api/server/ping"),
        ("sabnzbd", 8085, "/api?mode=version&output=json"),
        ("bookkeep", 8086, "/health"),
        ("ebooks", 8083, "/health"),
    ):
        try:
            status, _ = local_get(port, path, 1024)
        except CheckFailure:
            status = None
        if status != 200:
            failures.append(f"{name}_unavailable")
    return failures


def root_free_space_failure(statvfs: Any, min_free_percent: int | None = None, min_free_bytes: int | None = None) -> bool:
    total = int(statvfs.f_blocks) * int(statvfs.f_frsize)
    available = int(statvfs.f_bavail) * int(statvfs.f_frsize)
    if total <= 0 or available < 0:
        raise CheckFailure("root_filesystem_stats_invalid")
    percent = (available * 100.0) / total
    min_percent = min_free_percent if min_free_percent is not None else int_setting("ROOT_MIN_FREE_PERCENT", 15, minimum=0)
    threshold_bytes = min_free_bytes if min_free_bytes is not None else int_setting("ROOT_MIN_FREE_BYTES", 20 * GIB, minimum=0)
    return percent < min_percent or available < threshold_bytes


def read_probe_state(path: Path, max_age_seconds: int, now: datetime | None = None) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return ["host_health_probe_unavailable"]
    if len(raw) > 4096:
        return ["host_health_probe_invalid"]
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ["host_health_probe_invalid"]
    if not isinstance(value, dict) or set(value) != {"checked_at", "ok", "failure_codes"}:
        return ["host_health_probe_invalid"]
    try:
        age = age_seconds(value["checked_at"], now)
    except CheckFailure:
        return ["host_health_probe_invalid"]
    if age > max_age_seconds:
        return ["host_health_probe_stale"]
    if type(value["ok"]) is not bool or not isinstance(value["failure_codes"], list):
        return ["host_health_probe_invalid"]
    if any(not isinstance(code, str) or not SAFE_FAILURE_CODE.fullmatch(code) for code in value["failure_codes"]):
        return ["host_health_probe_invalid"]
    return [] if value["ok"] and not value["failure_codes"] else list(value["failure_codes"] or ["host_health_probe_failed"])


def perform_health_checks(now: datetime | None = None, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run, statvfs: Callable[[str], Any] = os.statvfs, probe_dir: Path = Path("/run/home-server-monitoring"), maintenance_path: Path | None = None) -> dict[str, list[str]]:
    """Collect bounded checks without invoking Docker or reading any disk device."""
    try:
        backup_state = systemd_properties("homeassistant-backup.service", runner)
    except CheckFailure:
        backup_state = {}
    backup_active = backup_state.get("ActiveState") == "active"
    applications = collector_process_check() + homeassistant_check(backup_active)
    data_failures: list[str] = []
    backup_failures: list[str] = []
    try:
        payload = fetch_collector_status(now)
        data_failures.extend(check_collector_data(payload, now))
        backup_failures.extend(check_collector_backup(payload))
    except CheckFailure as exc:
        data_failures.append(exc.code)
        backup_failures.append("collector_backup_status_unavailable")
    backup_failures.extend(homeassistant_backup_check(now, runner))
    storage_failures: list[str] = []
    try:
        if root_free_space_failure(statvfs("/")):
            storage_failures.append("root_filesystem_free_space_low")
    except (OSError, CheckFailure):
        storage_failures.append("root_filesystem_stats_unavailable")
    storage_failures.extend(read_probe_state(probe_dir / "nvme-health.json", int_setting("NVME_STATUS_MAX_AGE_SECONDS", 900), now))
    storage_failures.extend(read_probe_state(probe_dir / "kernel-health.json", int_setting("KERNEL_STATUS_MAX_AGE_SECONDS", 900), now))
    return {
        "home-server-applications": sorted(set(applications)),
        "home-server-data-freshness": sorted(set(data_failures)),
        "home-server-backups": sorted(set(backup_failures)),
        "home-server-storage": sorted(set(storage_failures)),
        MAINTENANCE_MONITOR: maintenance_state_failures(maintenance_path, now),
    }


def _read_healthchecks_credential(env_name: str = "HEALTHCHECKS_HEARTBEAT_URL_FILE") -> bytes:
    try:
        path = Path(os.environ.get(env_name, ""))
        value = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise CheckFailure("healthchecks_credential_unavailable") from exc
    if not value or len(value) > MAX_HEALTHCHECKS_CREDENTIAL_BYTES:
        raise CheckFailure("healthchecks_credential_invalid")
    return value


def validate_healthchecks_url(value: Any) -> str:
    """Accept only a direct HTTPS ping URL without leaking it in errors."""
    if not isinstance(value, str) or not value or len(value) > 1024 or value != value.strip():
        raise CheckFailure("healthchecks_credential_invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (ValueError, UnicodeError) as exc:
        raise CheckFailure("healthchecks_credential_invalid") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != HEALTHCHECKS_HOST
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and port != 443)
        or not parsed.path.startswith("/")
        or parsed.path == "/"
        or not re.fullmatch(r"/[A-Za-z0-9_/-]{1,512}", parsed.path)
    ):
        raise CheckFailure("healthchecks_credential_invalid")
    return value


def load_healthchecks_url(slug: str) -> str:
    """Construct a secret URL from the service credential and a public slug."""
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9_-]{1,100}", slug):
        raise CheckFailure("healthchecks_slug_invalid")
    raw = _read_healthchecks_credential("HEALTHCHECKS_PING_KEY_FILE")
    try:
        key = raw.decode("ascii").rstrip("\n")
    except UnicodeDecodeError as exc:
        raise CheckFailure("healthchecks_credential_invalid") from exc
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", key):
        raise CheckFailure("healthchecks_credential_invalid")
    return validate_healthchecks_url(f"https://{HEALTHCHECKS_HOST}/{key}/{slug}")


def load_healthchecks_url_from_file(env_name: str = "HEALTHCHECKS_HEARTBEAT_URL_FILE") -> str:
    """Read and validate a complete private Healthchecks URL from a systemd credential."""
    raw = _read_healthchecks_credential(env_name)
    try:
        value = raw.decode("ascii").rstrip("\n")
    except UnicodeDecodeError as exc:
        raise CheckFailure("healthchecks_credential_invalid") from exc
    return validate_healthchecks_url(value)


def load_healthchecks_heartbeat_url() -> str:
    return load_healthchecks_url(HEARTBEAT_MONITOR)


def send_healthchecks_heartbeat(url: str, connection_factory: Callable[..., Any] = http.client.HTTPSConnection, failure_codes: list[str] | None = None) -> None:
    """Send one bounded ping without exposing its URL; retry network errors on a fresh connection."""
    endpoint = validate_healthchecks_url(url)
    parsed = urlsplit(endpoint)
    last_error: Exception | None = None
    for _ in range(HEALTHCHECKS_ATTEMPTS):
        connection = None
        try:
            connection = connection_factory(parsed.hostname, port=443, timeout=HEALTHCHECKS_TIMEOUT_SECONDS)
            connection.request(
                "POST",
                parsed.path + ("/fail" if failure_codes is not None else ""),
                body=("\n".join(failure_codes).encode("ascii") if failure_codes is not None else None),
                headers={"Accept": "text/plain", "Connection": "close"},
            )
            response = connection.getresponse()
            response_body = response.read(3)
        except Exception as exc:
            last_error = exc
            continue
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if response.status != 200 or response_body != b"OK":
            raise CheckFailure("healthchecks_ping_rejected")
        return
    raise CheckFailure("healthchecks_ping_failed") from last_error


def report_health_signal(slug: str, failures: list[str], state_dir: Path, url: Callable[[], str]) -> bool:
    """Persist consecutive failures before reporting; reset only after an accepted success."""
    if slug not in MONITORS:
        raise CheckFailure("healthchecks_signal_invalid")
    path = state_dir / f"{slug}.failures"
    try:
        try:
            count = path.read_text(encoding="ascii")
        except FileNotFoundError:
            count = "0"
        if count not in {"0", "1", "2", "3"}:
            raise CheckFailure("healthchecks_state_invalid")
        if failures:
            safe = sorted({code for code in failures if isinstance(code, str) and SAFE_FAILURE_CODE.fullmatch(code)})
            if len(safe) != len(set(failures)):
                safe.append("health_failure_code_invalid")
            next_count = min(int(count) + 1, 2) if count != "3" else 3
            temp = path.with_suffix(f".tmp-{os.getpid()}")
            try:
                temp.write_text(str(next_count), encoding="ascii")
                temp.chmod(0o600)
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
            if next_count == 2:
                send_healthchecks_heartbeat(url(), failure_codes=safe)
                temp.write_text("3", encoding="ascii")
                temp.chmod(0o600)
                temp.replace(path)
            return False
        send_healthchecks_heartbeat(url())
        path.unlink(missing_ok=True)
        return True
    except (OSError, UnicodeError) as exc:
        raise CheckFailure("healthchecks_state_unavailable") from exc


def maintenance_state_path() -> Path:
    return Path(os.environ.get("STATE_DIRECTORY", "/var/lib/home-server-monitoring-c2")) / "maintenance-checkin.json"


def read_maintenance_state(path: Path, now: datetime | None = None) -> dict[str, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise CheckFailure("maintenance_checkin_missing") from exc
    except OSError as exc:
        raise CheckFailure("maintenance_state_unavailable") from exc
    if len(raw) > 4096:
        raise CheckFailure("maintenance_state_invalid")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise CheckFailure("maintenance_state_invalid") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"started_at", "status"}
        or not isinstance(value["status"], str)
        or value["status"] not in {"in_progress", "aborted"}
    ):
        raise CheckFailure("maintenance_state_invalid")
    try:
        started_at = parse_timestamp(value["started_at"], now)
    except CheckFailure as exc:
        raise CheckFailure("maintenance_state_invalid") from exc
    return {"started_at": started_at.isoformat(), "status": value["status"]}


def write_maintenance_state(path: Path, started_at: str, status: str) -> None:
    if not isinstance(status, str) or status not in {"in_progress", "aborted"}:
        raise CheckFailure("maintenance_state_invalid")
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    temp = path.with_suffix(f".tmp-{os.getpid()}")
    try:
        temp.write_text(json.dumps({"started_at": started_at, "status": status}, separators=(",", ":")), encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def maintenance_state_failures(path: Path | None = None, now: datetime | None = None) -> list[str]:
    state_path = path or maintenance_state_path()
    try:
        state = read_maintenance_state(state_path, now)
    except CheckFailure as exc:
        return [] if exc.code == "maintenance_checkin_missing" else [exc.code]
    if state["status"] == "aborted":
        return ["maintenance_aborted"]
    try:
        age = age_seconds(state["started_at"], now)
        max_runtime = int_setting("MAINTENANCE_MAX_RUNTIME_SECONDS", 21600)
    except CheckFailure as exc:
        return [exc.code]
    return ["maintenance_window_expired"] if age > max_runtime else []


def maintenance_start() -> int:
    path = maintenance_state_path()
    if path.exists():
        raise CheckFailure("maintenance_checkin_already_open")
    write_maintenance_state(path, now_utc().isoformat(), "in_progress")
    return 0


def maintenance_finish(check_success: bool) -> int:
    path = maintenance_state_path()
    state = read_maintenance_state(path)
    if not check_success:
        write_maintenance_state(path, state["started_at"], "aborted")
        return 0
    try:
        results = perform_health_checks()
    except Exception as exc:
        write_maintenance_state(path, state["started_at"], "aborted")
        raise CheckFailure("maintenance_post_checks_failed") from exc
    failures = sorted({code for slug, codes in results.items() if slug != MAINTENANCE_MONITOR for code in codes})
    if failures:
        write_maintenance_state(path, state["started_at"], "aborted")
        raise CheckFailure("maintenance_post_checks_failed")
    path.unlink(missing_ok=True)
    return 0


def maintenance_preflight(now: datetime | None = None) -> int:
    current = now or now_utc()
    local = current.astimezone(ZoneInfo("Africa/Johannesburg"))
    weekly_start = local.replace(hour=7, minute=0, second=0, microsecond=0)
    failures = set()
    for unit in BACKUP_UNITS:
        backup = systemd_properties(unit)
        if backup.get("ActiveState") != "inactive":
            failures.add(f"{unit}: backup_not_idle")
        if unit == "home-server-wd-backup.service" and local.weekday() == 6 and local >= weekly_start:
            # A timer with jitter can still be waiting when the window opens.
            # Require this Sunday's backup to finish before maintenance begins.
            try:
                completed = parse_systemd_timestamp(backup.get("ExecMainExitTimestamp", ""))
            except CheckFailure:
                completed = None
            if (
                backup.get("Result") != "success"
                or backup.get("ExecMainStatus") != "0"
                or completed is None
                or not weekly_start <= completed <= current
            ):
                failures.add("sunday_wd_backup_not_verified")
    if not Path("/var/lib/homeassistant-backup/verified-at").is_file():
        failures.add("homeassistant_backup_verification_missing_or_invalid")
    for slug, codes in perform_health_checks().items():
        failures.update(codes)
    for code in sorted(failures):
        print(code, file=sys.stderr)
    return int(bool(failures))


def maintenance_post_reboot(previous_boot_id: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", previous_boot_id):
        raise CheckFailure("maintenance_previous_boot_id_invalid")
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        boot_times = [
            int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        ]
        if len(boot_times) != 1 or boot_times[0] <= 0:
            raise ValueError("missing boot time")
        booted_at = datetime.fromtimestamp(boot_times[0], timezone.utc)
    except (OSError, ValueError, OverflowError, IndexError) as exc:
        raise CheckFailure("maintenance_current_boot_unavailable") from exc
    if boot_id == previous_boot_id:
        raise CheckFailure("maintenance_boot_id_unchanged")

    current = now_utc()
    collector = fetch_collector_status(current)["collector"]
    for field, failure in (
        ("latest_durable_observation_at", "maintenance_no_post_boot_observation"),
        ("last_cloud_acknowledgement_at", "maintenance_no_post_boot_acknowledgement"),
    ):
        timestamp = collector[field]
        if timestamp is None or not booted_at < parse_timestamp(timestamp, current) <= current:
            raise CheckFailure(failure)
    return maintenance_finish(True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["heartbeat"]:
        send_healthchecks_heartbeat(load_healthchecks_heartbeat_url())
        return 0
    if args == ["check"]:
        results = perform_health_checks()
        results["home-server-applications"].extend(media_application_checks())
        ok = True
        state_dir = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/home-server-monitoring-c2"))
        for slug in MONITORS:
            failures = results[slug]
            try:
                if not report_health_signal(slug, failures, state_dir, lambda: load_healthchecks_url(slug)):
                    ok = False
                    print(f"{slug}: health_check_failed", file=sys.stderr)
            except CheckFailure as exc:
                ok = False
                print(f"{slug}: {exc.code}", file=sys.stderr)
        return 0 if ok else 1
    if args == ["maintenance-start"]:
        return maintenance_start()
    if args == ["maintenance-preflight"]:
        return maintenance_preflight()
    if args == ["maintenance-complete"]:
        return maintenance_finish(True)
    if len(args) == 2 and args[0] == "maintenance-post-reboot":
        try:
            return maintenance_post_reboot(args[1])
        except CheckFailure:
            try:
                maintenance_finish(False)
            except CheckFailure as abort_error:
                print(abort_error.code, file=sys.stderr)
            raise
    if args == ["maintenance-abort"]:
        return maintenance_finish(False)
    print("usage: home_server_monitor.py {heartbeat|check|maintenance-preflight|maintenance-start|maintenance-complete|maintenance-abort|maintenance-post-reboot BOOT_ID}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CheckFailure as exc:
        print(exc.code, file=sys.stderr)
        raise SystemExit(1)
