from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

PATH = "/v1/telemetry/tapo/batches"
METHOD = "POST"


def canonical_json(value: Any) -> bytes:
    """The exact bytes stored and retried. Do not pretty-print or reserialize a batch."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def request_timestamp(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def signing_bytes(timestamp: str, batch_id: str, body: bytes, path: str = PATH) -> bytes:
    """v1 transport contract; the receiver must use this byte-for-byte construction."""
    return "\n".join((METHOD, path, timestamp, batch_id, body_sha256(body))).encode("utf-8")


def signature(secret: str, timestamp: str, batch_id: str, body: bytes, path: str = PATH) -> str:
    return hmac.new(secret.encode("utf-8"), signing_bytes(timestamp, batch_id, body, path), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class SignedHeaders:
    collector_id: str
    key_id: str
    timestamp: str
    batch_id: str
    signature: str

    def as_http_headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "User-Agent": "home-collector/0.1.0",
            "X-Collector-Id": self.collector_id,
            "X-Key-Id": self.key_id,
            "X-Request-Timestamp": self.timestamp,
            "X-Batch-Id": self.batch_id,
            "X-Signature": self.signature,
        }


def sign_headers(*, collector_id: str, key_id: str, secret: str, batch_id: str, body: bytes, now: datetime | None = None, path: str = PATH) -> SignedHeaders:
    timestamp = request_timestamp(now)
    return SignedHeaders(collector_id, key_id, timestamp, batch_id, signature(secret, timestamp, batch_id, body, path))
