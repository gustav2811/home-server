import importlib.util
from pathlib import Path
import subprocess
import sys
import time
import types
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("wd_monitor", Path(__file__).with_name("monitor.py"))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class MonitorTests(unittest.TestCase):
    def test_failure_freshness_and_future_clock(self):
        self.assertEqual(monitor.failures("success", 1000, 1001), [])
        self.assertEqual(monitor.failures("failed", 1000, 1001), ["wd_backup_failed"])
        self.assertEqual(monitor.failures("success", 1000, 1000 + 27 * 3600), ["wd_backup_stale"])
        self.assertEqual(monitor.failures("success", 1000, 900), ["wd_backup_stale"])

    def test_systemctl_failure_is_reported(self):
        with patch.object(monitor.subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "systemctl")):
            self.assertEqual(monitor.systemd_failures(), ["wd_backup_status_unavailable"])

    def test_successful_systemd_status(self):
        with patch.object(monitor.subprocess, "check_output", side_effect=["success\n", "some systemd time\n", f"{int(time.time())}\n"]):
            self.assertEqual(monitor.systemd_failures(), [])

    def test_monitor_submits_a_separate_checkin(self):
        calls = []
        fake = types.ModuleType("home_server_monitor")
        fake.load_sentry = lambda: object()
        fake.submit_checkin = lambda client, slug, problems, config: calls.append((slug, problems, config)) or not problems
        with patch.dict(sys.modules, {"home_server_monitor": fake}), patch.object(monitor, "systemd_failures", return_value=["wd_backup_stale"]):
            self.assertEqual(monitor.main(), 1)
        self.assertEqual(calls[0][0], "home-server-wd-local-backup")
        self.assertEqual(calls[0][1], ["wd_backup_stale"])
        self.assertEqual(calls[0][2]["schedule"]["value"], "0 10 * * *")


if __name__ == "__main__":
    unittest.main()
