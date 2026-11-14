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
    def test_periodic_applications_signal_reports_media_outages(self) -> None:
        def get(port: int, path: str, limit: int) -> tuple[int, bytes]:
            self.assertEqual((path, limit), ("/health" if port == 8096 else "/ping", 1024))
            if port == 8096:
                raise monitor.CheckFailure("local_service_unavailable")
            return (503 if port == 8989 else 200), b""

        results = {slug: [] for slug in monitor.MONITORS}
        with patch.object(monitor, "local_get", side_effect=get), patch.object(
            monitor, "perform_health_checks", return_value=results
        ), patch.object(monitor, "report_health_signal", return_value=True) as report:
            self.assertEqual(monitor.main(["check"]), 0)
        alerts = {call.args[0]: call.args[1] for call in report.call_args_list}
        self.assertEqual(alerts["home-server-applications"], ["jellyfin_unavailable", "sonarr_unavailable"])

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

    def test_ha_backup_evidence_survives_reboot_and_missing_marker_fails(self) -> None:
        rebooted = subprocess.CompletedProcess(
            [], 0, "ActiveState=inactive\nResult=success\nExecMainStatus=0\nExecMainExitTimestamp=\n", ""
        )
        with tempfile.TemporaryDirectory() as directory:
            verification_dir = Path(directory)
            marker = verification_dir / "verified-at"
            runner = lambda *args, **kwargs: rebooted
            marker.write_text("2026-11-06T11:55:00Z\n")
            self.assertEqual(monitor.homeassistant_backup_check(NOW, runner, verification_dir), [])
            marker.write_text("2026-11-04T11:55:00Z\n")
            self.assertEqual(
                monitor.homeassistant_backup_check(NOW, runner, verification_dir),
                ["homeassistant_backup_stale"],
            )
            marker.unlink()
            self.assertEqual(
                monitor.homeassistant_backup_check(NOW, runner, verification_dir),
                ["homeassistant_backup_verification_missing_or_invalid"],
            )

    def test_preflight_blocks_failed_health_check_and_active_wd_backup(self) -> None:
        with (
            patch.object(monitor, "systemd_properties", side_effect=lambda unit: {
                "ActiveState": "active" if unit == "home-server-wd-backup.service" else "inactive"
            }),
            patch.object(monitor, "perform_health_checks", return_value={
                "home-server-backups": ["homeassistant_backup_stale"]
            }),
            patch.object(Path, "is_file", return_value=True),
            patch("sys.stderr") as stderr,
        ):
            self.assertEqual(monitor.maintenance_preflight(NOW), 1)
            output = "".join(call.args[0] for call in stderr.write.call_args_list)
            self.assertIn("home-server-wd-backup.service: backup_not_idle", output)
            self.assertIn("homeassistant_backup_stale", output)

    def test_sunday_preflight_waits_for_todays_wd_backup(self) -> None:
        sunday = datetime(2026, 11, 8, 5, 10, tzinfo=timezone.utc)
        backup = {
            "ActiveState": "inactive",
            "Result": "success",
            "ExecMainStatus": "0",
            "ExecMainExitTimestamp": "Sat 2026-11-07 07:05:00 SAST",
        }
        with (
            patch.object(monitor, "systemd_properties", return_value=backup),
            patch.object(monitor, "perform_health_checks", return_value={}),
            patch.object(Path, "is_file", return_value=True),
            patch("sys.stderr"),
        ):
            self.assertEqual(monitor.maintenance_preflight(sunday), 1)
            backup["ExecMainExitTimestamp"] = "Sun 2026-11-08 07:05:00 SAST"
            self.assertEqual(monitor.maintenance_preflight(sunday), 0)

    def test_post_reboot_completion_requires_a_new_boot_and_new_cloud_ack(self) -> None:
        previous = "11111111-1111-1111-1111-111111111111"
        current = "22222222-2222-2222-2222-222222222222"
        booted = datetime(2026, 11, 6, 11, 58, tzinfo=timezone.utc)
        payload = {"collector": {
            "latest_durable_observation_at": "2026-11-06T11:59:00Z",
            "last_cloud_acknowledgement_at": "2026-11-06T11:57:59Z",
        }}
        with (
            patch.object(Path, "read_text") as read_text,
            patch.object(monitor, "now_utc", return_value=NOW),
            patch.object(monitor, "fetch_collector_status", return_value=payload),
            patch.object(monitor, "maintenance_finish", return_value=0) as finish,
        ):
            proc = [current, f"btime {int(booted.timestamp())}\n"]
            read_text.side_effect = proc
            with self.assertRaisesRegex(monitor.CheckFailure, "maintenance_boot_id_unchanged"):
                monitor.maintenance_post_reboot(current)
            read_text.side_effect = proc
            with self.assertRaisesRegex(monitor.CheckFailure, "maintenance_no_post_boot_acknowledgement"):
                monitor.maintenance_post_reboot(previous)
            finish.assert_not_called()
            payload["collector"]["last_cloud_acknowledgement_at"] = "2026-11-06T11:59:30Z"
            read_text.side_effect = proc
            self.assertEqual(monitor.maintenance_post_reboot(previous), 0)
            finish.assert_called_once_with(True)

    def test_post_reboot_failure_aborts_window_for_external_alert(self) -> None:
        with (
            patch.object(monitor, "maintenance_post_reboot", side_effect=monitor.CheckFailure("maintenance_no_post_boot_acknowledgement")),
            patch.object(monitor, "maintenance_finish", return_value=0) as finish,
        ):
            with self.assertRaisesRegex(monitor.CheckFailure, "maintenance_no_post_boot_acknowledgement"):
                monitor.main(["maintenance-post-reboot", "11111111-1111-1111-1111-111111111111"])
            finish.assert_called_once_with(False)

    def test_maintenance_state_default_is_separate_from_c1_beszel_data(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                monitor.maintenance_state_path(),
                Path("/var/lib/home-server-monitoring-c2/maintenance-checkin.json"),
            )

    def test_maintenance_monitor_is_a_five_minute_scheduled_monitor(self) -> None:
        self.assertIn(monitor.MAINTENANCE_MONITOR, monitor.MONITORS)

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
        with patch.object(monitor, "load_healthchecks_heartbeat_url", return_value="https://hc-ping.com/12345678-1234-1234-1234-123456789abc"), patch.object(
            monitor, "send_healthchecks_heartbeat"
        ) as send, patch.object(
            monitor, "perform_health_checks", side_effect=AssertionError("heartbeat coupled to local services")
        ):
            self.assertEqual(monitor.main(["heartbeat"]), 0)
        send.assert_called_once_with("https://hc-ping.com/12345678-1234-1234-1234-123456789abc")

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


