from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class C2ContractTests(unittest.TestCase):
    def test_host_heartbeat_is_independent_of_docker_and_collector(self) -> None:
        service = (ROOT / "systemd" / "home-server-heartbeat.service").read_text()
        self.assertIn("home_server_monitor.py heartbeat", service)
        self.assertIn(
            "LoadCredential=healthchecks-heartbeat-url:/etc/home-server-monitoring/healthchecks-heartbeat-url",
            service,
        )
        self.assertIn("HEALTHCHECKS_HEARTBEAT_URL_FILE=%d/healthchecks-heartbeat-url", service)
        self.assertNotIn("sentry-dsn", service)
        for forbidden in ("docker.service", "homeassistant.service", "home-collector.service", "docker.sock", "/v1/status"):
            self.assertNotIn(forbidden, service)

    def test_application_checks_use_only_loopback_http_and_separate_credentials(self) -> None:
        service = (ROOT / "systemd" / "home-server-health.service").read_text()
        script = (ROOT / "home_server_monitor.py").read_text()
        self.assertIn("home_server_monitor.py check", service)
        self.assertNotIn("sentry-dsn", service)
        for name in ("applications", "data-freshness", "backups", "storage", "maintenance"):
            self.assertIn(f"LoadCredential=healthchecks-{name}-url:/etc/home-server-monitoring/healthchecks-{name}-url", service)
        self.assertIn('HTTPConnection("127.0.0.1"', script)
        self.assertNotIn("docker exec", script)
        self.assertNotIn("docker.sock", script)
        self.assertNotIn("SENTRY_DSN=", (ROOT / "health.env.example").read_text())

    def test_heartbeat_schedule_and_notification_acceptance_are_documented(self) -> None:
        timer = (ROOT / "systemd" / "home-server-heartbeat.timer").read_text()
        plan = (ROOT.parent / "ntfy-migration-plan.md").read_text()
        self.assertIn("OnUnitActiveSec=5min", timer)
        self.assertIn("7-minute grace", plan)
        self.assertIn("email and ntfy Down/Up notifications", plan)
        self.assertIn("Wi-Fi disabled", plan)
        self.assertIn("HTTP 200", plan)

    def test_systemd_timers_and_probe_thresholds_match_five_minute_checks(self) -> None:
        for name in ("home-server-heartbeat.timer", "home-server-health.timer"):
            timer = (ROOT / "systemd" / name).read_text()
            self.assertIn("OnUnitActiveSec=5min", timer)
        config = (ROOT / "health.env.example").read_text()
        self.assertIn("COLLECTOR_TICK_MAX_AGE_SECONDS=180", config)
        self.assertIn("COLLECTOR_OBSERVATION_MAX_AGE_SECONDS=600", config)
        self.assertIn("COLLECTOR_ACK_MAX_AGE_SECONDS=900", config)
        self.assertIn("BACKUP_MAX_AGE_SECONDS=108000", config)

    def test_deployment_procedure_installs_the_missing_python_venv_package(self) -> None:
        readme = (ROOT.parent / "README.md").read_text()
        self.assertIn("python3.14-venv", readme)
        self.assertIn("apt-get install -y --no-install-recommends python3.14-venv", readme)

    def test_smart_probe_is_separate_and_bound_to_one_nvme_controller(self) -> None:
        compose = (ROOT / "compose.yaml").read_text()
        unit = (ROOT / "systemd" / "home-server-nvme@.service").read_text()
        script = (ROOT / "nvme_probe.py").read_text()
        self.assertIn('SMART_DEVICES: /dev/nvme0:nvme,/dev/sda:sat', compose)
        self.assertIn("DevicePolicy=closed", unit)
        self.assertIn("DeviceAllow=/dev/%i r", unit)
        self.assertIn("CapabilityBoundingSet=CAP_SYS_ADMIN", unit)
        self.assertIn("--device=/dev/%i", unit)
        self.assertIn('"/usr/sbin/smartctl", "--json", "--all", device', script)
        self.assertNotIn("--scan", script)

    def test_kernel_probe_filters_to_explicit_controller_and_short_window(self) -> None:
        script = (ROOT / "kernel_health.py").read_text()
        self.assertIn('"--since=10 minutes ago"', script)
        self.assertIn('"--grep", args.controller', script)
        self.assertNotIn('"--all"', script)

    def test_nvme_example_baseline_matches_recorded_historical_counters(self) -> None:
        value = json.loads((ROOT / "nvme-baseline.json.example").read_text())
        self.assertEqual(value, {"media_errors": 0, "num_err_log_entries": 13565, "unsafe_shutdowns": 62})

    def test_maintenance_uses_the_scheduled_health_monitor(self) -> None:
        script = (ROOT / "home_server_monitor.py").read_text()
        completion = script.split("def maintenance_finish", 1)[1].split("def main", 1)[0]
        self.assertLess(completion.index("perform_health_checks()"), completion.index("maintenance_post_checks_failed"))
        self.assertIn('MAINTENANCE_MONITOR = "home-server-maintenance"', script)
        self.assertIn("MAINTENANCE_MONITOR: maintenance_state_failures", script)
        self.assertNotIn("capture_checkin", completion)

    def test_c2_state_is_separate_from_c1_beszel_data(self) -> None:
        c2_state = "home-server-monitoring-c2"
        stateful_units = (
            "home-server-health.service",
            "home-server-heartbeat.service",
            "home-server-maintenance-start.service",
            "home-server-maintenance-complete.service",
            "home-server-maintenance-abort.service",
        )
        for name in stateful_units:
            self.assertIn(f"StateDirectory={c2_state}", (ROOT / "systemd" / name).read_text())
        self.assertIn("/var/lib/home-server-monitoring-c2", (ROOT / "sysusers.d" / "home-server-monitoring.conf").read_text())
        self.assertIn("/var/lib/home-server-monitoring-c2", (ROOT / "tmpfiles.d" / "home-server-monitoring.conf").read_text())
        self.assertIn('"/var/lib/home-server-monitoring-c2"', (ROOT / "home_server_monitor.py").read_text())


if __name__ == "__main__":
    unittest.main()
