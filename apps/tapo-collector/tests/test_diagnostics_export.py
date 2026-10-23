import json
from concurrent.futures import ThreadPoolExecutor
from tapo_collector.diagnostics import publish, snapshot
from tapo_collector.store import Outbox


def test_allowlist_and_atomic_reads(tmp_path):
    outbox = Outbox(tmp_path / 'db.sqlite3', 'private-identity', '0.1.0')
    outbox.set_diagnostic('offdevice_backup', 'secret arbitrary error')
    outbox.set_diagnostic('offdevice_backup_error', 'private-url')
    outbox.set_diagnostic('internal_tick', 'running')
    directory = tmp_path / 'export'
    directory.mkdir()
    assert publish(outbox, str(directory))
    def write():
        for _ in range(30):
            assert publish(outbox, str(directory))
    with ThreadPoolExecutor() as pool:
        writer = pool.submit(write)
        for _ in range(100):
            body = (directory / 'status.json').read_text()
            data = json.loads(body)
            assert data['host_checks']['offdevice_backup'] == 'unknown'
            assert 'private' not in body and 'secret' not in body
            assert len(body) < 16384
        writer.result()
    assert (directory / 'status.json').stat().st_mode & 0o777 == 0o640


def test_writer_failure_is_contained(tmp_path):
    outbox = Outbox(tmp_path / 'db.sqlite3', 'private', '0.1.0')
    assert not publish(outbox, str(tmp_path / 'missing'))
    outbox.set_diagnostic('internal_tick', 'ok')
    assert outbox.status()['last_internal_tick']
