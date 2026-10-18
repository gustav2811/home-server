"""Accelerated outage model: three days of already collected observations."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch
from tapo_collector.model import Observation
from tapo_collector.store import Outbox
from tapo_collector.transport import UploadConfig, Uploader


class Committed:
    status = 200
    def __init__(self, request):
        from tapo_collector.wire import body_sha256
        self.body = json.loads(request.data)
        self.hash = body_sha256(request.data)
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, *args):
        return json.dumps({'status': 'committed', 'batch_id': self.body['batch_id'], 'body_sha256': self.hash}).encode()


def test_72_hours_collected_offline_restarts_and_drains_exact_batches(tmp_path):
    path = tmp_path / 'outbox.sqlite3'
    store = Outbox(path, 'offline-fixture', 'test')
    start = datetime(2026, 10, 10, tzinfo=timezone.utc)
    # A plug each minute plus two bulbs every five minutes over 72 hours.
    for minute in range(72 * 60):
        stamp = (start + timedelta(minutes=minute)).isoformat().replace('+00:00', 'Z')
        for device in (['plug', 'bulb-a', 'bulb-b'] if minute % 5 == 0 else ['plug']):
            store.record(Observation(f'{device}-{minute}', device, minute + 1, 'current_power', stamp, None, {'watts': 0}))
        if minute % 120 == 119:
            store.create_pending_batches()
    store.create_pending_batches()
    original = {row['batch_id']: bytes(row['body']) for row in store.pending()}
    assert original
    restarted = Outbox(path, 'offline-fixture', 'test')
    assert {row['batch_id']: bytes(row['body']) for row in restarted.pending()} == original
    delivered = {}
    def commit(request, **kwargs):
        body = json.loads(request.data)
        delivered[body['batch_id']] = request.data
        return Committed(request)
    uploader = Uploader(restarted, UploadConfig('https://receiver.test/v1/telemetry/tapo/batches', 'key', 'test-secret'))
    with patch('urllib.request.urlopen', side_effect=commit):
        while restarted.pending():
            assert uploader.upload_pending() > 0
    assert delivered == original
    assert restarted.status()['pending_batches'] == 0


def test_72_hour_backlog_drains_while_collection_continues(tmp_path):
    store = Outbox(tmp_path / 'outbox.sqlite3', 'offline-drain-fixture', 'test')
    start = datetime(2026, 10, 10, tzinfo=timezone.utc)
    for minute in range(72 * 60):
        stamp = (start + timedelta(minutes=minute)).isoformat().replace('+00:00', 'Z')
        devices = ['plug', 'bulb-a', 'bulb-b'] if minute % 5 == 0 else ['plug']
        for device in devices:
            store.record(Observation(f'{device}-{minute}', device, minute + 1, 'current_power', stamp, None, {'watts': 0}))
        if minute % 120 == 119:
            store.create_pending_batches()
    store.create_pending_batches()
    assert store.status()['pending_bytes'] > 0
    assert store.status()['oldest_pending_age_seconds'] > 0

    def commit(request, **kwargs):
        return Committed(request)

    uploader = Uploader(store, UploadConfig('https://receiver.test/v1/telemetry/tapo/batches', 'key', 'test-secret'))
    with patch('urllib.request.urlopen', side_effect=commit):
        # Resume one observation/minute for all three devices while the bounded
        # uploader can commit ten batches per pass.
        for minute in range(12):
            stamp = (start + timedelta(days=3, minutes=minute)).isoformat().replace('+00:00', 'Z')
            for device in ('plug', 'bulb-a', 'bulb-b'):
                store.record(Observation(f'resumed-{device}-{minute}', device, 100_000 + minute, 'current_power', stamp, None, {'watts': 1}))
            store.create_pending_batches()
            uploader.upload_pending(10)

    status = store.status()
    assert status['pending_batches'] == 0
    assert status['pending_bytes'] == 0
    assert status['oldest_pending_age_seconds'] == 0
    assert status['oldest_pending_at'] is None
