#!/usr/bin/env python3
"""Connect Prowlarr to the two Arr containers on this host."""

import http.client
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

CONFIGS = {
    "Prowlarr": Path("/var/lib/prowlarr/config.xml"),
    "Radarr": Path("/var/lib/media-arr/radarr/config.xml"),
    "Sonarr": Path("/var/lib/media-arr/sonarr/config.xml"),
}
APPS = {"Radarr": ("radarr", 7878), "Sonarr": ("sonarr", 8989)}


def config(name):
    root = ET.parse(CONFIGS[name]).getroot()
    key = root.findtext("ApiKey")
    if not key:
        raise RuntimeError(f"{name} has no API key in its config")
    return key, (root.findtext("UrlBase") or "").rstrip("/")


def api(key, method, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", 9696, timeout=45)
    try:
        headers = {"X-Api-Key": key, "Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            # API error bodies can include input values. Keep them on the host.
            raise RuntimeError(f"Prowlarr {method} {path} returned HTTP {response.status}")
        data = response.read(32 << 20)
        return json.loads(data) if data else None
    finally:
        connection.close()


def main():
    apply = sys.argv[1:] == ["--apply"]
    if sys.argv[1:] not in ([], ["--apply"]):
        raise RuntimeError("usage: connect-arr.py [--apply]")
    key, prowlarr_base = config("Prowlarr")
    root = prowlarr_base + "/api/v1"
    path = root + "/applications"
    schemas = api(key, "GET", path + "/schema")
    existing = api(key, "GET", path)
    pending = []
    for name, (service, port) in APPS.items():
        app_key, base = config(name)
        values = {
            "prowlarrUrl": "http://prowlarr:9696" + prowlarr_base,
            "baseUrl": f"http://{service}:{port}{base}",
            "apiKey": app_key,
        }
        matches = [app for app in existing if app["implementation"] == name]
        if len(matches) > 1:
            raise RuntimeError(f"Multiple {name} applications already exist")
        if matches:
            payload = matches[0]
            current = {field["name"]: field.get("value") for field in payload["fields"]}
            if any(current.get(field) != value for field, value in values.items() if field != "apiKey"):
                raise RuntimeError(f"Existing {name} connection uses different URLs")
            action = "existing, sync " + ("Add and Remove Only" if payload.get("syncLevel") == "addOnly" else "operator configured")
        else:
            payload = next(schema for schema in schemas if schema["implementation"] == name)
            payload.update(name=name, syncLevel="addOnly", enable=True)
            fields = {field["name"]: field for field in payload["fields"]}
            for field, value in values.items():
                fields[field]["value"] = value
            pending.append(payload)
            action = "ready to add"
        api(key, "POST", path + "/test", payload)
        print(f"{name}: connection test passed ({action})", flush=True)
    if apply:
        for payload in pending:
            api(key, "POST", path, payload)
            print(f"{payload['name']}: added with Add and Remove Only sync", flush=True)
    catalog = api(key, "GET", root + "/indexer/schema")
    public = sum(
        row.get("protocol") == "torrent"
        and row.get("privacy") == "public"
        and row.get("implementation") != "Torznab"
        for row in catalog
    )
    print(f"Built-in public torrent indexer templates: {public}")
    for label, endpoint in (("Configured indexers", "/indexer"), ("Configured download clients", "/downloadclient")):
        print(f"{label}: {len(api(key, 'GET', root + endpoint))}")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, StopIteration, ValueError, RuntimeError, OSError, ET.ParseError, http.client.HTTPException) as error:
        # Only our explicit diagnostics may be printed. Parser and transport
        # exceptions can contain response data or configuration details.
        print(str(error) if isinstance(error, RuntimeError) else "Unable to read configuration or query the Prowlarr API", file=sys.stderr)
        sys.exit(1)
