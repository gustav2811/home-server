from __future__ import annotations

import asyncio

from tapo_collector import service as service_module
from tapo_collector.adapters import ReadOnlyDevice
from tapo_collector.service import Service
from tapo_collector.store import Outbox

DEVICE_ID = "device-1"


class ExpiringBulb:
    """Rejects the first call after each session expiry, like a Tapo device does."""

    def __init__(self, refresh_fails: bool = False) -> None:
        self.expired = True
        self.refreshes = 0
        self.refresh_fails = refresh_fails

    async def refresh_session(self) -> None:
        self.refreshes += 1
        if self.refresh_fails:
            raise RuntimeError("login rejected")
        self.expired = False

    async def get_device_info(self) -> dict[str, object]:
        if self.expired:
            raise RuntimeError("SESSION_TIMEOUT")
        return {"device_id": DEVICE_ID, "model": "L530"}


    async def get_device_usage(self) -> dict[str, object]:
        return {"power_usage": {"today": 0}}


class RecordingReporter:
    def __init__(self) -> None:
        self.captured: list[str] = []

    def capture_exception(self, operation: str, exc: BaseException, device_kind: str | None = None) -> None:
        self.captured.append(operation)


def build(tmp_path, native: ExpiringBulb) -> Service:
    outbox = Outbox(tmp_path / "collector.sqlite3", "collector-1", "test")
    managed = {"kind": "l530", "reader": ReadOnlyDevice(DEVICE_ID, outbox), "native": native, "client": None, "ip": "192.168.10.19", "next_retry": 0.0, "failures": 0, "last_usage": 0.0, "last_history": 0.0}
    return Service(outbox, None, [managed], 2 * 1024**3, 1024**3)


def test_expired_session_is_refreshed_without_dropping_the_sample_or_alerting(tmp_path, monkeypatch):
    reporter = RecordingReporter()
    monkeypatch.setattr(service_module, "reporter", lambda: reporter)
    native = ExpiringBulb()
    service = build(tmp_path, native)

    collected = asyncio.run(service.collect_once())

    assert collected > 0
    assert native.refreshes == 1
    assert service.devices[0]["native"] is native
    assert reporter.captured == []


def test_a_failed_refresh_is_reported_and_the_device_reconnects_later(tmp_path, monkeypatch):
    reporter = RecordingReporter()
    monkeypatch.setattr(service_module, "reporter", lambda: reporter)
    native = ExpiringBulb(refresh_fails=True)
    service = build(tmp_path, native)

    collected = asyncio.run(service.collect_once())

    assert collected == 0
    assert reporter.captured == ["device_identity"]
    assert service.devices[0]["native"] is None
