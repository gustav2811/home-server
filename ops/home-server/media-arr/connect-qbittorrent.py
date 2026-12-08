#!/usr/bin/env python3
"""Configure the local qBittorrent and Arr APIs without emitting credentials."""

import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener
import xml.etree.ElementTree as ET


STATE = Path("/var/lib/media-arr")
PASSWORD = STATE / "qbittorrent-webui.password"
QBIT = "http://127.0.0.1:8080"
DOWNLOADS = "/media/downloads"
# qBittorrent ships with queueing on and a tiny active set: 3 downloads, 3
# uploads, 5 torrents total, and slow torrents still consume a slot. That
# stalls a backlog behind a few dead downloads. These values are the deployed
# policy. qBittorrent's own UPnP client stays off. Proton forwards the peer
# port, and gluetun writes it into listen_port after every reconnect.
PREFERENCES = {
    "save_path": DOWNLOADS + "/complete",
    "temp_path": DOWNLOADS + "/incomplete",
    "temp_path_enabled": True,
    "auto_tmm_enabled": True,
    # Only gluetun shares qBittorrent's loopback; it posts the forwarded port. Other
    # containers arrive from the Docker subnet and still need the password.
    "bypass_local_auth": True,
    "bypass_auth_subnet_whitelist_enabled": False,
    "web_ui_domain_list": "127.0.0.1;localhost;gluetun",
    "web_ui_host_header_validation_enabled": True,
    "random_port": False,
    "upnp": False,
    # Seeding must never block a download. On 8 Dec a combined cap of 30 active
    # torrents, mostly seeders, left new grabs "queued" at 0%. So: no combined
    # cap (-1), downloads and seeding each get their own limit, and extra
    # seeders wait instead of downloads.
    "queueing_enabled": True,
    "max_active_downloads": 8,
    "max_active_uploads": 10,
    "max_active_torrents": -1,
    "dont_count_slow_torrents": True,
    # Overnight and evening samples showed Healthchecks connects stretching to
    # 2-5 s and gateway latency rising to 30-140 ms while the downloads ran at
    # 4-10 MB/s. That was Wi-Fi bufferbloat. On the wired link a speed test reached
    # ~17-26 MB/s down and ~27 MB/s up with 0.8 ms gateway latency under load, so cap
    # at about 60% of the line and leave headroom. Bytes per second.
    "dl_limit": 15 * 1024 * 1024,
    "up_limit": 5 * 1024 * 1024,
    # Seeding forever uploaded 328 GiB in four days and kept 42 torrents
    # competing for the upstream link. Stop (not remove) at ratio 1 or 72 hours.
    # Public trackers only, so longer seeding buys nothing, and the upstream
    # also carries family streams from tv.klingbiel.org.
    # Imports are hardlinks, so a stopped torrent costs no extra disk.
    "max_ratio_enabled": True,
    "max_ratio": 1.0,
    "max_seeding_time_enabled": True,
    "max_seeding_time": 72 * 60,
    "max_ratio_act": 0,
}
# Sonarr and Radarr accepted releases with one stale seed, so grabs sat on
# "downloading metadata". Public trackers over-report seeds, so require three.
MINIMUM_SEEDERS = 3
APPS = (
    ("radarr", 7878, "movieCategory", "movies", "/media/movies/Library"),
    ("sonarr", 8989, "tvCategory", "tv", "/media/series/Library"),
)


def qbit_session():
    cookies = http.cookiejar.CookieJar()
    opener = build_opener(HTTPCookieProcessor(cookies))

    def call(endpoint, fields=None):
        data = None if fields is None else urlencode(fields).encode()
        request = Request(QBIT + "/api/v2/" + endpoint, data, {"Referer": QBIT + "/", "Origin": QBIT})
        with opener.open(request, timeout=30) as response:
            if endpoint == "auth/login":
                return bool(cookies)
            return response.read()

    return call


def login(qbit, password):
    try:
        return qbit("auth/login", {"username": "admin", "password": password})
    except HTTPError as error:
        if error.code == 403:
            return False
        raise


