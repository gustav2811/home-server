from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from .archive import extract_archive, export_delivered_batches, verify_archive
from .store import Outbox
from .transport import UploadConfig, Uploader, register_archive_manifest
from .service import Service
from .sentry import configure_from_environment, reporter


def _outbox(args: argparse.Namespace) -> Outbox:
    return Outbox(args.database, args.collector_id, args.collector_version)


def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"invalid timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise SystemExit("timestamp must include a timezone")
    return parsed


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
    archive_export = commands.add_parser("archive-export")
    archive_export.add_argument("--before", required=True)
    archive_export.add_argument("--output-dir", required=True)
    archive_export.add_argument("--collector-generation", type=int)
    archive_verify = commands.add_parser("archive-verify")
    archive_verify.add_argument("--archive", required=True)
    archive_verify.add_argument("--manifest", required=True)
    archive_verify.add_argument("--register", action="store_true")
    archive_restore = commands.add_parser("archive-restore")
    archive_restore.add_argument("--archive", required=True)
    archive_restore.add_argument("--manifest", required=True)
    archive_restore.add_argument("--destination", required=True)
    archive_register = commands.add_parser("archive-register")
    archive_register.add_argument("--archive", required=True)
    archive_register.add_argument("--manifest", required=True)
    archive_register.add_argument("--config", required=True)
    archive_clean = commands.add_parser("archive-clean")
    archive_clean.add_argument("--directory", required=True)
    archive_clean.add_argument("--before", required=True)
    archive_prune = commands.add_parser("archive-prune")
    archive_prune.add_argument("--before", required=True)
    archive_prune.add_argument("--archive-sha256", required=True)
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
        if args.command == "archive-export":
            result = export_delivered_batches(
                args.database,
                args.collector_id,
                args.output_dir,
                _timestamp(args.before),
                args.collector_generation,
            )
            summary = result.manifest.as_json()
            summary.pop("batches", None)
            print(
                json.dumps(
                    {
                        "status": "staged",
                        "archive": str(result.archive_path),
                        "manifest": str(result.manifest_path),
                        **summary,
                    },
                    sort_keys=True,
                )
            )
            return 0
        if args.command == "archive-verify":
            manifest = verify_archive(args.archive, args.manifest)
            if args.register:
                outbox.acquire_singleton()
                outbox.register_archive(manifest, args.archive)
            summary = manifest.as_json()
            summary.pop("batches", None)
            print(
                json.dumps(
                    {
                        "status": "verified",
                        "registered": args.register,
                        **summary,
                    },
                    sort_keys=True,
                )
            )
            return 0
        if args.command == "archive-restore":
            restored = extract_archive(args.archive, args.manifest, args.destination)
            print(json.dumps({"status": "restored", "batches": [str(path) for path in restored]}, sort_keys=True))
            return 0
        if args.command == "archive-register":
            manifest = verify_archive(args.archive, args.manifest).as_json()
            config = json.loads(Path(args.config).read_text(encoding="utf-8"))
            upload = config.get("upload") if isinstance(config, dict) else None
            if not isinstance(upload, dict):
                raise ValueError("collector config upload section is required")
            endpoint = upload.get("endpoint")
            key_id = upload.get("key_id")
            secret_file = upload.get("secret_file")
            if not all(isinstance(value, str) and value for value in (endpoint, key_id, secret_file)):
                raise ValueError("collector config upload fields are invalid")
            secret = Path(secret_file).read_text(encoding="utf-8").strip()
            if not secret:
                raise ValueError("archive registration secret file is empty")
            ack = register_archive_manifest(endpoint, key_id, secret, manifest)
            print(json.dumps({"status": "registered", "ack": ack}, sort_keys=True))
            return 0
        if args.command == "archive-clean":
            outbox.acquire_singleton()
            before = _timestamp(args.before)
            deleted: list[str] = []
            for manifest_path in sorted(Path(args.directory).glob("*.manifest.json")):
                archive_path = manifest_path.with_name(
                    f"{manifest_path.name.removesuffix('.manifest.json')}.jsonl.gz"
                )
                if not archive_path.is_file():
                    raise ValueError(f"archive payload is missing: {archive_path}")
                manifest = verify_archive(archive_path, manifest_path)
                if (
                    outbox.archive_verified(manifest.archive_sha256)
                    and _timestamp(manifest.cutoff) <= before
                ):
                    archive_path.unlink()
                    manifest_path.unlink()
                    deleted.extend([str(archive_path), str(manifest_path)])
            print(json.dumps({"status": "cleaned", "deleted": deleted}, sort_keys=True))
            return 0
        if args.command == "archive-prune":
            outbox.acquire_singleton()
            result = outbox.prune_archived_delivered(
                _timestamp(args.before).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                args.archive_sha256,
            )
            print(json.dumps({"status": "pruned", **result}, sort_keys=True))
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
