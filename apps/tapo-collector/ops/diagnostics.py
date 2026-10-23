#!/usr/bin/env python3
"""Small, read-only HTTP observer for the collector's generated snapshot."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_RESPONSE_BYTES = 16 * 1024
FRESH_FOR = timedelta(seconds=180)
FUTURE_TOLERANCE = timedelta(seconds=30)
ERROR_MISSING = b'{"error":"snapshot_unavailable"}'
ERROR_INVALID = b'{"error":"snapshot_invalid"}'
ERROR_TOO_LARGE = b'{"error":"snapshot_too_large"}'


def _keys(value: Any, expected: set[str]) -> bool:
    return isinstance(value, dict) and set(value) == expected


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def validate_snapshot(snapshot: Any, now: datetime | None = None) -> dict[str, Any] | None:
    """Validate the complete v1 allowlist and return a detached JSON value."""
    top = {"schema_version", "generated_at", "collector", "delivery", "storage", "host_checks"}
    collector = {"version", "last_internal_tick", "latest_durable_observation_at", "last_cloud_acknowledgement_at"}
    delivery = {"pending_batches", "quarantined_batches", "oldest_pending_age_seconds"}
    storage = {"spool_bytes", "spool_utilization", "disk_free_bytes"}
    checks = {"time_sync", "offdevice_backup", "offdevice_backup_age_seconds"}
    if not _keys(snapshot, top) or type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != 1:
        return None
    generated = _timestamp(snapshot["generated_at"])
    if generated is None:
        return None
    now = now or datetime.now(timezone.utc)
    if generated > now + FUTURE_TOLERANCE:
        return None
    if not _keys(snapshot["collector"], collector) or not _keys(snapshot["delivery"], delivery):
        return None
    if not _keys(snapshot["storage"], storage) or not _keys(snapshot["host_checks"], checks):
        return None
    c = snapshot["collector"]
    if not isinstance(c["version"], str) or len(c["version"]) > 128:
        return None
    if c["last_internal_tick"] is not None and _timestamp(c["last_internal_tick"]) is None:
        return None
    for field in ("latest_durable_observation_at", "last_cloud_acknowledgement_at"):
        if c[field] is not None and _timestamp(c[field]) is None:
            return None
    d = snapshot["delivery"]
    s = snapshot["storage"]
    h = snapshot["host_checks"]
    for field in ("pending_batches", "quarantined_batches", "oldest_pending_age_seconds", "spool_bytes", "disk_free_bytes"):
        value = (d if field in d else s)[field]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
    age = h["offdevice_backup_age_seconds"]
    if age is not None and (not isinstance(age, int) or isinstance(age, bool) or age < 0):
        return None
    utilization = s["spool_utilization"]
    if utilization is not None and (not isinstance(utilization, (int, float)) or isinstance(utilization, bool) or not math.isfinite(utilization) or not 0 <= utilization <= 1_000_000):
        return None
    if not isinstance(h["time_sync"], str) or h["time_sync"] not in {"synchronized", "unsynchronized", "unknown"} or not isinstance(h["offdevice_backup"], str) or h["offdevice_backup"] not in {"verified", "failed", "unknown"}:
        return None
    version = c["version"]
    if not isinstance(version, str) or len(version) > 128 or (version != "unknown" and not re.fullmatch(r"(?:ghcr\.io/[a-zA-Z0-9_./-]+@sha256:[0-9a-f]{64}|[0-9]+\.[0-9]+\.[0-9]+)", version)):
        return None
    return json.loads(json.dumps(snapshot, allow_nan=False))


def load_snapshot(path: Path, now: datetime | None = None) -> tuple[bytes, int]:
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_RESPONSE_BYTES + 1)
    except (FileNotFoundError, OSError):
        return ERROR_MISSING, HTTPStatus.SERVICE_UNAVAILABLE
    if len(raw) > MAX_RESPONSE_BYTES:
        return ERROR_TOO_LARGE, HTTPStatus.SERVICE_UNAVAILABLE
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ERROR_INVALID, HTTPStatus.SERVICE_UNAVAILABLE
    try:
        checked = validate_snapshot(snapshot, now)
    except (TypeError, ValueError, OverflowError):
        checked = None
    if checked is None:
        return ERROR_INVALID, HTTPStatus.SERVICE_UNAVAILABLE
    generated = _timestamp(checked["generated_at"])
    assert generated is not None
    current = (now or datetime.now(timezone.utc)) - generated <= FRESH_FOR
    checked["freshness"] = "current" if current else "stale"
    body = json.dumps(checked, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(body) > MAX_RESPONSE_BYTES:
        return ERROR_TOO_LARGE, HTTPStatus.SERVICE_UNAVAILABLE
    return body, HTTPStatus.OK


class DiagnosticsHandler(BaseHTTPRequestHandler):
    snapshot_path: Path
    server_version = ""
    sys_version = ""

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _send(self, status: int, body: bytes) -> None:
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # Unknown methods are also non-GET requests and must not receive the
        # BaseHTTPRequestHandler's HTML error page or 501 status.
        if code == HTTPStatus.NOT_IMPLEMENTED:
            code = HTTPStatus.METHOD_NOT_ALLOWED
        bodies = {
            HTTPStatus.NOT_FOUND: b'{"error":"not_found"}',
            HTTPStatus.METHOD_NOT_ALLOWED: b'{"error":"method_not_allowed"}',
        }
        self._send(code, bodies.get(code, b'{"error":"request_rejected"}'))

    def do_GET(self) -> None:  # noqa: N802
        if "Content-Length" in self.headers or "Transfer-Encoding" in self.headers:
            self._send(HTTPStatus.BAD_REQUEST, b'{"error":"request_rejected"}')
            return
        if self.path == "/healthz":
            self._send(HTTPStatus.OK, b'{"status":"ok"}')
        elif self.path == "/v1/status":
            body, status = load_snapshot(self.snapshot_path)
            self._send(status, body)
        else:
            self._send(HTTPStatus.NOT_FOUND, b'{"error":"not_found"}')

    def _method_not_allowed(self) -> None:
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, b'{"error":"method_not_allowed"}')

    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_HEAD = _method_not_allowed


def serve(snapshot_path: Path, host: str, port: int) -> None:
    handler = type("BoundDiagnosticsHandler", (DiagnosticsHandler,), {"snapshot_path": snapshot_path})
    server = ThreadingHTTPServer((host, port), handler)
    server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(prog="home-collector-diagnostics")
    parser.add_argument("--snapshot-path", default="/run/home-collector/diagnostics/status.json")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    serve(Path(args.snapshot_path), args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
