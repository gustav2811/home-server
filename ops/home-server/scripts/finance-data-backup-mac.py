#!/usr/bin/env python3
"""Create an encrypted finance-data recovery point and verify the R2 copy."""

from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.request import urlopen

HOST = "aws-1-eu-west-1.pooler.supabase.com"
ROLE = "postgres.irykogsfzzoexmnnthgc"
BUCKET = "home-collector-backups"
ACCOUNT_BUCKETS = (BUCKET, "investments-ingest", "investments-classifier-models")
R2_WARNING_BYTES = 6_000_000_000
R2_CRITICAL_BYTES = 7_000_000_000
CA_BLOBS = (
    "bb81be6980c90343c56501375897767f80399207",
    "cbc3299123ef6475424adf0695c5c11fcb68e32a",
)
ROOT = Path(__file__).resolve().parents[3]
IDENTITY = Path.home() / ".config/home-collector/identity.txt"


def cli_ca_bundle() -> bytes:
    certificates = []
    for blob in CA_BLOBS:
        url = f"https://api.github.com/repos/supabase/cli/git/blobs/{blob}"
        with urlopen(url, timeout=15) as response:
            source = base64.b64decode(json.load(response)["content"])
        matches = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", source, re.S)
        if not matches:
            raise RuntimeError("Supabase CLI CA source contains no certificates")
        certificates.extend(matches)
    return b"\n".join(certificates) + b"\n"


def digest(path: Path) -> str:
    sha256 = hashlib.sha256()
    with path.open("rb") as artifact:
        for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def account_storage_upper_bound(wrangler: str) -> int:
    units = {"B": 1, "kB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}
    total = 0
    for bucket in ACCOUNT_BUCKETS:
        info = subprocess.check_output(
            [wrangler, "r2", "bucket", "info", bucket], text=True, timeout=30,
        )
        size = re.search(r"^bucket_size:\s+([0-9]+(?:\.[0-9]+)?)\s+(B|kB|MB|GB|TB)\s*$", info, re.M)
        if not size:
            raise RuntimeError(f"Unable to read R2 size for {bucket}")
        amount, unit = size.groups()
        decimal_places = len(amount.partition(".")[2])
        # Wrangler displays a rounded value. Budget with a whole display unit
        # of precision above its displayed reading.
        total += int((float(amount) + 10**-decimal_places) * units[unit])
    return total


def main() -> None:
    os.umask(0o077)
    recipient = subprocess.check_output(["age-keygen", "-y", str(IDENTITY)], text=True).strip()
    password = subprocess.check_output(
        ["security", "find-generic-password", "-s", "supabase-finance-data-postgres", "-a", ROLE, "-w"],
        text=True, timeout=30,
    ).removesuffix("\n")
    if not password or "\n" in password:
        raise ValueError("Keychain did not return a single database password")
    wrangler_path = str(ROOT / "node_modules/.bin/wrangler")
    wrangler = [wrangler_path, "r2", "object"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    object_name = f"{BUCKET}/supabase-recovery/daily/finance-data-{stamp}.dump.age"

    with tempfile.TemporaryDirectory(prefix="finance-data-backup-") as folder:
        work = Path(folder)
        (work / "supabase.crt").write_bytes(cli_ca_bundle())
        escaped = password.replace("\\", "\\\\").replace(":", "\\:")
        passfile = work / "pgpass"
        passfile.write_text(f"{HOST}:5432:postgres:{ROLE}:{escaped}\n")

        archive = work / "backup.dump.age"
        dump_command = [
            "docker", "run", "--rm", "-v", f"{work}:/run/db-connect:ro",
            "-e", "PGPASSFILE=/run/db-connect/pgpass",
            "-e", "PGSSLMODE=verify-full", "-e", "PGSSLROOTCERT=/run/db-connect/supabase.crt",
            "-e", "PGCONNECT_TIMEOUT=10", "postgres:17-alpine",
            "pg_dump", "-w", "-Fc", "--lock-wait-timeout=5s", "-h", HOST, "-U", ROLE, "postgres",
        ]
        with archive.open("xb") as output, subprocess.Popen(dump_command, stdout=subprocess.PIPE) as dump:
            encrypted = subprocess.run(["age", "-r", recipient], stdin=dump.stdout, stdout=output)
            dump.stdout.close()
            if dump.wait() or encrypted.returncode:
                raise RuntimeError("Database dump or encryption failed")
        passfile.unlink()

        projected_bytes = account_storage_upper_bound(wrangler_path) + archive.stat().st_size
        if projected_bytes >= R2_CRITICAL_BYTES:
            raise RuntimeError(f"Projected R2 account storage exceeds the critical budget: {projected_bytes} bytes")

        roundtrip = work / "verified.dump.age"
        subprocess.run(wrangler + ["put", object_name, "--remote", "--file", str(archive)], check=True)
        subprocess.run(wrangler + ["get", object_name, "--remote", "--file", str(roundtrip)], check=True)
        sha256 = digest(archive)
        if digest(roundtrip) != sha256:
            raise RuntimeError("R2 backup digest mismatch")

        # Check both the PostgreSQL archive header and the complete authenticated
        # encrypted stream, which pg_restore --list does not consume by itself.
        with subprocess.Popen(["age", "-d", "-i", str(IDENTITY), str(roundtrip)], stdout=subprocess.PIPE) as decrypted:
            listing = subprocess.run(
                ["docker", "run", "--rm", "-i", "--network", "none", "postgres:17-alpine", "pg_restore", "--list"],
                stdin=decrypted.stdout, stdout=subprocess.DEVNULL,
            )
            while decrypted.stdout.read(1024 * 1024):
                pass
            if decrypted.wait() or listing.returncode:
                raise RuntimeError("R2 archive decryption or PostgreSQL catalog check failed")
        print(json.dumps({
            "object": object_name, "bytes": archive.stat().st_size, "sha256": sha256,
            "projected_r2_bytes_upper_bound": projected_bytes,
            "r2_warning": projected_bytes >= R2_WARNING_BYTES,
        }))


if __name__ == "__main__":
    main()
