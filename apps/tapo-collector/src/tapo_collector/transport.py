from __future__ import annotations

import json
import random
import urllib.error
import urllib.request
from urllib.parse import urlparse, urlunparse
from dataclasses import dataclass

from .store import Outbox
from .wire import canonical_json, sign_headers
from .sentry import reporter


@dataclass(frozen=True)
class UploadConfig:
    endpoint: str
    key_id: str
    secret: str
    timeout_seconds: float = 20


ARCHIVE_PATH = "/v1/telemetry/tapo/archives"


class UploadConflictError(Exception):
    pass


class UploadPermanentError(Exception):
    pass


class UploadUnexpectedStatusError(Exception):
    pass


class UploadAcknowledgementError(Exception):
    pass


def register_archive_manifest(
    endpoint: str,
    key_id: str,
    secret: str,
    manifest: dict[str, object],
    timeout_seconds: float = 20,
) -> dict[str, object]:
    """Register one already R2-verified archive coverage manifest."""
    parsed = urlparse(endpoint)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise ValueError("endpoint must be HTTPS")
    archive_hash = manifest.get("archive_sha256")
    if not isinstance(archive_hash, str):
        raise ValueError("manifest archive hash is invalid")
    body = canonical_json(
        {
            "v": 1,
            "collector_id": manifest["collector_id"],
            "collector_generation": manifest["collector_generation"],
            "archive_sha256": manifest["archive_sha256"],
            "cutoff": manifest["cutoff"],
            "archive_bytes": manifest["archive_bytes"],
            "batch_count": manifest["batch_count"],
            "observation_count": manifest["observation_count"],
        }
    )
    target = urlunparse(parsed._replace(path=ARCHIVE_PATH, params="", query="", fragment=""))
    headers = sign_headers(
        collector_id=_required_manifest_text(manifest, "collector_id"),
        key_id=key_id,
        secret=secret,
        batch_id=archive_hash,
        body=body,
        path=ARCHIVE_PATH,
    ).as_http_headers()
    request = urllib.request.Request(target, body, headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status, raw = response.status, response.read(16 * 1024)
    except urllib.error.HTTPError as error:
        raise UploadUnexpectedStatusError(f"archive registration status {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise UploadUnexpectedStatusError("archive registration transport failed") from error
    if status != 200:
        raise UploadUnexpectedStatusError(f"archive registration status {status}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise UploadAcknowledgementError("archive registration acknowledgement is invalid JSON") from error
    if not isinstance(value, dict) or value.get("status") != "verified" or value.get("archive_sha256") != archive_hash:
        raise UploadAcknowledgementError("unexpected archive registration acknowledgement")
    return value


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


def _required_manifest_text(manifest: dict[str, object], key: str) -> str:
    value = manifest.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"manifest {key} is invalid")
    return value