def configure_qbit(apply):
    qbit = qbit_session()
    if not PASSWORD.exists():
        if not apply:
            raise RuntimeError("Run with --apply to initialize qBittorrent.")
        logs = subprocess.check_output(
            ["docker", "compose", "-f", "/opt/media-arr/compose.yaml", "logs", "--no-color", "qbittorrent"],
            stderr=subprocess.STDOUT,
            text=True,
        )
        passwords = re.findall(r"temporary password is provided for this session:\s+(\S+)", logs)
        if not passwords or not login(qbit, passwords[-1]):
            raise RuntimeError("qBittorrent temporary login failed.")
        password = secrets.token_urlsafe(32)
        fd = os.open(PASSWORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(password + "\n")
        try:
            qbit("app/setPreferences", {"json": json.dumps({"web_ui_password": password})})
        except Exception:
            raise RuntimeError("Password update failed. Check the private bootstrap file.") from None
    password = PASSWORD.read_text().strip()
    qbit = qbit_session()
    if not login(qbit, password):
        raise RuntimeError("qBittorrent login failed.")
    if apply:
        qbit("app/setPreferences", {"json": json.dumps(PREFERENCES)})
    settings = json.loads(qbit("app/preferences"))
    for key, value in PREFERENCES.items():
        actual = settings.get(key)
        if key in {"save_path", "temp_path"} and isinstance(actual, str):
            actual = actual.rstrip("/")
        if actual != value:
            raise RuntimeError(f"qBittorrent preference mismatch: {key}")
    categories = json.loads(qbit("torrents/categories"))
    for name, _, _, folder, _ in APPS:
        path = f"{DOWNLOADS}/complete/{folder}"
        if apply and categories.get(name, {}).get("savePath") != path:
            endpoint = "editCategory" if name in categories else "createCategory"
            qbit(f"torrents/{endpoint}", {"category": name, "savePath": path})
        categories = json.loads(qbit("torrents/categories"))
        if categories.get(name, {}).get("savePath", "").rstrip("/") != path:
            raise RuntimeError(f"Category path mismatch: {name}")
        print(f"qBittorrent category {name}: {path}")
    try:
        qbit_session()("app/version")
    except HTTPError as error:
        if error.code in (401, 403):
            return password
        raise
    raise RuntimeError("qBittorrent accepted an unauthenticated API call.")


def arr_api(name, port):
    key = ET.parse(STATE / name / "config.xml").findtext("ApiKey")

    def call(endpoint, payload=None, method=None):
        data = None if payload is None else json.dumps(payload).encode()
        headers = {"X-Api-Key": key, "Content-Type": "application/json"}
        request = Request(f"http://127.0.0.1:{port}/api/v3/" + endpoint, data, headers, method=method)
        with build_opener().open(request, timeout=45) as response:
            body = response.read()
        return json.loads(body) if body else None

    return call


def configure_arr(name, port, category, root, password, apply):
    arr = arr_api(name, port)
    if root not in {entry["path"] for entry in arr("rootfolder")}:
        raise RuntimeError(f"{name} library root is missing.")
    for endpoint, key in (
        ("config/mediamanagement", "copyUsingHardlinks"),
        ("config/downloadclient", "enableCompletedDownloadHandling"),
    ):
        config = arr(endpoint)
        if apply and not config.get(key):
            config[key] = True
            arr(f"{endpoint}/{config['id']}", config, "PUT")
        if not arr(endpoint).get(key):
            raise RuntimeError(f"{name} setting is disabled: {key}")

    clients = [item for item in arr("downloadclient") if item["name"] == "qBittorrent"]
    client = clients[0] if clients else None
    if client and client["implementation"] != "QBittorrent":
        raise RuntimeError(f"{name} has a conflicting client named qBittorrent.")
    values = {"host": "gluetun", "port": 8080, "useSsl": False,
              "username": "admin", "password": password, category: name}
    if apply:
        if client is None:
            client = next(item for item in arr("downloadclient/schema") if item["implementation"] == "QBittorrent")
        client.update(name="qBittorrent", enable=True,
                      removeCompletedDownloads=False, removeFailedDownloads=False)
        for field in client["fields"]:
            if field["name"] in values:
                field["value"] = values[field["name"]]
        arr("downloadclient/test", client)
        if clients:
            arr(f"downloadclient/{client['id']}", client, "PUT")
        else:
            arr("downloadclient", client)
    client = next((item for item in arr("downloadclient") if item["name"] == "qBittorrent"), None)
    if not client or not client["enable"]:
        raise RuntimeError(f"{name} qBittorrent client is disabled or missing.")
    fields = {field["name"]: field.get("value") for field in client["fields"]}
    if any(fields.get(key) != value for key, value in values.items() if key != "password"):
        raise RuntimeError(f"{name} client settings mismatch.")
    arr("downloadclient/test", client)
    for indexer in arr("indexer"):
        seeders = next((field for field in indexer["fields"] if field["name"] == "minimumSeeders"), None)
        if seeders is None:
            continue
        if apply and seeders["value"] != MINIMUM_SEEDERS:
            seeders["value"] = MINIMUM_SEEDERS
            arr(f"indexer/{indexer['id']}", indexer, "PUT")
    for indexer in arr("indexer"):
        seeders = next((field for field in indexer["fields"] if field["name"] == "minimumSeeders"), None)
        if seeders is not None and seeders["value"] != MINIMUM_SEEDERS:
            raise RuntimeError(f"{name} indexer {indexer['name']} minimum seeders mismatch.")
    print(f"{name}: client test passed, category {name}, hardlinks enabled, library {root}, minimum seeders {MINIMUM_SEEDERS}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Apply settings before verification")
    args = parser.parse_args()
    password = configure_qbit(args.apply)
    for name, port, category, _, root in APPS:
        configure_arr(name, port, category, root, password, args.apply)


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        raise SystemExit(f"Application API returned HTTP {error.code} for {error.url}") from None
