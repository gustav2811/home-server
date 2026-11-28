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


def test_a_failed_refresh_is_reported_only_once_it_persists(tmp_path, monkeypatch):
    reporter = RecordingReporter()
    monkeypatch.setattr(service_module, "reporter", lambda: reporter)
    native = ExpiringBulb(refresh_fails=True)
    service = build(tmp_path, native)

    for tick in range(1, service_module.IDENTITY_REPORT_AFTER + 1):
        service.devices[0]["native"] = native  # stands in for the next tick's reconnect
        assert asyncio.run(service.collect_once()) == 0
        assert service.devices[0]["native"] is None
        expected = ["device_identity"] if tick == service_module.IDENTITY_REPORT_AFTER else []
        assert reporter.captured == expected


class ContendedBulb(ExpiringBulb):
    """Another client keeps logging in, so the first `contended` calls fail to decrypt."""

    def __init__(self, contended: int) -> None:
        super().__init__()
        self.expired = False
        self.contended = contended

    async def refresh_session(self) -> None:
        self.refreshes += 1

    async def get_device_info(self) -> dict[str, object]:
        if self.contended > 0:
            self.contended -= 1
            raise RuntimeError("Other(Decryption error: Error)")
        return {"device_id": DEVICE_ID, "model": "L530"}


def test_session_contention_is_retried_after_a_pause_without_alerting(tmp_path, monkeypatch):
    reporter = RecordingReporter()
    monkeypatch.setattr(service_module, "reporter", lambda: reporter)
    monkeypatch.setattr(service_module, "CONTENTION_DELAY_SECONDS", 0)
    native = ContendedBulb(contended=2)
    service = build(tmp_path, native)

    collected = asyncio.run(service.collect_once())

    assert collected > 0
    assert native.refreshes == 2
    assert service.devices[0]["native"] is native
    assert reporter.captured == []


def test_non_contention_errors_are_not_retried_a_second_time(tmp_path):
    calls = []

    class Native:
        async def refresh_session(self):
            calls.append("refresh")

    async def action():
        calls.append("call")
        raise TimeoutError("device did not answer")

    try:
        asyncio.run(service_module.with_session_refresh(Native(), action))
    except TimeoutError:
        pass
    assert calls == ["call", "refresh", "call"]


def test_one_contended_tick_recovers_and_resets_the_failure_count(tmp_path, monkeypatch):
    reporter = RecordingReporter()
    monkeypatch.setattr(service_module, "reporter", lambda: reporter)
    monkeypatch.setattr(service_module, "CONTENTION_DELAY_SECONDS", 0)
    native = ContendedBulb(contended=3)  # survives all three attempts on the first tick
    service = build(tmp_path, native)

    assert asyncio.run(service.collect_once()) == 0
    assert service.devices[0]["identity_failures"] == 1
    service.devices[0]["native"] = native
    assert asyncio.run(service.collect_once()) > 0
    assert service.devices[0]["identity_failures"] == 0
    assert reporter.captured == []
