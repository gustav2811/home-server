#!/usr/bin/env python3
"""Collect one allowlisted SMART snapshot for Beszel without device access in its agent."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from nvme_probe import controller_from_sysfs

OUTPUT = Path('/var/lib/home-server-monitoring/beszel-smart')
WD_MOUNT = '/srv/home-storage'
WD_UUID = '237acf70-f474-4a5e-af5e-da1e7bf9fed6'


def command(*args: str) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=15, check=True)
    return p.stdout.strip()


def resolve(kind: str) -> str:
    if kind == 'nvme':
        root = command('/usr/bin/findmnt', '-n', '-o', 'SOURCE', '--target', '/')
        if controller_from_sysfs(root) != '/dev/nvme0':
            raise ValueError('root controller changed')
        return '/dev/nvme0'
    if kind == 'wd':
        uuid = command('/usr/bin/findmnt', '-n', '-o', 'UUID', '-M', WD_MOUNT)
        source = command('/usr/bin/findmnt', '-n', '-o', 'SOURCE', '-M', WD_MOUNT)
        # The WD is a USB drive: a replug can move it from sda to sdb. Follow it by
        # its filesystem UUID rather than by name, but only onto a plain SCSI disk.
        if uuid != WD_UUID or not re.fullmatch(r'/dev/sd[a-z]+[0-9]+', source):
            raise ValueError('WD filesystem absent or moved')
        parent = command('/usr/bin/lsblk', '-n', '-o', 'PKNAME', source)
        if not re.fullmatch(r'sd[a-z]+', parent) or not source.startswith(f'/dev/{parent}'):
            raise ValueError('WD parent changed')
        return f'/dev/{parent}'
    raise ValueError('unsupported device')


def collect(kind: str, output: Path = OUTPUT) -> int:
    if kind not in {'nvme', 'wd'}:
        return 1
    target = output / f'{kind}.json'
    try:
        device = resolve(kind)
        args = ['/usr/sbin/smartctl', '-a', '--json=c']
        if kind == 'wd':
            # Exit 3 is reserved for a drive in standby; do not wake it.
            args += ['-n', 'standby,3']
        result = subprocess.run([*args, device],
                                capture_output=True, timeout=15, check=False)
        if kind == 'wd' and result.returncode == 3:
            doc = json.loads(result.stdout)
            messages = doc.get('smartctl', {}).get('messages', []) if isinstance(doc, dict) else []
            if any(isinstance(m, dict) and re.search(r'Device is in .* mode', str(m.get('string', '')), re.I) for m in messages):
                # Do not touch the previous snapshot's mtime. The adapter will
                # stop serving it after its freshness window expires.
                print('WD is in standby; leaving its last snapshot unchanged')
                return 0
        # smartctl bits 0-2 mean command, access or SMART command failure;
        # health-failure bits must still be displayed rather than suppressed.
        if result.returncode < 0 or result.returncode & 7 or len(result.stdout) > 262144:
            raise ValueError('smartctl failed')
        doc = json.loads(result.stdout)
        if not isinstance(doc, dict) or not isinstance(doc.get('device'), dict):
            raise ValueError('SMART data invalid')
        protocol_value = doc['device'].get('protocol')
        if not isinstance(protocol_value, str):
            raise ValueError('SMART protocol invalid')
        protocol = protocol_value.upper()
        if not doc.get('serial_number') or protocol != ('NVME' if kind == 'nvme' else 'ATA'):
            raise ValueError('unexpected SMART identity or protocol')
        if not isinstance(doc.get('smart_status'), dict) or not isinstance(doc['smart_status'].get('passed'), bool):
            raise ValueError('SMART status missing')
        if kind == 'nvme' and not isinstance(doc.get('nvme_smart_health_information_log'), dict):
            raise ValueError('NVMe health missing')
        if kind == 'wd':
            attributes = doc.get('ata_smart_attributes')
            if not isinstance(attributes, dict) or not isinstance(attributes.get('table'), list):
                raise ValueError('ATA attributes missing')
        fd, name = tempfile.mkstemp(prefix=f'.{kind}.', dir=output)
        try:
            os.fchmod(fd, 0o640)
            with os.fdopen(fd, 'wb') as f:
                f.write(result.stdout); f.flush(); os.fsync(f.fileno())
            os.replace(name, target)
        finally:
            if os.path.exists(name): os.unlink(name)
        return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError):
        target.unlink(missing_ok=True)
        print(f'{kind} SMART collection failed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(collect(sys.argv[1]) if len(sys.argv) == 2 else 1)
