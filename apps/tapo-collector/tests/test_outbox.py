import json
from datetime import datetime, timezone
from datetime import timedelta

import pytest
import asyncio

from tapo_collector.model import Observation
from tapo_collector.adapters import ReadOnlyDevice
from tapo_collector.adapters import Query
from tapo_collector.store import Outbox
from tapo_collector.transport import UploadConfig, Uploader
from tapo_collector.wire import body_sha256, sign_headers, signing_bytes


def observation(n=1):
    return Observation(f"tapo:energy_daily:device:{n}", "device", n, "energy_daily", "2026-10-17T00:11:00Z", {"start": "2026-10-16T22:00:00Z", "end": "2026-10-17T22:00:00Z"}, {"energy_wh": 9})


def test_outbox_keeps_exact_immutable_bytes_and_ack_requires_hash(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    assert outbox.record(observation())
    assert not outbox.record(observation())
    [batch_id] = outbox.create_pending_batches()
    batch = outbox.pending()[0]
    body = bytes(batch["body"])
    assert json.loads(body)["batch_id"] == batch_id
    assert json.loads(body)["collector_generation"] == 1
    with pytest.raises(ValueError):
        outbox.mark_delivered(batch_id, "wrong")
    outbox.mark_delivered(batch_id, body_sha256(body))
    assert not outbox.pending()


def test_revisions_and_internal_liveness_are_persistent(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    assert outbox.next_revision("device", "energy_daily:day") == 1
    assert outbox.next_revision("device", "energy_daily:day") == 2
    outbox.set_diagnostic("internal_tick", "ok")
    status = outbox.status()
    assert status["collector_generation"] == 1
    assert status["last_internal_tick"] is not None
    assert status["time_sync"] == "unknown"


def test_time_sync_status_comes_from_host_status_file(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    status_path = tmp_path / "time-sync-status.json"
    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    status_path.write_text(json.dumps({"status": "synchronized", "checked_at": checked_at}), encoding="ascii")
    assert outbox.status()["time_sync"] == "synchronized"
    stale_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    status_path.write_text(json.dumps({"status": "synchronized", "checked_at": stale_at}), encoding="ascii")
    assert outbox.status()["time_sync"] == "unknown"
    status_path.write_text("invalid\n", encoding="ascii")
    assert outbox.status()["time_sync"] == "unknown"


def test_hmac_locks_method_path_timestamp_batch_and_exact_body():
    body = b'{"b":2,"a":1}'
    headers = sign_headers(collector_id="c", key_id="k", secret="secret", batch_id="b", body=body, now=datetime(2026, 10, 17, tzinfo=timezone.utc))
    assert headers.signature == sign_headers(collector_id="c", key_id="k", secret="secret", batch_id="b", body=body, now=datetime(2026, 10, 17, tzinfo=timezone.utc)).signature
    assert b"POST\n/v1/telemetry/tapo/batches" in signing_bytes(headers.timestamp, "b", body)
    archive_headers = sign_headers(
        collector_id="c",
        key_id="k",
        secret="secret",
        batch_id="a" * 64,
        body=body,
        now=datetime(2026, 10, 17, tzinfo=timezone.utc),
        path="/v1/telemetry/tapo/archives",
    )
    assert b"POST\n/v1/telemetry/tapo/archives" in signing_bytes(
        archive_headers.timestamp,
        "a" * 64,
        body,
        "/v1/telemetry/tapo/archives",
    )


def test_uploader_rejects_insecure_or_wrong_path(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    with pytest.raises(ValueError):
        Uploader(outbox, UploadConfig("http://example.test/nope", "key", "secret"))


def test_revised_closed_history_is_new_evidence_but_open_interval_is_not(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    device = ReadOnlyDevice("device", outbox)
    start = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    assert device.record_energy_history("energy_daily", {"entries": [{"start_date_time": start, "energy": 10}]}, timedelta(days=1)) == 1
    assert device.record_energy_history("energy_daily", {"entries": [{"start_date_time": start, "energy": 11}]}, timedelta(days=1)) == 1
    open_start = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    assert device.record_energy_history("energy_hourly", {"entries": [{"start_date_time": open_start, "energy": 2}]}, timedelta(hours=1)) == 0
    with outbox._connection() as con:
        rows = con.execute("select observation_id,query_revision from observations order by query_revision").fetchall()
    assert len(rows) == 2
    assert rows[0]["observation_id"] != rows[1]["observation_id"]
    assert [row["query_revision"] for row in rows] == [1, 2]


def test_pending_batch_survives_restart_with_exact_bytes(tmp_path):
    path = tmp_path / "collector.sqlite3"
    first = Outbox(path, "collector-1", "test")
    first.record(observation())
    first.create_pending_batches()
    original = bytes(first.pending()[0]["body"])
    restarted = Outbox(path, "collector-1", "test")
    recovered = restarted.pending()
    assert len(recovered) == 1
    assert bytes(recovered[0]["body"]) == original
    restarted.mark_delivered(recovered[0]["batch_id"], body_sha256(original))


def test_device_info_native_short_keys_are_mapped_to_receiver_allowlist(tmp_path):
    async def collect():
        outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
        device = ReadOnlyDevice("provider-1", outbox)
        await device.run(Query("device_info", None, lambda: value()))
        with outbox._connection() as con:
            return json.loads(con.execute("select payload from observations").fetchone()[0])["result"]
    async def value(): return {"device_id": "provider-1", "model": "P110", "hw_ver": "1.20", "fw_ver": "1.4.3", "ssid": "private", "mac": "private"}
    result = asyncio.run(collect())
    assert result == {"device_id": "provider-1", "model": "P110", "hardware_version": "1.20", "firmware_version": "1.4.3"}


def test_generation_reconcile_keeps_old_pending_archiveable_without_rewriting(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    outbox.record(observation())
    outbox.create_pending_batches()
    original = bytes(outbox.pending()[0]["body"])
    outbox.reconcile_generation(expected_old=1, new=2, receipt={"collector_id": "collector-1", "prior_generation": 1, "new_generation": 2, "generation": 2, "status": "reconciled"})
    assert outbox.collector_generation() == 2
    assert bytes(outbox.pending()[0]["body"]) == original
    with outbox._connection() as con:
        assert bytes(con.execute("select body from batches").fetchone()[0]) == original
    outbox.record(observation(2))
    outbox.create_pending_batches()
    assert any(json.loads(row["body"])["collector_generation"] == 2 for row in outbox.pending())


def test_operator_retry_quarantined_preserves_exact_batch_bytes(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    outbox.record(observation())
    [batch_id] = outbox.create_pending_batches()
    body = bytes(outbox.pending()[0]["body"])
    outbox.quarantine(batch_id, "old receiver failure")
    outbox.retry_quarantined(batch_id, "receiver fixed")
    retried = outbox.pending()[0]
    assert bytes(retried["body"]) == body
    assert retried["body_sha256"] == body_sha256(body)


def test_zero_observation_health_batch_is_immutable_and_bounded(tmp_path):
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    health = {"last_internal_tick": "2026-10-18T00:00:00Z", "offdevice_backup_updated_at": None, "offdevice_backup_healthy": False, "offdevice_backup_error": None, "spool_bytes": 0, "disk_free_bytes": 100, "time_sync": "unknown"}
    batch_id = outbox.create_health_batch(health)
    row = outbox.pending()[0]
    body = json.loads(row["body"])
    assert body["batch_id"] == batch_id
    assert body["observations"] == []
    assert body["health"] == health


def test_quarantined_batches_remain_visible_when_pending_is_zero(tmp_path):
    from tapo_collector.service import Service
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    assert outbox.status()["quarantined_batches"] == 0
    outbox.record(observation())
    [batch_id] = outbox.create_pending_batches()
    outbox.quarantine(batch_id, "receiver permanent status 400")
    assert outbox.status()["pending_batches"] == 0
    assert outbox.status()["quarantined_batches"] == 1
    service = Service(outbox, None, [], 10_000_000, 0)
    health = service.health_snapshot()
    assert health["quarantined_batches"] == 1
    health_id = outbox.create_health_batch(health)
    health_batch = next(batch for batch in outbox.pending() if batch["batch_id"] == health_id)
    assert json.loads(bytes(health_batch["body"]))["health"]["quarantined_batches"] == 1
    outbox.retry_quarantined(batch_id, "receiver fixed")
    assert outbox.status()["quarantined_batches"] == 0
    assert outbox.status()["pending_batches"] == 2
