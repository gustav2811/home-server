"""Long-running, read-only polling loop. The config contains paths to secrets, never values."""
from __future__ import annotations

import asyncio
import ipaddress
import signal
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .adapters import Query, ReadOnlyDevice, normalise_native_result
from .store import Outbox
from .transport import UploadConfig, Uploader
from .sentry import reporter


# Home Assistant polls the same devices. A device keeps one session, so each client's login
# invalidates the other's and the next request fails to decrypt. That is contention, not a fault.
CONTENTION_MARKER = "Decryption error"
CONTENTION_DELAY_SECONDS = 1.5
# Report identity failures only once they persist; a single contended tick recovers on its own.
IDENTITY_REPORT_AFTER = 3


def is_session_contention(exc: BaseException) -> bool:
    return CONTENTION_MARKER in str(exc)


async def with_session_refresh(native, action):
    """Run a getter; if the device dropped the session, log in again and retry.

    Tapo devices expire sessions on their own, and another client logging in drops
    ours. Both are routine, so only a failure that survives the refresh is an error.
    If the retry itself loses the session to the other client, wait briefly and try
    once more; other failures (timeouts, rejected logins) are not retried again.
    """
    try:
        return await action()
    except Exception:
        await native.refresh_session()
    try:
        return await action()
    except Exception as exc:
        if not is_session_contention(exc):
            raise
    await asyncio.sleep(CONTENTION_DELAY_SECONDS)
    await native.refresh_session()
    return await action()


