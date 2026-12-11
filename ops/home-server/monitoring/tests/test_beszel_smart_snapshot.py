from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('beszel_smart_snapshot', ROOT / 'beszel_smart_snapshot.py')
assert spec and spec.loader
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def payload(kind: str, passed: bool = True) -> bytes:
    doc = {'serial_number': 'test-only', 'device': {'protocol': 'NVMe' if kind == 'nvme' else 'ATA'},
           'smart_status': {'passed': passed}}
    if kind == 'nvme': doc['nvme_smart_health_information_log'] = {'critical_warning': 0}
    else: doc['ata_smart_attributes'] = {'table': []}
    return json.dumps(doc).encode()


class SnapshotTests(unittest.TestCase):
    def test_probe_units_have_separate_read_only_device_allowlists(self) -> None:
        nvme = (ROOT / 'systemd/home-server-beszel-smart-nvme.service').read_text()
        wd = (ROOT / 'systemd/home-server-beszel-smart-wd.service').read_text()
        self.assertIn('DevicePolicy=closed', nvme)
        self.assertIn('DeviceAllow=/dev/nvme0 r', nvme)
        self.assertIn('CapabilityBoundingSet=CAP_SYS_ADMIN', nvme)
        self.assertNotIn('/dev/sda', nvme)
        self.assertIn('DevicePolicy=closed', wd)
        self.assertIn('DeviceAllow=block-sd r', wd)
        self.assertNotIn('DeviceAllow=/dev/', wd)
        self.assertIn('CapabilityBoundingSet=CAP_SYS_RAWIO', wd)
        self.assertIn('ConditionPathIsMountPoint=/srv/home-storage', wd)
        self.assertNotIn('CAP_SYS_ADMIN', wd)

    def test_valid_snapshot_and_health_failure_are_published(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for kind in ('nvme', 'wd'):
                for health, code in ((True, 0), (False, 8)):
                    with patch.object(probe, 'resolve', return_value='/dev/test'), patch.object(
                        probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], code, payload(kind, health), b'')
                    ):
                        self.assertEqual(probe.collect(kind, Path(d)), 0)
                    self.assertEqual(json.loads((Path(d) / f'{kind}.json').read_text())['smart_status']['passed'], health)
                    self.assertEqual((Path(d) / f'{kind}.json').stat().st_mode & 0o777, 0o640)

    def test_query_failure_deletes_previous_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            previous = Path(d) / 'wd.json'
            previous.write_text('{}')
            with patch.object(probe, 'resolve', side_effect=ValueError('missing')):
                self.assertEqual(probe.collect('wd', Path(d)), 1)
            self.assertFalse(previous.exists())

    def test_standby_keeps_previous_snapshot_without_refreshing_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            previous = Path(d) / 'wd.json'
            previous.write_text('{"previous":true}')
            before = previous.stat().st_mtime_ns
            sleeping = json.dumps({'smartctl': {'messages': [{'string': 'Device is in STANDBY mode, exit(3)'}]}}).encode()
            with patch.object(probe, 'resolve', return_value='/dev/sda'), patch.object(
                probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 3, sleeping, b'')
            ) as run:
                self.assertEqual(probe.collect('wd', Path(d)), 0)
            self.assertIn('standby,3', run.call_args.args[0])
            self.assertEqual(previous.stat().st_mtime_ns, before)
            self.assertEqual(json.loads(previous.read_text()), {'previous': True})

    def test_command_failure_and_invalid_payload_are_not_published(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for code, data in ((2, payload('nvme')), (0, b'{}'), (0, b'invalid')):
                with patch.object(probe, 'resolve', return_value='/dev/nvme0'), patch.object(
                    probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], code, data, b'')
                ):
                    self.assertEqual(probe.collect('nvme', Path(d)), 1)
                self.assertFalse((Path(d) / 'nvme.json').exists())

    def test_wd_must_be_mounted_by_expected_uuid_and_parent(self) -> None:
        with patch.object(probe, 'command', side_effect=[probe.WD_UUID, '/dev/sda1', 'sda']):
            self.assertEqual(probe.resolve('wd'), '/dev/sda')
        with patch.object(probe, 'command', side_effect=[probe.WD_UUID, '/dev/sdb1', 'sdb']):
            self.assertEqual(probe.resolve('wd'), '/dev/sdb')   # replugged USB drive is followed
        for responses in (['wrong-uuid', '/dev/sda1'], [probe.WD_UUID, '/dev/nvme0n1p2'],
                          [probe.WD_UUID, '/dev/sda1', 'sdb'], [probe.WD_UUID, '/dev/sda1', 'nvme0n1']):
            with patch.object(probe, 'command', side_effect=responses), self.assertRaises(ValueError):
                probe.resolve('wd')

    def test_root_controller_is_verified(self) -> None:
        with patch.object(probe, 'command', return_value='/dev/nvme0n1p2'), patch.object(probe, 'controller_from_sysfs', return_value='/dev/nvme1'):
            with self.assertRaises(ValueError): probe.resolve('nvme')


if __name__ == '__main__': unittest.main()
