from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nvme = load("nvme_probe", "nvme_probe.py")
kernel = load("kernel_health", "kernel_health.py")


def healthy_smart() -> dict:
    return {
        "smart_status": {"passed": True},
        "nvme_smart_health_information_log": {
            "critical_warning": 0,
            "available_spare": 100,
            "available_spare_threshold": 10,
            "percentage_used": 3,
            "media_errors": 0,
            "num_err_log_entries": 13565,
            "unsafe_shutdowns": 62,
        },
    }


BASELINE = {"media_errors": 0, "num_err_log_entries": 13565, "unsafe_shutdowns": 62}


class NvmeProbeTests(unittest.TestCase):
    def test_known_historical_counters_are_baseline_not_new_alerts(self) -> None:
        state = nvme.parse_smartctl(healthy_smart(), BASELINE)
        self.assertTrue(state["ok"])
        self.assertEqual(state["failure_codes"], [])
        self.assertNotIn("model_name", json.dumps(state))

    def test_a_few_new_error_log_entries_from_a_reboot_do_not_alert(self) -> None:
        payload = healthy_smart()
        payload["nvme_smart_health_information_log"]["num_err_log_entries"] = 13565 + nvme.ERROR_LOG_SLACK
        self.assertTrue(nvme.parse_smartctl(payload, BASELINE)["ok"])

    def test_new_media_error_critical_warning_low_spare_and_counter_increase_alert(self) -> None:
        payload = healthy_smart()
        fields = payload["nvme_smart_health_information_log"]
        fields.update({"critical_warning": 1, "available_spare": 5, "media_errors": 1, "num_err_log_entries": 13565 + nvme.ERROR_LOG_SLACK + 1, "unsafe_shutdowns": 63})
        state = nvme.parse_smartctl(payload, BASELINE)
        self.assertEqual(
            state["failure_codes"],
            ["nvme_available_spare_low", "nvme_critical_warning", "nvme_error_log_entries_increased", "nvme_media_errors_increased", "nvme_unsafe_shutdowns_increased"],
        )

    def test_rejects_unconfigured_or_non_controller_device_without_smartctl(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nvme.json"
            runner = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected command"))
            self.assertEqual(nvme.run("/dev/nvme0n1", Path("unused"), output, runner), 1)
            self.assertEqual(json.loads(output.read_text())["failure_codes"], ["nvme_device_invalid"])

    def test_checks_requested_controller_is_root_controller_before_smartctl(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            baseline_path = Path(directory) / "baseline.json"
            output_path = Path(directory) / "health.json"
            baseline_path.write_text(json.dumps(BASELINE))
            calls: list[list[str]] = []

            def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(command)
                if command[0].endswith("findmnt"):
                    return subprocess.CompletedProcess(command, 0, "/dev/nvme0n1p2\n", "")
                if command[0].endswith("smartctl"):
                    return subprocess.CompletedProcess(command, 0, json.dumps(healthy_smart()), "")
                raise AssertionError(command)

            with patch.object(nvme, "controller_from_sysfs", return_value="/dev/nvme1"):
                self.assertEqual(nvme.run("/dev/nvme0", baseline_path, output_path, runner), 1)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0][0].endswith("findmnt"))
            self.assertNotIn("smartctl", json.dumps(calls))

    def test_findmnt_failure_replaces_prior_healthy_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "health.json"
            output.write_text('{"ok":true}\n')

            def runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
                raise subprocess.TimeoutExpired(["findmnt"], 5)

            self.assertEqual(nvme.run("/dev/nvme0", Path("unused"), output, runner), 1)
            self.assertEqual(json.loads(output.read_text())["failure_codes"], ["root_mount_source_unavailable"])

    def test_smartctl_failure_replaces_prior_healthy_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            baseline_path = Path(directory) / "baseline.json"
            output = Path(directory) / "health.json"
            baseline_path.write_text(json.dumps(BASELINE))
            output.write_text('{"ok":true}\n')

            def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                if command[0].endswith("findmnt"):
                    return subprocess.CompletedProcess(command, 0, "/dev/nvme0n1p2\n", "")
                if command[0].endswith("smartctl"):
                    raise OSError("smartctl unavailable")
                raise AssertionError(command)

            with patch.object(nvme, "controller_from_sysfs", return_value="/dev/nvme0"):
                self.assertEqual(nvme.run("/dev/nvme0", baseline_path, output, runner), 1)
            self.assertEqual(json.loads(output.read_text())["failure_codes"], ["nvme_smart_query_failed"])

    def test_controller_discovery_is_from_root_device_sysfs_path_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nvme0").mkdir()
            stat_result = SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(259, 2))
            link = root / f"{os.major(stat_result.st_rdev)}:{os.minor(stat_result.st_rdev)}"
            link.symlink_to(root / "nvme0")
            found = nvme.controller_from_sysfs("/dev/root-partition", lambda _: stat_result, root)
            self.assertEqual(found, "/dev/nvme0")


class KernelHealthTests(unittest.TestCase):
    def test_only_flags_errors_for_selected_internal_nvme_controller(self) -> None:
        lines = """nvme nvme0: I/O 3 QID 1 timeout
sda: I/O error, dev sda, sector 0
nvme nvme1: reset controller
nvme nvme0: reset controller
"""
        state = kernel.inspect_messages("nvme0", lines)
        self.assertFalse(state["ok"])
        self.assertEqual(state["failure_codes"], ["nvme_kernel_io_or_reset_error"])

    def test_clean_recent_controller_messages_pass(self) -> None:
        state = kernel.inspect_messages("nvme0", "nvme nvme0: 4/0/0 default/read/poll queues\n")
        self.assertTrue(state["ok"])

    def test_kernel_command_filters_to_one_explicit_controller(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "kernel.json"
            calls: list[list[str]] = []

            def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(command)
                if command[0].endswith("findmnt"):
                    return subprocess.CompletedProcess(command, 0, "/dev/nvme0n1p2\n", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.object(kernel, "root_controller", return_value="nvme0"):
                self.assertEqual(kernel.main(["--controller", "nvme0", "--output", str(output)], runner), 0)
            self.assertTrue(calls[0][0].endswith("journalctl"))
            self.assertIn("nvme0", calls[0])
            self.assertIn("--since=10 minutes ago", calls[0])
            self.assertIn("--grep", calls[0])
            self.assertNotIn("--all", calls[0])

    def test_refuses_non_root_controller_before_reading_journal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "kernel.json"
            runner = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("journalctl must not run"))
            with patch.object(kernel, "root_controller", return_value="nvme0"):
                self.assertEqual(kernel.main(["--controller", "nvme1", "--output", str(output)], runner), 1)
            self.assertEqual(json.loads(output.read_text())["failure_codes"], ["kernel_device_not_root_controller"])

    def test_root_controller_uses_root_partition_sysfs_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            sysfs_root = Path(directory) / "block"
            controller = Path(directory) / "devices" / "nvme0"
            controller.mkdir(parents=True)
            sysfs_root.mkdir()
            (sysfs_root / "nvme0n1p2").symlink_to(controller)

            def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(command, 0, "/dev/nvme0n1p2\n", "")

            self.assertEqual(kernel.root_controller(runner, sysfs_root), "nvme0")


if __name__ == "__main__":
    unittest.main()
