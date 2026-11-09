from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("network_health", ROOT / "network_health.py")
assert SPEC and SPEC.loader
network_health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(network_health)


class NetworkHealthTests(unittest.TestCase):
    def test_queries_the_adguard_address_over_udp_and_tcp(self) -> None:
        commands = []

        def runner(command, **_kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, "93.184.216.34\n", "")

        network_health.dns_answers("example.com", tcp=False, runner=runner)
        network_health.dns_answers("example.com", tcp=True, runner=runner)
        self.assertTrue(all(command[1] == "@192.168.10.78" for command in commands))
        self.assertFalse(any("+tcp" in command for command in commands[:1]))
        self.assertIn("+tcp", commands[1])

    def test_all_dns_checks_pass_with_expected_answers(self) -> None:
        def runner(command, **_kwargs):
            name = command[-2]
            answer = "0.0.0.0\n" if name == network_health.BLOCKED_NAME else "192.168.10.78\n" if name.endswith("home.arpa") else "93.184.216.34\n"
            return subprocess.CompletedProcess(command, 0, answer, "")

        self.assertEqual(network_health.probe_dns(runner), [])

    def test_rejects_missing_block_and_local_rewrites(self) -> None:
        def runner(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, "93.184.216.34\n", "")

        failures = network_health.probe_dns(runner)
        self.assertEqual(failures.count("dns_block_filter_failed"), 1)
        self.assertEqual(failures.count("dns_local_rewrite_failed"), 2)

    def test_dns_timeout_returns_no_answers(self) -> None:
        def runner(_command, **_kwargs):
            raise subprocess.TimeoutExpired("dig", 5)

        self.assertEqual(network_health.dns_answers("example.com", tcp=False, runner=runner), set())

    def test_reports_failure_codes_without_query_data(self) -> None:
        with patch.object(network_health, "probe_dns", return_value=["dns_udp_upstream_failed"]), \
             patch.object(network_health.monitor, "load_healthchecks_url", return_value="https://hc-ping.com/key/home-server-network"), \
             patch.object(network_health.monitor, "send_healthchecks_heartbeat") as heartbeat:
            self.assertEqual(network_health.main(), 1)
        heartbeat.assert_called_once_with(
            "https://hc-ping.com/key/home-server-network",
            failure_codes=["dns_udp_upstream_failed"],
        )


if __name__ == "__main__":
    unittest.main()
