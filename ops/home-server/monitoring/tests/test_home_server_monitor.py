from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("home_server_monitor", ROOT / "home_server_monitor.py")
assert SPEC and SPEC.loader
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


def collector_status() -> dict:
    return {
        "schema_version": 1,
        "generated_at": "2026-11-06T11:59:30Z",
        "freshness": "current",
        "collector": {
            "version": "1.2.3",
            "last_internal_tick": "2026-11-06T11:59:00Z",
            "latest_durable_observation_at": "2026-11-06T11:58:00Z",
            "last_cloud_acknowledgement_at": "2026-11-06T11:57:00Z",
        },
        "delivery": {"pending_batches": 0, "quarantined_batches": 0, "oldest_pending_age_seconds": 0},
        "storage": {"spool_bytes": 1234, "spool_utilization": 0.01, "disk_free_bytes": 123456789},
        "host_checks": {"time_sync": "synchronized", "offdevice_backup": "verified", "offdevice_backup_age_seconds": 3600},
    }


class CollectorStatusTests(unittest.TestCase):
    def test_validates_actual_v1_status_fields(self) -> None:
        self.assertEqual(monitor.validate_collector_status(collector_status(), NOW)["schema_version"], 1)
        self.assertEqual(monitor.check_collector_data(collector_status(), NOW), [])
        self.assertEqual(monitor.check_collector_backup(collector_status()), [])

    def test_each_data_freshness_signal_has_its_own_failure_code(self) -> None:
        value = collector_status()
        value["collector"]["last_internal_tick"] = "2026-11-06T11:55:00Z"
        value["collector"]["latest_durable_observation_at"] = "2026-11-06T11:40:00Z"
        value["collector"]["last_cloud_acknowledgement_at"] = None
        self.assertEqual(
            monitor.check_collector_data(value, NOW),
            ["collector_tick_stale", "collector_observation_stale", "collector_acknowledgement_stale"],
        )

    def test_rejects_oversized_or_malformed_status_shapes(self) -> None:
        for candidate in ([], {**collector_status(), "new_field": "ignored"}, {**collector_status(), "collector": []}):
            with self.subTest(candidate=candidate):
                with self.assertRaises(monitor.CheckFailure):
                    monitor.validate_collector_status(candidate, NOW)

    def test_backup_requires_verified_state_and_recent_age(self) -> None:
        value = collector_status()
        value["host_checks"]["offdevice_backup"] = "failed"
        self.assertEqual(monitor.check_collector_backup(value), ["collector_backup_not_verified"])
        value["host_checks"]["offdevice_backup"] = "verified"
        value["host_checks"]["offdevice_backup_age_seconds"] = 108001
        self.assertEqual(monitor.check_collector_backup(value), ["collector_backup_stale"])


