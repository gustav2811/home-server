from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Observation:
    """An immutable native device result. Financial facts are never calculated here."""

    observation_id: str
    device_id: str
    query_revision: int
    method: str
    observed_at: str
    requested_interval: dict[str, str] | None
    result: dict[str, Any]

    def payload(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "device_id": self.device_id,
            "query_revision": self.query_revision,
            "method": self.method,
            "observed_at": self.observed_at,
            "requested_interval": self.requested_interval,
            "result": self.result,
        }