class Service:
    def __init__(self, outbox: Outbox, uploader: Uploader | None, devices: list[tuple[str, ReadOnlyDevice, object]], spool_max_bytes: int, disk_margin_bytes: int, upload_batch_limit: int = 10, upload_interval_seconds: float = 2) -> None:
        self.devices, self.outbox, self.uploader = devices, outbox, uploader
        self.spool_max_bytes = spool_max_bytes
        self.disk_margin_bytes = disk_margin_bytes
        if not 1 <= upload_batch_limit <= 100:
            raise ValueError("upload_batch_limit must be between 1 and 100")
        if not 0.1 <= upload_interval_seconds <= 60:
            raise ValueError("upload_interval_seconds must be between 0.1 and 60")
        self.upload_batch_limit = upload_batch_limit
        self.upload_interval_seconds = upload_interval_seconds
        self.last_heartbeat = 0.0
        self.completed_schedules: set[str] = set()

    @classmethod
    async def create(cls, outbox: Outbox, config_path: str) -> "Service":
        config = json.loads(Path(config_path).read_text())
        outbox.acquire_singleton()
        if not isinstance(config.get("devices"), list) or not config["devices"]:
            raise ValueError("config requires at least one device")
        from tapo import ApiClient
        user = Path(config["tapo_username_file"]).read_text().strip()
        password = Path(config["tapo_password_file"]).read_text().strip()
        client = ApiClient(user, password, timeout_s=config.get("timeout_seconds", 15))
        devices = []
        for item in config["devices"]:
            if set(item) != {"kind", "ip", "device_id"} or item["kind"] not in {"p110", "l530"} or not item["device_id"]:
                raise ValueError("each device requires kind p110/l530, IP, and enrolled device_id")
            ipaddress.ip_address(item["ip"])
            try:
                native = await getattr(client, item["kind"])(item["ip"])
                devices.append({"kind": item["kind"], "reader": ReadOnlyDevice(item["device_id"], outbox), "native": native, "client": client, "ip": item["ip"], "next_retry": 0.0, "failures": 0, "last_usage": 0.0, "last_history": 0.0})
            except Exception as exc:
                reporter().capture_exception("device_connect", exc, item["kind"])
                outbox.set_diagnostic(f"device_error:{item['device_id']}", type(exc).__name__)
                devices.append({"kind": item["kind"], "reader": ReadOnlyDevice(item["device_id"], outbox), "native": None, "client": client, "ip": item["ip"], "next_retry": 0.0, "failures": 1, "last_usage": 0.0, "last_history": 0.0})
        upload = config.get("upload")
        uploader = None if not upload else Uploader(outbox, UploadConfig(upload["endpoint"], upload["key_id"], Path(upload["secret_file"]).read_text().strip()))
        return cls(
            outbox, uploader, devices,
            int(config.get("spool_max_bytes", 2 * 1024 * 1024 * 1024)),
            int(config.get("disk_safety_margin_bytes", 1024 * 1024 * 1024)),
            int(config.get("upload_batch_limit", 10)),
            float(config.get("upload_interval_seconds", 2)),
        )

    async def collect_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        status = self.outbox.status()
        used = int(status["spool_bytes"])
        utilization = used / self.spool_max_bytes
        self.outbox.set_diagnostic("spool_utilization", f"{utilization:.3f}")
        if utilization >= 0.9: self.outbox.set_diagnostic("spool", "critical")
        elif utilization >= 0.7: self.outbox.set_diagnostic("spool", "warning")
        if used >= self.spool_max_bytes or int(status["disk_free_bytes"]) < self.disk_margin_bytes:
            self.outbox.set_diagnostic("coverage_gap", "collection_paused_spool_or_disk_safety")
            return 0
        local = now.astimezone(ZoneInfo("Africa/Johannesburg"))
        monotonic = time.monotonic()
        count = 0
        for managed in self.devices:
            kind, device, native = managed["kind"], managed["reader"], managed["native"]
            if native is None:
                if monotonic < managed["next_retry"]: continue
                try:
                    native = await getattr(managed["client"], kind)(managed["ip"])
                    managed["native"], managed["failures"] = native, 0
                except Exception as exc:
                    reporter().capture_exception("device_reconnect", exc, kind)
                    managed["failures"] += 1
                    managed["next_retry"] = monotonic + min(900, 2 ** min(managed["failures"], 9))
                    self.outbox.set_diagnostic(f"device_error:{device.device_id}", type(exc).__name__)
                    continue
            try:
                identity = normalise_native_result(await with_session_refresh(native, native.get_device_info))
                actual_id = next((str(identity[key]) for key in ("device_id", "deviceId", "device_id_hash") if identity.get(key)), None)
                managed["identity_failures"] = 0
                if actual_id != device.device_id:
                    self.outbox.set_diagnostic(f"device_error:{device.device_id}", "wrong_device_id")
                    continue
            except Exception as exc:
                managed["identity_failures"] = managed.get("identity_failures", 0) + 1
                if managed["identity_failures"] >= IDENTITY_REPORT_AFTER:
                    reporter().capture_exception("device_identity", exc, kind)
                self.outbox.set_diagnostic(f"device_error:{device.device_id}", type(exc).__name__)
                managed["native"] = None
                continue
            queries = [Query("device_info", None, native.get_device_info)]
            if kind == "p110":
                queries += [Query("current_power", None, native.get_current_power)]
                if monotonic - managed["last_usage"] >= 300:
                    queries += [Query("energy_today", None, native.get_energy_usage)]
                    managed["last_usage"] = monotonic
            elif monotonic - managed["last_usage"] >= 300:
                queries += [Query("device_usage", None, native.get_device_usage)]
                managed["last_usage"] = monotonic
            for query in queries:
                try:
                    await with_session_refresh(native, lambda query=query: device.run(query))
                    count += 1
                except Exception as exc:
                    reporter().capture_exception(f"device_query_{query.method}", exc, kind)
                    self.outbox.set_diagnostic(f"device_error:{device.device_id}", type(exc).__name__)
                    managed["native"] = None
                    managed["failures"] += 1
                    managed["next_retry"] = monotonic + min(900, 2 ** min(managed["failures"], 9))
                    break
            if kind == "p110" and monotonic - managed["last_history"] >= 900:
                try:
                    from tapo.requests import EnergyDataInterval, PowerDataInterval
                    end = local.date()
                    start = end - timedelta(days=1)
                    history = await with_session_refresh(native, lambda: native.get_energy_data(EnergyDataInterval.Hourly, start, end))
                    count += device.record_energy_history("energy_hourly", history, timedelta(hours=1))
                    # Keep provider `None` entries intact: missing history is not zero power.
                    power_start = now - timedelta(hours=12)
                    power_query = Query("power_history", {"start": power_start.isoformat().replace("+00:00", "Z"), "end": now.isoformat().replace("+00:00", "Z")}, lambda: native.get_power_data(PowerDataInterval.Every5Minutes, power_start, now))
                    await with_session_refresh(native, lambda: device.run(power_query))
                    count += 1
                    managed["last_history"] = monotonic
                except Exception as exc:
                    reporter().capture_exception("device_history", exc, kind)
                    self.outbox.set_diagnostic(f"device_error:{device.device_id}", type(exc).__name__)
            # Daily API requires a quarter start. Close yesterday after SAST 00:10,
            # then re-read seven closed days at 08:00 for provider revisions.
            close_key = f"close:{local.date()}"
            recheck_key = f"recheck:{local.date()}"
            due_close = (local.hour > 0 or local.minute >= 10) and not self.outbox.diagnostic(close_key)
            due_recheck = local.hour >= 8 and not self.outbox.diagnostic(recheck_key)
            if kind == "p110" and (due_close or due_recheck):
                try:
                    from tapo.requests import EnergyDataInterval
                    quarter = date(local.year, ((local.month - 1) // 3) * 3 + 1, 1)
                    quarters = {quarter}
                    oldest = local.date() - timedelta(days=7)
                    quarters.add(date(oldest.year, ((oldest.month - 1) // 3) * 3 + 1, 1))
                    for quarter_start in quarters:
                        history = await with_session_refresh(native, lambda quarter_start=quarter_start: native.get_energy_data(EnergyDataInterval.Daily, quarter_start))
                        count += device.record_energy_history("energy_daily", history, timedelta(days=1))
                    if due_close: self.outbox.set_diagnostic(close_key, "done")
                    if due_recheck: self.outbox.set_diagnostic(recheck_key, "done")
                except Exception as exc:
                    reporter().capture_exception("device_daily_history", exc, kind)
                    self.outbox.set_diagnostic(f"device_error:{device.device_id}", type(exc).__name__)
        health = self.health_snapshot()
        made = self.outbox.create_pending_batches(health=health)
        if not made and monotonic - self.last_heartbeat >= 120:
            self.outbox.create_health_batch(health)
            self.last_heartbeat = monotonic
        self.outbox.set_diagnostic("internal_tick", "ok")
        return count

    def health_snapshot(self) -> dict[str, object]:
        status = self.outbox.status()
        return {
            key: status.get(key)
            for key in (
                "last_internal_tick",
                "offdevice_backup_updated_at",
                "offdevice_backup_healthy",
                "offdevice_backup_error",
                "verified_archive_count",
                "last_verified_archive_at",
                "spool_bytes",
                "disk_free_bytes",
                "time_sync",
                "quarantined_batches",
            )
        }

    async def run(self) -> None:
        stopping = asyncio.Event()
        loop = asyncio.get_running_loop()
        for value in (signal.SIGTERM, signal.SIGINT):
            try: loop.add_signal_handler(value, stopping.set)
            except NotImplementedError: pass
        async def liveness() -> None:
            while not stopping.is_set():
                self.outbox.set_diagnostic("internal_tick", "running")
                try: await asyncio.wait_for(stopping.wait(), timeout=30)
                except TimeoutError: pass
        async def upload_loop() -> None:
            # One in-flight HTTP request at a time keeps spool access bounded;
            # draining is independent of the slower device polling cadence.
            while not stopping.is_set():
                if self.uploader:
                    try:
                        await asyncio.to_thread(self.uploader.upload_pending, self.upload_batch_limit)
                    except Exception as exc:
                        reporter().capture_exception("upload_loop", exc)
                        self.outbox.set_diagnostic("upload_error", type(exc).__name__)
                try: await asyncio.wait_for(stopping.wait(), timeout=self.upload_interval_seconds)
                except TimeoutError: pass
        async def diagnostics_loop() -> None:
            # Export is optional and independent of collection/upload scheduling.
            from .diagnostics import publish
            directory = os.environ.get("COLLECTOR_DIAGNOSTICS_DIRECTORY")
            while directory and not stopping.is_set():
                await asyncio.to_thread(publish, self.outbox, directory)
                try: await asyncio.wait_for(stopping.wait(), timeout=60)
                except TimeoutError: pass
        diagnostics = asyncio.create_task(diagnostics_loop())
        ticker = asyncio.create_task(liveness())
        uploader = asyncio.create_task(upload_loop())
        try:
            while not stopping.is_set():
                await self.collect_once()
                try: await asyncio.wait_for(stopping.wait(), timeout=60)
                except TimeoutError: pass
        finally:
            stopping.set()
            await asyncio.gather(ticker, uploader, diagnostics)
