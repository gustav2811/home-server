from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Any, Awaitable, Callable

from .model import Observation
from .store import Outbox


def observation_identity(device_id: str, method: str, observed_at: str, requested_interval: dict[str, str] | None, result: dict[str, Any]) -> str:
    stable = json.dumps([device_id, method, observed_at, requested_interval, result], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"tapo:{method}:{device_id}:{hashlib.sha256(stable.encode()).hexdigest()[:24]}"


@dataclass(frozen=True)
class Query:
    method: str
    interval: dict[str, str] | None
    call: Callable[[], Awaitable[Any]]


class ReadOnlyDevice:
    """Serializes only explicitly supplied getter calls. It has no mutation API."""
    def __init__(self, device_id: str, outbox: Outbox) -> None:
        self.device_id, self.outbox, self._lock = device_id, outbox, asyncio.Lock()

    async def run(self, query: Query, timeout: float = 15) -> Observation:
        async with self._lock:
            revision_key = f"{query.method}:{json.dumps(query.interval, sort_keys=True, separators=(',', ':'))}"
            revision = self.outbox.next_revision(self.device_id, revision_key)
            observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            value = await asyncio.wait_for(query.call(), timeout=timeout)
            result = normalise_native_result(value)
            if query.method == "device_info":
                # Evidence only: do not spool LAN topology, MAC, SSID, IP, or session fields.
                result = {
                    "device_id": result.get("device_id", result.get("deviceId", result.get("device_id_hash"))),
                    "model": result.get("model", result.get("device_model")),
                    "hardware_version": result.get("hardware_version", result.get("hw_ver")),
                    "firmware_version": result.get("firmware_version", result.get("fw_ver")),
                }
                result = {key: value for key, value in result.items() if value is not None}
            if query.method == "energy_today":
                # Native P110 uses Wh. Preserve only the receiver's allowlisted energy shape.
                energy = result.get("today_energy")
                if energy is not None:
                    local = datetime.now(ZoneInfo("Africa/Johannesburg"))
                    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
                    end = start + timedelta(days=1)
                    result = {"energy_wh": energy, "period_start": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "period_end": end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
            elif query.method == "device_usage":
                local = datetime.now(ZoneInfo("Africa/Johannesburg"))
                start = local.replace(hour=0, minute=0, second=0, microsecond=0)
                power = result.get("power_usage", {})
                today = power.get("today") if isinstance(power, dict) else None
                if today is None and isinstance(power, dict):
                    today = power.get("today_wh", power.get("today_energy"))
                result = {"power_usage": {"today_wh": today}, "period_start": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "period_end": (start + timedelta(days=1)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
            elif query.method == "power_history":
                entries = []
                for item in result.get("entries", []):
                    if isinstance(item, dict):
                        entries.append({key: item.get(key) for key in ("start_date_time", "power") if key in item})
                result = {"entries": entries, "period_start": query.interval["start"] if query.interval else None, "period_end": query.interval["end"] if query.interval else None}
            observation = Observation(observation_identity(self.device_id, query.method, observed_at, query.interval, result), self.device_id, revision, query.method, observed_at, query.interval, result)
            self.outbox.record(observation)
            return observation

    def record_energy_history(self, method: str, value: Any, resolution: timedelta) -> int:
        """Split provider history into independently revisioned interval facts."""
        raw = normalise_native_result(value)
        count = 0
        for entry in raw.get("entries", []):
            start_value, energy = entry.get("start_date_time"), entry.get("energy")
            if start_value is None or energy is None:
                continue
            start = datetime.fromisoformat(str(start_value).replace("Z", "+00:00")).astimezone(timezone.utc)
            end = start + resolution
            if end > datetime.now(timezone.utc):
                continue  # future placeholders and incomplete current intervals are not closed facts
            interval = {"start": start.isoformat().replace("+00:00", "Z"), "end": end.isoformat().replace("+00:00", "Z")}
            revision = self.outbox.next_revision(self.device_id, f"{method}:{interval['start']}")
            # Provider revisions need distinct immutable evidence. The receiver derives the
            # stable reading identity from device/method/interval and selects this revision.
            identity = f"tapo:energy:{self.device_id}:{'day' if resolution.days else 'hour'}:{start.date() if resolution.days else interval['start']}:revision:{revision}"
            observation = Observation(identity, self.device_id, revision, method, datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), interval, {"energy_wh": energy, "period_start": interval["start"], "period_end": interval["end"]})
            self.outbox.record(observation)
            count += 1
        return count


def normalise_native_result(value: Any) -> dict[str, Any]:
    """Convert typed Tapo results to JSON without retaining a live session or credentials."""
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    elif hasattr(value, "__dict__"):
        value = vars(value)
    if not isinstance(value, dict):
        raise TypeError("Tapo getter result must be a mapping-like value")
    return json.loads(json.dumps(value, default=str))