class HealthchecksHeartbeatTests(unittest.TestCase):
    URL = "https://hc-ping.com/12345678-1234-1234-1234-123456789abc"

    class Response:
        def __init__(self, status: int = 200, body: bytes = b"OK") -> None:
            self.status = status
            self.body = body

        def read(self, limit: int) -> bytes:
            return self.body[:limit]

    class Connection:
        def __init__(self, response: "HealthchecksHeartbeatTests.Response") -> None:
            self.response = response
            self.requests: list[tuple[str, str, object, dict[str, str]]] = []
            self.closed = False

        def request(self, method: str, path: str, body: object = None, headers: dict[str, str] | None = None) -> None:
            self.requests.append((method, path, body, headers or {}))

        def getresponse(self) -> "HealthchecksHeartbeatTests.Response":
            return self.response

        def close(self) -> None:
            self.closed = True

    def factory(self, response: "HealthchecksHeartbeatTests.Response", connections: list["HealthchecksHeartbeatTests.Connection"]):
        def build(host: str, port: int, timeout: int) -> "HealthchecksHeartbeatTests.Connection":
            self.assertEqual((host, port, timeout), ("hc-ping.com", 443, monitor.HEALTHCHECKS_TIMEOUT_SECONDS))
            connection = self.Connection(response)
            connections.append(connection)
            return connection

        return build

    def test_every_healthy_heartbeat_invocation_posts_a_success_ping(self) -> None:
        connections: list[HealthchecksHeartbeatTests.Connection] = []
        sender = self.factory(self.Response(), connections)
        monitor.send_healthchecks_heartbeat(self.URL, sender)
        monitor.send_healthchecks_heartbeat(self.URL, sender)
        self.assertEqual(len(connections), 2)
        for connection in connections:
            self.assertEqual(connection.requests, [("POST", "/12345678-1234-1234-1234-123456789abc", None, {"Accept": "text/plain", "Connection": "close"})])
            self.assertTrue(connection.closed)

    def test_http_200_is_rejected_when_the_response_body_is_not_exactly_ok(self) -> None:
        for body in (b"OK (not found)", b"OK\n", b"rate limited", b""):
            with self.subTest(body=body):
                with self.assertRaises(monitor.CheckFailure) as error:
                    monitor.send_healthchecks_heartbeat(self.URL, self.factory(self.Response(200, body), []))
                self.assertEqual(error.exception.code, "healthchecks_ping_rejected")

    def test_invalid_ping_urls_are_rejected_without_leaking_the_credential(self) -> None:
        secret = "https://example.invalid/secret-ping-url"
        for candidate in (secret, "http://hc-ping.com/a", "https://hc-ping.com/", "https://hc-ping.com/a?secret=x", "https://hc-ping.com/a#fragment"):
            with self.subTest(candidate=candidate):
                with self.assertRaises(monitor.CheckFailure) as error:
                    monitor.send_healthchecks_heartbeat(candidate, self.factory(self.Response(), []))
                self.assertEqual(error.exception.code, "healthchecks_credential_invalid")
                self.assertNotIn("secret-ping-url", str(error.exception))

    def test_timeout_fails_without_leaking_the_ping_url(self) -> None:
        class TimeoutConnection:
            def request(self, *_: object, **__: object) -> None:
                raise TimeoutError("https://hc-ping.com/should-not-appear")

            def close(self) -> None:
                pass

        with self.assertRaises(monitor.CheckFailure) as error:
            monitor.send_healthchecks_heartbeat(self.URL, lambda *_args, **_kwargs: TimeoutConnection())
        self.assertEqual(error.exception.code, "healthchecks_ping_failed")
        self.assertNotIn("should-not-appear", str(error.exception))

    def test_network_error_is_retried_once_on_a_fresh_connection(self) -> None:
        connections: list[HealthchecksHeartbeatTests.Connection] = []
        good = self.factory(self.Response(), connections)

        class FlakyConnection:
            def request(self, *_: object, **__: object) -> None:
                raise TimeoutError("slow link")

            def close(self) -> None:
                pass

        attempts = {"count": 0}

        def build(host: str, port: int, timeout: int) -> object:
            attempts["count"] += 1
            return FlakyConnection() if attempts["count"] == 1 else good(host, port, timeout)

        monitor.send_healthchecks_heartbeat(self.URL, build)
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(len(connections), 1)

    def test_persistent_network_error_stops_after_the_configured_attempts(self) -> None:
        attempts = {"count": 0}

        def build(*_args: object, **_kwargs: object) -> object:
            attempts["count"] += 1
            raise TimeoutError("slow link")

        with self.assertRaises(monitor.CheckFailure) as error:
            monitor.send_healthchecks_heartbeat(self.URL, build)
        self.assertEqual(error.exception.code, "healthchecks_ping_failed")
        self.assertEqual(attempts["count"], monitor.HEALTHCHECKS_ATTEMPTS)

    def test_rejected_response_is_not_retried(self) -> None:
        connections: list[HealthchecksHeartbeatTests.Connection] = []
        with self.assertRaises(monitor.CheckFailure) as error:
            monitor.send_healthchecks_heartbeat(self.URL, self.factory(self.Response(500), connections))
        self.assertEqual(error.exception.code, "healthchecks_ping_rejected")
        self.assertEqual(len(connections), 1)

    def test_connection_factory_failure_is_sanitized(self) -> None:
        secret = "https://hc-ping.com/credential-must-not-appear"

        def fail_to_create(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError(secret)

        with self.assertRaises(monitor.CheckFailure) as error:
            monitor.send_healthchecks_heartbeat(secret, fail_to_create)
        self.assertEqual(error.exception.code, "healthchecks_ping_failed")
        self.assertNotIn("credential-must-not-appear", str(error.exception))

    def test_shared_key_builds_distinct_urls_and_validates_without_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key"
            path.write_text("example-key_123\n", encoding="utf-8")
            with patch.dict(os.environ, {"HEALTHCHECKS_PING_KEY_FILE": str(path)}, clear=False):
                self.assertEqual(monitor.load_healthchecks_heartbeat_url(), "https://hc-ping.com/example-key_123/home-server-heartbeat")
                self.assertEqual(monitor.load_healthchecks_url("home-server-storage"), "https://hc-ping.com/example-key_123/home-server-storage")
                with self.assertRaises(monitor.CheckFailure):
                    monitor.load_healthchecks_url("../../bad")
                path.write_text("secret/invalid", encoding="utf-8")
                with self.assertRaises(monitor.CheckFailure) as error:
                    monitor.load_healthchecks_heartbeat_url()
                self.assertNotIn("secret", str(error.exception))


class HealthSignalTests(unittest.TestCase):
    URL = HealthchecksHeartbeatTests.URL
    SLUG = "home-server-applications"

    def test_repeated_health_failures_and_recovery_persist_across_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(monitor, "send_healthchecks_heartbeat") as send:
            state = Path(directory)
            url = lambda: self.URL
            for _ in range(2):
                self.assertTrue(monitor.report_health_signal(self.SLUG, [], state, url))
            self.assertEqual(send.call_count, 2)
            self.assertFalse(monitor.report_health_signal(self.SLUG, ["collector_down"], state, url))
            self.assertEqual(send.call_count, 2)
            self.assertEqual((state / f"{self.SLUG}.failures").read_text(), "1")
            self.assertFalse(monitor.report_health_signal(self.SLUG, ["collector_down", "bad secret!"], state, url))
            send.assert_called_with(self.URL, failure_codes=["collector_down", "health_failure_code_invalid"])
            self.assertFalse(monitor.report_health_signal(self.SLUG, ["collector_down"], state, url))
            self.assertEqual(send.call_count, 3)
            self.assertTrue(monitor.report_health_signal(self.SLUG, [], state, url))
            send.assert_called_with(self.URL)
            self.assertFalse((state / f"{self.SLUG}.failures").exists())
            self.assertFalse(monitor.report_health_signal(self.SLUG, ["collector_down"], state, url))
            self.assertEqual((state / f"{self.SLUG}.failures").read_text(), "1")

    def test_failed_delivery_preserves_state_and_other_signal_is_independent(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(monitor, "send_healthchecks_heartbeat") as send:
            state = Path(directory)
            url = lambda: self.URL
            monitor.report_health_signal(self.SLUG, ["failure"], state, url)
            send.side_effect = monitor.CheckFailure("healthchecks_ping_failed")
            with self.assertRaises(monitor.CheckFailure):
                monitor.report_health_signal(self.SLUG, ["failure"], state, url)
            self.assertEqual((state / f"{self.SLUG}.failures").read_text(), "2")
            with self.assertRaises(monitor.CheckFailure):
                monitor.report_health_signal(self.SLUG, [], state, url)
            self.assertEqual((state / f"{self.SLUG}.failures").read_text(), "2")
            send.side_effect = None
            self.assertTrue(monitor.report_health_signal("home-server-storage", [], state, url))

    def test_fail_request_contains_only_sanitized_codes_and_rejects_http_errors(self) -> None:
        helper = HealthchecksHeartbeatTests()
        connections = []
        monitor.send_healthchecks_heartbeat(self.URL, helper.factory(helper.Response(), connections), failure_codes=["collector_down"])
        method, path, body, _ = connections[0].requests[0]
        self.assertEqual((method, path, body), ("POST", "/12345678-1234-1234-1234-123456789abc/fail", b"collector_down"))
        with self.assertRaises(monitor.CheckFailure) as error:
            monitor.send_healthchecks_heartbeat(self.URL, helper.factory(helper.Response(500), []), failure_codes=["collector_down"])
        self.assertEqual(error.exception.code, "healthchecks_ping_rejected")
        self.assertNotIn(self.URL, str(error.exception))

if __name__ == "__main__":
    unittest.main()
