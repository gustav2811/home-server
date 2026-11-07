"""Run the actual BusyBox adapter in an isolated, unprivileged container."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('RUN_SMART_ADAPTER_INTEGRATION') == '1', 'opt-in Docker integration')
class AdapterIntegrationTests(unittest.TestCase):
    def test_only_fresh_allowlisted_snapshots_are_served(self) -> None:
        with tempfile.TemporaryDirectory(prefix='beszel-smart-test-') as d:
            root = Path(d)
            for name in ('nvme', 'wd'):
                (root / f'{name}.json').write_text(json.dumps({'fixture': name}))
            def call(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run([
                    'docker', 'run', '--rm', '--network=none', '--read-only', '--cap-drop=ALL',
                    '--security-opt=no-new-privileges',
                    '--mount', f'type=bind,src={root},dst=/var/lib/beszel-smart,readonly',
                    '--mount', f'type=bind,src={ROOT / "beszel-smartctl"},dst=/smartctl,readonly',
                    '--entrypoint', '/bin/busybox', 'postgres:16-alpine', 'sh', '/smartctl', *args,
                ], capture_output=True, text=True, timeout=20, check=False)
            scan = call('--scan', '-j')
            self.assertEqual(scan.returncode, 0, scan.stderr)
            self.assertEqual({x['name'] for x in json.loads(scan.stdout)['devices']}, {'/dev/nvme0', '/dev/sda'})
            self.assertEqual(json.loads(call('-d', 'sat', '-a', '--json=c', '-n', 'standby', '/dev/sda').stdout)['fixture'], 'wd')
            self.assertEqual(json.loads(call('-d', 'nvme', '-a', '--json=c', '/dev/nvme0').stdout)['fixture'], 'nvme')
            self.assertNotEqual(call('-a', '--json=c', '/dev/unexpected').returncode, 0)
            self.assertNotEqual(call('--scan', '/dev/sda').returncode, 0)
            os.utime(root / 'wd.json', (time.time() - 901, time.time() - 901))
            self.assertNotEqual(call('-a', '--json=c', '/dev/sda').returncode, 0)
            os.utime(root / 'wd.json', (time.time() + 60, time.time() + 60))
            self.assertNotEqual(call('-a', '--json=c', '/dev/sda').returncode, 0)
            (root / 'wd.json').unlink()
            (root / 'wd.json').symlink_to('nvme.json')
            self.assertNotEqual(call('-a', '--json=c', '/dev/sda').returncode, 0)
            (root / 'nvme.json').unlink()
            self.assertNotEqual(call('-a', '--json=c', '/dev/nvme0').returncode, 0)
