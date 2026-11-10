#!/usr/bin/env python3
"""Configure and verify Seerr from the Lenovo after the owner finishes setup."""

import argparse
import json
from pathlib import Path
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET


APP_URL = "https://home-server.tail26188d.ts.net:8445"
PROFILE = "1080p Starter"
REQUEST_PERMISSION = 32  # Seerr's REQUEST permission, without auto-approval.
APPS = (
    ("radarr", 7878, "/media/movies/Library"),
    ("sonarr", 8989, "/media/series/Library"),
)


def api(base, key):
    def call(endpoint, body=None, method=None):
        request = urllib.request.Request(
            f"{base}/{endpoint}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Api-Key": key, "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read()
                return json.loads(data) if data else None
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{endpoint} returned HTTP {error.code}") from None

    return call


def configure(apply):
    settings = json.loads(Path("/var/lib/seerr/settings.json").read_text())
    seerr = api("http://127.0.0.1:5055/api/v1", settings["main"]["apiKey"])
    public = seerr("settings/public")
    if not public["initialized"]:
        raise SystemExit("Finish the Jellyfin owner setup first.")

    for name, port, root in APPS:
        key = ET.parse(f"/var/lib/media-arr/{name}/config.xml").findtext("ApiKey")
        arr = api(f"http://127.0.0.1:{port}/api/v3", key)
        profile = next((p for p in arr("qualityprofile") if p["name"] == PROFILE), None)
        if not profile or root not in {folder["path"] for folder in arr("rootfolder")}:
            raise SystemExit(f"{name}: profile or root folder unavailable")
        endpoint = f"settings/{name}"
        config = dict(
            name=name.capitalize(), hostname=name, port=port, apiKey=key,
            useSsl=False, baseUrl="", isDefault=True, is4k=False,
            activeProfileId=profile["id"], activeProfileName=PROFILE,
            activeDirectory=root, syncEnabled=True, preventSearch=False,
            tagRequests=False, tags=[],
        )
        if name == "radarr":
            config["minimumAvailability"] = "released"
        else:
            config.update(enableSeasonFolders=True, activeLanguageProfileId=0)
        servers = seerr(endpoint)
        if len(servers) > 1 or (servers and servers[0]["hostname"] != name):
            raise SystemExit(f"{name}: review existing Seerr server configuration")
        seerr(f"{endpoint}/test", config)
        if apply and not servers:
            seerr(endpoint, config)
        elif apply and any(servers[0].get(field) != value for field, value in config.items()):
            seerr(f"{endpoint}/{servers[0]['id']}", config, "PUT")
        live = seerr(endpoint)
        fields = ("hostname", "activeProfileId", "activeDirectory", "isDefault", "preventSearch")
        if len(live) != 1 or any(live[0].get(field) != config[field] for field in fields):
            raise SystemExit(f"{name}: saved settings do not match")
        print(f"{name}: authenticated test passed, {PROFILE}, {root}")

    expected = {"applicationUrl": APP_URL, "defaultPermissions": REQUEST_PERMISSION}
    if apply:
        seerr("settings/main", expected)
    live = seerr("settings/main")
    if any(live.get(field) != value for field, value in expected.items()):
        raise SystemExit("Seerr URL or default request permissions do not match.")
    print("Seerr default permissions: request with manual approval")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    configure(parser.parse_args().apply)
