"""Best-effort, reduced diagnostics export. Never exports arbitrary status text."""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def snapshot(status: dict, version: str) -> dict:
    def timestamp(value):
        if value is None:
            return None
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('timezone required')
        return parsed.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')

    def count(key):
        value = status[key]
        if type(value) is not int or value < 0:
            raise ValueError('invalid counter')
        return value

    utilization = status.get('spool_utilization')
    utilization = None if utilization is None else float(utilization)
    if utilization is not None and not 0 <= utilization <= 1000000:
        raise ValueError('invalid utilization')
    # Only a published digest or package-style version may cross this boundary.
    version = version if re.fullmatch(r'(ghcr\.io/[a-zA-Z0-9_./-]+@sha256:[0-9a-f]{64}|[0-9]+\.[0-9]+\.[0-9]+)', version) else 'unknown'
    backup = status.get('offdevice_backup')
    backup = backup if backup in {'verified', 'failed', 'unknown'} else 'unknown'
    sync = status.get('time_sync')
    sync = sync if sync in {'synchronized', 'unsynchronized', 'unknown'} else 'unknown'
    age = status.get('offdevice_backup_age_seconds')
    if age is not None and (type(age) is not int or age < 0):
        age = None
        backup = 'unknown'
    return {
        'schema_version': 1,
        'generated_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'collector': {
            'version': version,
            'last_internal_tick': timestamp(status.get('last_internal_tick')),
            'latest_durable_observation_at': timestamp(status.get('latest_durable_observation')),
            'last_cloud_acknowledgement_at': timestamp(status.get('last_cloud_acknowledgement')),
        },
        'delivery': {key: count(key) for key in ('pending_batches', 'quarantined_batches', 'oldest_pending_age_seconds')},
        'storage': {'spool_bytes': count('spool_bytes'), 'spool_utilization': utilization, 'disk_free_bytes': count('disk_free_bytes')},
        'host_checks': {'time_sync': sync, 'offdevice_backup': backup, 'offdevice_backup_age_seconds': age},
    }


def publish(outbox, directory: str) -> bool:
    """Atomic bounded write; every failure is contained outside collection."""
    temporary = None
    try:
        body = json.dumps(snapshot(outbox.status(), outbox.collector_version), allow_nan=False).encode()
        if len(body) > 16000:
            return False
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.status-', delete=False) as output:
            temporary = Path(output.name)
            os.fchmod(output.fileno(), 0o640)
            output.write(body)
        os.replace(temporary, Path(directory) / 'status.json')
        return True
    except Exception:
        return False
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
