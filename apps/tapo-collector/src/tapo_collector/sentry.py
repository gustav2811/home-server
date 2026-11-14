"""Opt-in, deliberately minimal Sentry reporting for the collector.

The collector handles credentials, device identifiers and provider payloads. This
module therefore creates a fresh, cleared scope for every event and keeps only
safe operational tags. Sentry is best-effort: a broken SDK or network must never
affect collection or upload.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import os
from pathlib import Path
import threading
import time
from typing import Any

import sentry_sdk


_RATE_LIMIT_SECONDS = 15 * 60
_MAX_RELEASE_LENGTH = 200
_reporter: "Reporter | None" = None
_EXPECTED_TRANSIENT_EXCEPTIONS = (TimeoutError,)


def _release(value: str | None) -> str:
    value = (value or "dev").strip() or "dev"
    if len(value) <= _MAX_RELEASE_LENGTH:
        return value
    return f"collector-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"


def _redact_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Keep exception text and stack traces, but remove ambient and frame-local data."""
    for key in ("breadcrumbs", "request", "extra", "contexts", "user", "transaction_info", "modules"):
        event.pop(key, None)
    exception = event.get("exception")
    if isinstance(exception, dict):
        values = exception.get("values")
        if isinstance(values, list):
            for value in values:
                if not isinstance(value, dict):
                    continue
                stacktrace = value.get("stacktrace")
                if isinstance(stacktrace, dict):
                    frames = stacktrace.get("frames")
                    if isinstance(frames, list):
                        for frame in frames:
                            if isinstance(frame, dict):
                                for key in ("vars", "pre_context", "post_context", "context_line"):
                                    frame.pop(key, None)
    return event


class Reporter:
    def __init__(self, dsn: str | None, release: str, init: Callable[..., Any] | None = None) -> None:
        self.enabled = bool(dsn)
        self.release = release
        self._last: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        if not self.enabled:
            return
        try:
            (init or sentry_sdk.init)(
                dsn=dsn,
                environment="production",
                release=release,
                send_default_pii=False,
                default_integrations=False,
                auto_enabling_integrations=False,
                traces_sample_rate=0.0,
                include_local_variables=False,
                before_send=_redact_event,
            )
        except Exception:
            self.enabled = False

    def _allowed(self, operation: str, exc_type: str) -> bool:
        now = time.monotonic()
        key = (operation, exc_type)
        with self._lock:
            previous = self._last.get(key)
            if previous is not None and now - previous < _RATE_LIMIT_SECONDS:
                return False
            self._last[key] = now
            # Keep the map bounded if an unexpected number of operation labels is
            # introduced in a future release.
            if len(self._last) > 256:
                oldest = sorted(self._last.items(), key=lambda item: item[1], reverse=True)[:256]
                self._last = dict(oldest)
            return True

    def capture_exception(self, operation: str, exc: BaseException, device_kind: str | None = None) -> None:
        if (
            not self.enabled
            or isinstance(exc, _EXPECTED_TRANSIENT_EXCEPTIONS)
            or not self._allowed(operation, type(exc).__name__)
        ):
            return
        try:
            with sentry_sdk.push_scope() as scope:
                scope.clear()
                scope.set_tag("component", "tapo-collector")
                scope.set_tag("operation", operation)
                if device_kind in {"p110", "l530"}:
                    scope.set_tag("device_kind", device_kind)
                sentry_sdk.capture_exception(exc)
        except Exception:
            return

    def capture_message(self, message: str, operation: str = "sentry_test") -> str | None:
        if not self.enabled or not self._allowed(operation, "Message"):
            return None
        try:
            with sentry_sdk.push_scope() as scope:
                scope.clear()
                scope.set_tag("component", "tapo-collector")
                scope.set_tag("operation", operation)
                return sentry_sdk.capture_message(message)
        except Exception:
            return None

    def flush(self, timeout: float = 2.0) -> None:
        if not self.enabled:
            return
        try:
            sentry_sdk.flush(timeout=timeout)
        except Exception:
            return


def configure_from_environment(environ: dict[str, str] | None = None) -> Reporter:
    global _reporter
    env = environ if environ is not None else os.environ
    dsn: str | None = None
    path = env.get("SENTRY_DSN_FILE", "").strip()
    if path:
        try:
            dsn = Path(path).read_text(encoding="utf-8").strip() or None
        except (OSError, UnicodeError):
            dsn = None
    _reporter = Reporter(dsn, _release(env.get("COLLECTOR_VERSION")))
    return _reporter


def reporter() -> Reporter:
    global _reporter
    if _reporter is None:
        _reporter = Reporter(None, _release(os.environ.get("COLLECTOR_VERSION")))
    return _reporter


def reset_for_tests() -> None:
    global _reporter
    _reporter = None
