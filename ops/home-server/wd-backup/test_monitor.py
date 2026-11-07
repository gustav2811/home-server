import importlib.util
from pathlib import Path
import sys
import time
import tempfile
import types
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("wd_monitor", Path(__file__).with_name("monitor.py"))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class MonitorTests(unittest.TestCase):
    def test_failure_freshness_and_future_clock(self):
        self.assertEqual(monitor.failures("success", 1000, 1001), [])
        self.assertEqual(monitor.failures("running", 1000, 1001), ["wd_backup_failed"])
        self.assertEqual(monitor.failures("success", 1000, 1000 + 27 * 3600), ["wd_backup_stale"])
        self.assertEqual(monitor.failures("success", 1000, 900), ["wd_backup_stale"])

    def test_missing_status_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(monitor.status_failures(Path(directory) / "missing"), ["wd_backup_status_unavailable"])

    def test_monitor_signals_healthchecks_success_and_failure(self):
        calls = []
        fake = types.ModuleType("home_server_monitor")
        fake.load_healthchecks_heartbeat_url = lambda: "https://hc-ping.com/test-uuid"
        fake.send_healthchecks_heartbeat = calls.append
        with patch.dict(sys.modules, {"home_server_monitor": fake}), patch.object(monitor, "status_failures", return_value=["wd_backup_stale"]):
            self.assertEqual(monitor.main(), 1)
        with patch.dict(sys.modules, {"home_server_monitor": fake}), patch.object(monitor, "status_failures", return_value=[]):
            self.assertEqual(monitor.main(), 0)
        self.assertEqual(calls, ["https://hc-ping.com/test-uuid/fail", "https://hc-ping.com/test-uuid"])

    def test_sender_failure_propagates(self):
        fake = types.ModuleType("home_server_monitor")
        fake.load_healthchecks_heartbeat_url = lambda: "https://hc-ping.com/test-uuid"
        fake.send_healthchecks_heartbeat = lambda endpoint: (_ for _ in ()).throw(RuntimeError("sanitized failure"))
        with patch.dict(sys.modules, {"home_server_monitor": fake}), patch.object(monitor, "status_failures", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "sanitized failure"):
                monitor.main()

    def test_failure_endpoint_passes_actual_healthchecks_sender(self):
        root = Path(__file__).resolve().parents[3]
        source = subprocess.check_output(["git", "show", "origin/master:ops/home-server/monitoring/home_server_monitor.py"], cwd=root, text=True)
        actual = types.ModuleType("c2_monitor_test")
        exec(compile(source, "<c2-monitor>", "exec"), actual.__dict__)
        paths = []
        class Response:
            status = 200
            def read(self, size): return b"OK"
        class Connection:
            def request(self, method, path, headers): paths.append((method, path))
            def getresponse(self): return Response()
            def close(self): pass
        actual.send_healthchecks_heartbeat("https://hc-ping.com/12345678-1234-1234-1234-123456789abc/fail", lambda *a, **k: Connection())
        self.assertEqual(paths, [("POST", "/12345678-1234-1234-1234-123456789abc/fail")])


if __name__ == "__main__":
    unittest.main()
