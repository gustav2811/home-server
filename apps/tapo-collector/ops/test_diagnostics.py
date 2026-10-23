from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from diagnostics import DiagnosticsHandler, load_snapshot, validate_snapshot
from http.server import ThreadingHTTPServer


NOW = datetime(2026, 10, 23, 5, 30, tzinfo=timezone.utc)


def snapshot(generated_at: str = "2026-10-23T05:30:00Z") -> dict:
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "collector": {
            "version": "1.2.3",
            "last_internal_tick": "2026-10-23T05:29:00Z",
            "latest_durable_observation_at": "2026-10-23T05:29:00Z",
            "last_cloud_acknowledgement_at": "2026-10-23T05:29:01Z",
        },
        "delivery": {"pending_batches": 0, "quarantined_batches": 0, "oldest_pending_age_seconds": 0},
        "storage": {"spool_bytes": 1234, "spool_utilization": 0.01, "disk_free_bytes": 123456789},
        "host_checks": {"time_sync": "synchronized", "offdevice_backup": "verified", "offdevice_backup_age_seconds": 3600},
    }


def test_validation_is_strict_and_rejects_future_and_extra_fields():
    assert validate_snapshot(snapshot(), NOW) is not None
    extra = snapshot()
    extra["secret"] = "no"
    assert validate_snapshot(extra, NOW) is None
    assert validate_snapshot(snapshot("2026-10-23T05:30:31Z"), NOW) is None
    assert validate_snapshot(snapshot("2026-10-23T05:33:00Z"), NOW) is None


def test_load_snapshot_marks_stale_and_rejects_missing_or_malformed(tmp_path: Path):
    path = tmp_path / "status.json"
    path.write_text(json.dumps(snapshot("2026-10-23T05:25:00Z")), encoding="utf-8")
    body, status = load_snapshot(path, NOW)
    assert status == 200 and json.loads(body)["freshness"] == "stale"
    missing, missing_status = load_snapshot(tmp_path / "none", NOW)
    assert missing_status == 503 and missing == b'{"error":"snapshot_unavailable"}'
    path.write_text("{}", encoding="utf-8")
    invalid, invalid_status = load_snapshot(path, NOW)
    assert invalid_status == 503 and invalid == b'{"error":"snapshot_invalid"}'


def test_http_contract_and_headers(tmp_path: Path):
    path = tmp_path / "status.json"
    path.write_text(json.dumps(snapshot()), encoding="utf-8")
    handler = type("TestDiagnosticsHandler", (DiagnosticsHandler,), {"snapshot_path": path})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base + "/healthz") as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert "Server" not in response.headers or response.headers["Server"] == ""
        with urlopen(base + "/v1/status") as response:
            assert response.status == 200
            assert json.load(response)["schema_version"] == 1
        for header in ({"Content-Length": "1"}, {"Transfer-Encoding": "chunked"}):
            with pytest.raises(HTTPError) as body_request:
                urlopen(Request(base + "/healthz", headers=header, method="GET"))
            assert body_request.value.code == 400
        with pytest.raises(HTTPError) as missing:
            urlopen(base + "/other")
        assert missing.value.code == 404
        with pytest.raises(HTTPError) as method:
            urlopen(Request(base + "/healthz", method="POST"))
        assert method.value.code == 405
        with pytest.raises(HTTPError) as unknown_method:
            urlopen(Request(base + "/healthz", method="BREW"))
        assert unknown_method.value.code == 405
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_systemd_observer_is_unprivileged_and_isolated():
    unit = (Path(__file__).parent / "home-collector-diagnostics.service").read_text(encoding="utf-8")
    assert "User=home-collector-diagnostics" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "NoNewPrivileges=yes" in unit
    assert "Docker" not in unit
    assert "/run/docker.sock" in unit
    assert "/var/lib/docker" in unit
    assert "/data" in unit
    assert "/etc/home-collector" in unit


def test_invalid_snapshots_remain_fixed_errors(tmp_path):
    path = tmp_path / 'status.json'
    invalid = []
    for key, value in [('schema_version', True), ('collector', []), ('secret', 'private')]:
        candidate = snapshot()
        candidate[key] = value
        invalid.append(json.dumps(candidate))
    invalid += ['[' * 2000 + ']' * 2000, 'x' * 16385, '{"schema_version":NaN}']
    for value in invalid:
        path.write_text(value)
        body, status = load_snapshot(path, NOW)
        assert status == 503
        assert len(body) < 100
        assert b'private' not in body


def test_unknown_and_nullable_status_and_freshness_boundary(tmp_path):
    data = snapshot('2026-10-23T05:27:00Z')
    data['collector']['last_internal_tick'] = None
    data['host_checks'] = {'time_sync': 'unknown', 'offdevice_backup': 'unknown', 'offdevice_backup_age_seconds': None}
    data['storage']['spool_utilization'] = None
    path = tmp_path / 'status.json'
    path.write_text(json.dumps(data))
    body, status = load_snapshot(path, NOW)
    assert status == 200
    assert json.loads(body)['freshness'] == 'current'
    body, status = load_snapshot(path, NOW + timedelta(seconds=1))
    assert status == 200
    assert json.loads(body)['freshness'] == 'stale'