class HostChecksTests(unittest.TestCase):
    def test_root_filesystem_threshold_uses_available_blocks(self) -> None:
        # A 100 GiB root with 21 GiB available clears both default gates.
        statvfs = type("Stat", (), {"f_blocks": 100, "f_bavail": 21, "f_frsize": monitor.GIB})()
        self.assertFalse(monitor.root_free_space_failure(statvfs, 15, 20 * monitor.GIB))
        low = type("Stat", (), {"f_blocks": 100, "f_bavail": 14, "f_frsize": monitor.GIB})()
        self.assertTrue(monitor.root_free_space_failure(low, 15, 20 * monitor.GIB))
        percent_ok_bytes_low = type("Stat", (), {"f_blocks": 100, "f_bavail": 10, "f_frsize": monitor.GIB})()
        self.assertTrue(monitor.root_free_space_failure(percent_ok_bytes_low, 5, 20 * monitor.GIB))

    def test_ha_availability_is_suppressed_only_when_backup_unit_is_active(self) -> None:
        with patch.object(monitor, "local_get", return_value=(503, b"")) as get:
            self.assertEqual(monitor.homeassistant_check(backup_active=True), [])
            get.assert_not_called()
            self.assertEqual(monitor.homeassistant_check(backup_active=False), ["homeassistant_unavailable"])
            get.assert_called_once()

    def test_ha_availability_accepts_a_bounded_homepage_response(self) -> None:
        body = b"x" * 8717

        def bounded_get(port: int, path: str, limit: int) -> tuple[int, bytes]:
            self.assertEqual((port, path), (8123, "/"))
            if len(body) > limit:
                raise monitor.CheckFailure("local_response_too_large")
            return 200, body

        with patch.object(monitor, "local_get", side_effect=bounded_get):
            self.assertEqual(monitor.homeassistant_check(backup_active=False), [])

    def test_ha_backup_requires_success_and_fresh_verified_round_trip_unit(self) -> None:
        completed = subprocess.CompletedProcess([], 0, "ActiveState=inactive\nActiveEnterTimestamp=n/a\nResult=success\nExecMainStatus=0\nExecMainExitTimestamp=Fri 2026-11-06 13:55:00 SAST\n", "")
        self.assertEqual(monitor.homeassistant_backup_check(NOW, lambda *a, **kw: completed), [])
        failed = subprocess.CompletedProcess([], 0, completed.stdout.replace("Result=success", "Result=exit-code"), "")
        self.assertEqual(monitor.homeassistant_backup_check(NOW, lambda *a, **kw: failed), ["homeassistant_backup_not_successful"])

    def test_checkin_thresholds_are_configured_for_two_failures(self) -> None:
        self.assertEqual(monitor.monitor_config()["failure_issue_threshold"], 2)
        self.assertEqual(monitor.monitor_config()["schedule"], {"type": "interval", "value": 5, "unit": "minute"})

    def test_maintenance_state_default_is_separate_from_c1_beszel_data(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                monitor.maintenance_state_path(),
                Path("/var/lib/home-server-monitoring-c2/maintenance-checkin.json"),
            )

    def test_maintenance_monitor_is_a_five_minute_scheduled_monitor(self) -> None:
        self.assertIn(monitor.MAINTENANCE_MONITOR, monitor.MONITORS)
        self.assertEqual(monitor.monitor_config()["schedule"], {"type": "interval", "value": 5, "unit": "minute"})

    def test_maintenance_window_is_healthy_until_expired_or_aborted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            self.assertEqual(monitor.maintenance_state_failures(path, NOW), [])
            monitor.write_maintenance_state(path, "2026-11-06T11:00:00+00:00", "in_progress")
            self.assertEqual(monitor.maintenance_state_failures(path, NOW), [])
            monitor.write_maintenance_state(path, "2026-11-06T05:59:00+00:00", "in_progress")
            self.assertEqual(monitor.maintenance_state_failures(path, NOW), ["maintenance_window_expired"])
            monitor.write_maintenance_state(path, "2026-11-06T11:00:00+00:00", "aborted")
            self.assertEqual(monitor.maintenance_state_failures(path, NOW), ["maintenance_aborted"])

    def test_malformed_maintenance_state_is_reported_safely(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            for raw in (
                "{}",
                json.dumps({"started_at": "2026-11-06T11:00:00Z", "status": []}),
            ):
                with self.subTest(raw=raw):
                    path.write_text(raw, encoding="utf-8")
                    self.assertEqual(monitor.maintenance_state_failures(path, NOW), ["maintenance_state_invalid"])

    def test_host_heartbeat_never_calls_collector_or_application_checks(self) -> None:
        class SentryStub:
            def __init__(self) -> None:
                self.checkins: list[tuple[str, str]] = []

            def set_tag(self, *_: str) -> None:
                pass

            def capture_checkin(self, monitor_slug: str, status: str, monitor_config: dict) -> str:
                self.checkins.append((monitor_slug, status))
                return "check-in-id"

            def flush(self, timeout: int) -> None:
                pass

        fake = SentryStub()
        with patch.object(monitor, "load_sentry", return_value=fake), patch.object(
            monitor, "perform_health_checks", side_effect=AssertionError("heartbeat coupled to local services")
        ):
            self.assertEqual(monitor.main(["heartbeat"]), 0)
        self.assertEqual(fake.checkins, [(monitor.HEARTBEAT_MONITOR, "ok")])

    def test_maintenance_window_clears_only_after_post_checks_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            with patch.object(monitor, "maintenance_state_path", return_value=path), patch.object(
                monitor, "now_utc", return_value=NOW
            ), patch.object(monitor, "perform_health_checks", return_value={"home-server-storage": []}):
                self.assertEqual(monitor.maintenance_start(), 0)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "in_progress")
                self.assertEqual(monitor.maintenance_finish(True), 0)
            self.assertFalse(path.exists())

    def test_failed_maintenance_completion_stays_open_for_scheduled_monitor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            with patch.object(monitor, "maintenance_state_path", return_value=path), patch.object(
                monitor, "now_utc", return_value=NOW
            ), patch.object(
                monitor, "perform_health_checks", return_value={"home-server-storage": ["nvme_probe_unavailable"]}
            ):
                monitor.maintenance_start()
                with self.assertRaises(monitor.CheckFailure) as error:
                    monitor.maintenance_finish(True)
            self.assertEqual(error.exception.code, "maintenance_post_checks_failed")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "aborted")

    def test_postcheck_exception_marks_maintenance_aborted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            with patch.object(monitor, "maintenance_state_path", return_value=path), patch.object(
                monitor, "now_utc", return_value=NOW
            ), patch.object(
                monitor, "perform_health_checks", side_effect=monitor.CheckFailure("monitor_configuration_invalid")
            ):
                monitor.maintenance_start()
                with self.assertRaises(monitor.CheckFailure) as error:
                    monitor.maintenance_finish(True)
            self.assertEqual(error.exception.code, "maintenance_post_checks_failed")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "aborted")

    def test_aborted_maintenance_remains_visible_until_recovered(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "maintenance.json"
            with patch.object(monitor, "maintenance_state_path", return_value=path), patch.object(
                monitor, "now_utc", return_value=NOW
            ):
                monitor.maintenance_start()
                self.assertEqual(monitor.maintenance_finish(False), 0)
                self.assertEqual(monitor.maintenance_state_failures(path, NOW), ["maintenance_aborted"])


if __name__ == "__main__":
    unittest.main()
