from __future__ import annotations

import json
import random
import urllib.error
import urllib.request
from urllib.parse import urlparse
from dataclasses import dataclass

from .store import Outbox
from .wire import sign_headers
from .sentry import reporter


@dataclass(frozen=True)
class UploadConfig:
    endpoint: str
    key_id: str
    secret: str
    timeout_seconds: float = 20


class UploadConflictError(Exception):
    pass


class UploadPermanentError(Exception):
    pass


class UploadUnexpectedStatusError(Exception):
    pass


class UploadAcknowledgementError(Exception):
    pass


class Uploader:
    def __init__(self, outbox: Outbox, config: UploadConfig) -> None:
        self.outbox, self.config = outbox, config
        endpoint = urlparse(config.endpoint)
        if endpoint.path != "/v1/telemetry/tapo/batches" or (endpoint.scheme != "https" and endpoint.hostname not in {"localhost", "127.0.0.1"}):
            raise ValueError("endpoint must be HTTPS and use /v1/telemetry/tapo/batches")

    def upload_pending(self, max_batches: int | None = None) -> int:
        sent = 0
        for batch in self.outbox.pending()[:max_batches]:
            batch_id, body, expected_hash, attempts = batch["batch_id"], bytes(batch["body"]), batch["body_sha256"], int(batch["attempts"])
            headers = sign_headers(collector_id=self.outbox.collector_id, key_id=self.config.key_id, secret=self.config.secret, batch_id=batch_id, body=body).as_http_headers()
            request = urllib.request.Request(self.config.endpoint, body, headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                    status, raw = response.status, response.read(16 * 1024)
            except urllib.error.HTTPError as error:
                status, raw = error.code, error.read(16 * 1024)
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                reporter().capture_exception("upload_transport", error)
                self.outbox.retry_later(batch_id, self._backoff(attempts))
                continue
            if status == 409:
                reporter().capture_exception(f"upload_http_{status}", UploadConflictError())
                self.outbox.quarantine(batch_id, "receiver reported batch identity/hash conflict")
                continue
            if status in (400, 401, 403, 422):
                reporter().capture_exception(f"upload_http_{status}", UploadPermanentError())
                self.outbox.quarantine(batch_id, f"receiver permanent status {status}")
                continue
            if status != 200:
                reporter().capture_exception(f"upload_http_{status}", UploadUnexpectedStatusError())
                self.outbox.retry_later(batch_id, self._backoff(attempts))
                continue
            try:
                ack = json.loads(raw)
                if not isinstance(ack, dict):
                    raise ValueError("acknowledgement is not an object")
                if ack["status"] != "committed" or ack["batch_id"] != batch_id or ack["body_sha256"] != expected_hash:
                    raise ValueError("unexpected acknowledgement")
                self.outbox.mark_delivered(batch_id, expected_hash)
                sent += 1
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                reporter().capture_exception("upload_ack", error)
                self.outbox.retry_later(batch_id, self._backoff(attempts))
        return sent

    @staticmethod
    def _backoff(attempts: int) -> int:
        return min(15 * 60, int((2 ** min(attempts, 9)) + random.uniform(0, 5)))
