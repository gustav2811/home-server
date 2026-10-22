from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from .store import Outbox
from .transport import UploadConfig, Uploader
from .service import Service
from .sentry import configure_from_environment, reporter


def _outbox(args: argparse.Namespace) -> Outbox:
    return Outbox(args.database, args.collector_id, args.collector_version)


def main() -> int:
    parser = argparse.ArgumentParser(prog="collector")
    parser.add_argument("--database", default=os.environ.get("COLLECTOR_DATABASE", "/data/collector.sqlite3"))
    parser.add_argument("--collector-id", default=os.environ.get("COLLECTOR_ID"), required=os.environ.get("COLLECTOR_ID") is None)
    parser.add_argument("--collector-version", default=os.environ.get("COLLECTOR_VERSION", "dev"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status").add_argument("--json", action="store_true", default=True)
    commands.add_parser("healthcheck")
    upload = commands.add_parser("upload")
    upload.add_argument("--endpoint", default=os.environ.get("TELEMETRY_ENDPOINT"), required=os.environ.get("TELEMETRY_ENDPOINT") is None)
    upload.add_argument("--key-id", default=os.environ.get("TELEMETRY_KEY_ID"), required=os.environ.get("TELEMETRY_KEY_ID") is None)
    upload.add_argument("--secret-file", default=os.environ.get("TELEMETRY_SECRET_FILE"), required=os.environ.get("TELEMETRY_SECRET_FILE") is None)
    run = commands.add_parser("run")
    run.add_argument("--config", required=True)
    once = commands.add_parser("collect-once")
    once.add_argument("--config", required=True)
    reconcile = commands.add_parser("reconcile-generation")
    reconcile.add_argument("--expected-old", type=int, required=True)
    reconcile.add_argument("--new", type=int, required=True)
    reconcile.add_argument("--server-receipt", required=True)
    retry = commands.add_parser("retry-quarantined")
    retry.add_argument("--batch-id", required=True)
    retry.add_argument("--reason", required=True)
    commands.add_parser("sentry-test")
    args = parser.parse_args()
    if args.command == "sentry-test":
        sentry = configure_from_environment()
        try:
            if not sentry.enabled:
                print(json.dumps({"sentry": "disabled"}))
                return 2
            event_id = sentry.capture_message("collector Sentry smoke test")
            sentry.flush()
            print(json.dumps({"sentry": "sent", "event_id": event_id}))
            return 0 if event_id else 1
        finally:
            sentry.flush()
    if args.command == "status":
        outbox = _outbox(args)
        print(json.dumps(outbox.status(), sort_keys=True))
        return 0
    if args.command == "healthcheck":
        outbox = _outbox(args)
        tick = outbox.status()["last_internal_tick"]
        if not tick:
            return 1
        age = datetime.now(timezone.utc) - datetime.fromisoformat(str(tick).replace("Z", "+00:00"))
        # Long history passes may make several bounded device calls; liveness is
        # deliberately independent of LAN/WAN success to avoid restart loops.
        return 0 if age.total_seconds() <= 300 else 1
    sentry = configure_from_environment()
    try:
        outbox = _outbox(args)
        if args.command == "reconcile-generation":
            outbox.acquire_singleton()
            receipt = json.loads(Path(args.server_receipt).read_text(encoding="utf-8"))
            outbox.reconcile_generation(expected_old=args.expected_old, new=args.new, receipt=receipt)
            print(json.dumps({"collector_generation": outbox.collector_generation(), "old_evidence": "pending_archive_only_retained_for_forward_repair"}))
            return 0
        if args.command == "retry-quarantined":
            outbox.acquire_singleton()
            outbox.retry_quarantined(args.batch_id, args.reason)
            print(json.dumps({"batch_id": args.batch_id, "status": "pending", "immutable_body": True}))
            return 0
        if args.command in {"run", "collect-once"}:
            async def execute() -> int:
                service = await Service.create(outbox, args.config)
                if args.command == "run":
                    await service.run()
                    return 0
                return await service.collect_once()
            if args.command == "run":
                asyncio.run(execute())
            else:
                print(json.dumps({"durable_observations": asyncio.run(execute())}))
            return 0
        secret = Path(args.secret_file).read_text(encoding="utf-8").strip()
        if not secret:
            raise SystemExit("upload secret file is empty")
        print(json.dumps({"uploaded_batches": Uploader(outbox, UploadConfig(args.endpoint, args.key_id, secret)).upload_pending()}))
        return 0
    except Exception as exc:
        sentry.capture_exception("cli", exc)
        raise
    finally:
        sentry.flush()


if __name__ == "__main__":
    raise SystemExit(main())
