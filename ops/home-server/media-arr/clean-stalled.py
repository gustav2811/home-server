#!/usr/bin/env python3
"""Remove and blocklist Sonarr and Radarr grabs that never started.

A torrent that sits on metadata or stalls with no peers for STALLED_HOURS is a dead
release. Sonarr and Radarr only flag it, as a warning or a queued item with a
metadata message. Deleting it from the queue with
blocklist set makes them search for another release. Items that are merely queued
or slow are never touched.
"""
import json
import logging
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

STALLED_HOURS = 6
STALLED_MESSAGE = re.compile(r"stalled|downloading metadata|no connections", re.IGNORECASE)
APPS = {
    "sonarr": (8989, Path("/var/lib/media-arr/sonarr/config.xml")),
    "radarr": (7878, Path("/var/lib/media-arr/radarr/config.xml")),
}

log = logging.getLogger("clean-stalled")


def api_key(config: Path) -> str:
    match = re.search(r"<ApiKey>(\w+)</ApiKey>", config.read_text())
    if match is None:
        raise RuntimeError(f"no ApiKey in {config}")
    return match.group(1)


def call(app: str, path: str, method: str = "GET"):
    port, config = APPS[app]
    request = Request(f"http://127.0.0.1:{port}/api/v3/{path}", method=method, headers={"X-Api-Key": api_key(config)})
    with urlopen(request, timeout=60) as response:
        body = response.read()
    return json.loads(body) if body else None


def is_dead(item: dict, cutoff: datetime) -> bool:
    if item["protocol"] != "torrent":
        return False
    messages = [item.get("errorMessage", "")] + [m for s in item.get("statusMessages", []) for m in s.get("messages", [])]
    if not any(STALLED_MESSAGE.search(m) for m in messages):
        return False
    return datetime.fromisoformat(item["added"].replace("Z", "+00:00")) < cutoff


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=STALLED_HOURS)
    for app in APPS:
        for item in call(app, "queue?pageSize=500&includeUnknownSeriesItems=true")["records"]:
            if is_dead(item, cutoff):
                log.info("app=%s id=%s title=%s action=blocklist", app, item["id"], item["title"])
                call(app, f"queue/{item['id']}?removeFromClient=true&blocklist=true", "DELETE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
