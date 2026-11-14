from __future__ import annotations

import urllib.error
import io
import pytest

from tapo_collector.sentry import Reporter, _redact_event, configure_from_environment, reset_for_tests
from tapo_collector.store import Outbox
from tapo_collector.transport import UploadConfig, Uploader


def test_redaction_preserves_exception_text_and_removes_ambient_data():
    event = {
        "request": {"url": "https://private.example/?token=secret"},
        "breadcrumbs": [{"message": "secret"}],
        "extra": {"password": "secret"},
        "contexts": {"runtime": {"secret": "secret"}},
        "exception": {"values": [{"type": "RuntimeError", "value": "password=secret", "stacktrace": {"frames": [{"vars": {"secret": "x"}, "context_line": "secret"}]}}]},
    }
    result = _redact_event(event)
    assert all(key not in result for key in ("request", "breadcrumbs", "extra", "contexts"))
    value = result["exception"]["values"][0]
    assert value["value"] == "password=secret"
    frame = value["stacktrace"]["frames"][0]
    assert "vars" not in frame
    assert "context_line" not in frame


def test_missing_dsn_disables_reporting(tmp_path):
    reset_for_tests()
    reporter = configure_from_environment({"SENTRY_DSN_FILE": str(tmp_path / "missing"), "COLLECTOR_VERSION": "x"})
    assert not reporter.enabled


def test_capture_is_rate_limited_by_operation_and_type(monkeypatch):
    import tapo_collector.sentry as sentry

    calls = []
    class Scope:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def clear(self): pass
        def set_tag(self, *args): pass
    monkeypatch.setattr(sentry.sentry_sdk, "push_scope", lambda: Scope())
    monkeypatch.setattr(sentry.sentry_sdk, "capture_exception", lambda exc: calls.append(exc))
    reporter = Reporter("https://public@example.ingest.sentry.io/1", "test", init=lambda **kwargs: None)
    reporter.capture_exception("upload", RuntimeError("secret"))
    reporter.capture_exception("upload", RuntimeError("secret again"))
    reporter.capture_exception("device", RuntimeError("allowed different operation"))
    assert len(calls) == 2


def test_expected_timeouts_are_not_reported(monkeypatch):
    import tapo_collector.sentry as sentry

    calls = []
    class Scope:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def clear(self): pass
        def set_tag(self, *args): pass

    monkeypatch.setattr(sentry.sentry_sdk, "push_scope", lambda: Scope())
    monkeypatch.setattr(sentry.sentry_sdk, "capture_exception", lambda exc: calls.append(exc))
    reporter = Reporter("https://public@example.ingest.sentry.io/1", "test", init=lambda **kwargs: None)

    reporter.capture_exception("device_query_device_info", TimeoutError())

    assert calls == []


def test_sdk_event_preserves_exception_text_and_removes_ambient_data():
    import sentry_sdk
    from sentry_sdk.transport import Transport
    import tapo_collector.sentry as sentry

    envelopes = []
    class CaptureTransport(Transport):
        def capture_envelope(self, envelope): envelopes.append(envelope)
    def init(**kwargs):
        kwargs["transport"] = CaptureTransport()
        sentry_sdk.init(**kwargs)
    reporter = Reporter("https://public@example.ingest.sentry.io/1", "test", init=init)
    try:
        raise RuntimeError("password=do-not-send")
    except RuntimeError as exc:
        reporter.capture_exception("device", exc)
    reporter.flush()
    assert envelopes
    payload = next(item.get_bytes() for item in envelopes[-1].items if item.type == "event")
    event = __import__("json").loads(payload)
    value = event["exception"]["values"][0]
    assert value["value"] == "password=do-not-send"
    assert value["stacktrace"]["frames"]
    assert b"password=do-not-send" in payload
    assert event["tags"] == {"component": "tapo-collector", "operation": "device"}
    assert "request" not in event and "breadcrumbs" not in event and "extra" not in event


def test_transport_reports_network_failures_without_breaking_retry(monkeypatch, tmp_path):
    import tapo_collector.transport as transport

    calls = []
    class FakeReporter:
        def capture_exception(self, operation, exc, device_kind=None): calls.append((operation, type(exc).__name__))
    monkeypatch.setattr(transport, "reporter", lambda: FakeReporter())
    store = Outbox(tmp_path / "collector.sqlite3", "collector", "test")
    store.create_health_batch({"time_sync": "unknown"})
    uploader = Uploader(store, UploadConfig("https://receiver.test/v1/telemetry/tapo/batches", "key", "secret"))
    monkeypatch.setattr(transport.urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(urllib.error.URLError("private details")))
    assert uploader.upload_pending() == 0
    assert calls == [("upload_transport", "URLError")]


@pytest.mark.parametrize("status,quarantined", [(401, 1), (409, 1), (503, 0)])
def test_http_failures_report_and_preserve_outbox(monkeypatch, tmp_path, status, quarantined):
    import tapo_collector.transport as transport
    calls = []
    class FakeReporter:
        def capture_exception(self, operation, exc, device_kind=None):
            calls.append(operation)
    monkeypatch.setattr(transport, "reporter", lambda: FakeReporter())
    store = Outbox(tmp_path / "collector.sqlite3", "collector", "test")
    store.create_health_batch({})
    def fail(*args, **kwargs):
        raise urllib.error.HTTPError("https://receiver.test", status, "private", {}, io.BytesIO(b"private response"))
    monkeypatch.setattr(transport.urllib.request, "urlopen", fail)
    uploader = Uploader(store, UploadConfig("https://receiver.test/v1/telemetry/tapo/batches", "key", "secret"))
    assert uploader.upload_pending() == 0
    assert calls == [f"upload_http_{status}"]
    assert store.status()["quarantined_batches"] == quarantined
    assert store.status()["pending_batches"] == 1 - quarantined
