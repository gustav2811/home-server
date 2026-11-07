"""Opt-in integration test: run the pinned Beszel agent against a fake Docker API.

Run with RUN_BESZEL_AGENT_INTEGRATION=1. The script refuses non-local Docker
contexts and creates disposable, resource-limited Beszel containers plus a fake
Docker API. It never mounts the workstation Docker socket or host filesystems.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import http.client
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_docker_socket_proxy import proxy


ROOT = Path(__file__).resolve().parents[1]
CONTAINER_ID = "0123456789abcdef" * 4
FAKE_CONTAINER = {
    "Id": CONTAINER_ID,
    "Names": ["/beszel-api-fixture"],
    "Image": "integration-fixture:fixed",
    "ImageID": "sha256:" + "1" * 64,
    "Command": "fixture",
    "Created": int(time.time()) - 60,
    "Ports": [],
    "Labels": {"test": "beszel-proxy-integration"},
    "State": "running",
    "Status": "Up 1 minute",
    "HostConfig": {"NetworkMode": "bridge"},
    "NetworkSettings": {"Networks": {}},
}
FAKE_STATS = {
    "read": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "prereq": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 1)),
    "num_procs": 1,
    "cpu_stats": {
        "cpu_usage": {"total_usage": 9000000, "percpu_usage": [5000000, 4000000], "usage_in_kernelmode": 1000000, "usage_in_usermode": 8000000},
        "system_cpu_usage": 100000000,
        "online_cpus": 2,
        "throttling_data": {"periods": 0, "throttled_periods": 0, "throttled_time": 0},
    },
    "precpu_stats": {
        "cpu_usage": {"total_usage": 8000000, "percpu_usage": [4500000, 3500000], "usage_in_kernelmode": 900000, "usage_in_usermode": 7100000},
        "system_cpu_usage": 90000000,
        "online_cpus": 2,
        "throttling_data": {"periods": 0, "throttled_periods": 0, "throttled_time": 0},
    },
    "memory_stats": {"usage": 32 * 1024 * 1024, "limit": 128 * 1024 * 1024, "stats": {"cache": 4 * 1024 * 1024}},
    "blkio_stats": {"io_service_bytes_recursive": []},
    "pids_stats": {"current": 1},
    "networks": {},
}


class FakeDockerHandler(BaseHTTPRequestHandler):
    calls: list[tuple[str, str]] = []
    server_version = "Docker/27.0.0"
    sys_version = ""

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        type(self).calls.append((self.command, self.path))
        if self.path == "/info":
            value = {
                "OperatingSystem": "Linux Fixture",
                "KernelVersion": "6.0-fixture",
                "NCPU": 2,
                "MemTotal": 4 * 1024**3,
                "ID": "must-not-cross-proxy",
                "Labels": ["private-fixture-data"],
            }
        elif self.path == "/version":
            value = {"Version": "27.0.0", "ApiVersion": "1.47", "MinAPIVersion": "1.24", "GitCommit": "fixture", "GoVersion": "go1.23", "Os": "linux", "Arch": "amd64", "KernelVersion": "fixture", "BuildTime": "fixture", "Experimental": False, "Components": []}
        elif self.path == "/containers/json":
            value = [FAKE_CONTAINER]
        elif self.path == f"/containers/{CONTAINER_ID[:12]}/stats?stream=0&one-shot=1":
            value = FAKE_STATS
        else:
            self.send_error(404)
            return
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True


@unittest.skipUnless(os.environ.get("RUN_BESZEL_AGENT_INTEGRATION") == "1", "set RUN_BESZEL_AGENT_INTEGRATION=1 to run the pinned-agent integration test")
class PinnedBeszelAgentIntegrationTests(unittest.TestCase):
    def test_pinned_agent_uses_only_the_docker_proxy_allowlist(self) -> None:
        context = subprocess.run(["docker", "context", "show"], capture_output=True, text=True, check=False)
        self.assertEqual(context.returncode, 0, "Docker must be available for this opt-in integration test")
        context_host = subprocess.run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context.stdout.strip()],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(context_host.returncode, 0, "Docker must be available for this opt-in integration test")
        self.assertTrue(context_host.stdout.strip().startswith("unix://"), "refusing a non-local Docker context")

        compose = subprocess.run(
            ["docker", "compose", "--env-file", str(ROOT / "env" / "monitoring.env.example"), "--file", str(ROOT / "compose.yaml"), "config", "--format", "json"],
            capture_output=True,
            text=True,
            check=True,
        )
        services = json.loads(compose.stdout)["services"]
        image = services["beszel-agent"]["image"]
        hub_image = services["beszel-hub"]["image"]
        self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
        self.assertRegex(hub_image, r"@sha256:[0-9a-f]{64}$")
        for pinned_image in (image, hub_image):
            if subprocess.run(["docker", "image", "inspect", pinned_image], capture_output=True, check=False).returncode != 0:
                subprocess.run(["docker", "pull", "--platform=linux/amd64", pinned_image], check=True)

        with tempfile.TemporaryDirectory(prefix="beszel-api-fixture-") as temp:
            smart_enabled = os.environ.get("RUN_SMART_AGENT_INTEGRATION") == "1"
            smart_args: list[str] = []
            if smart_enabled:
                busybox = os.environ.get("BESZEL_TEST_BUSYBOX", "")
                self.assertTrue(busybox and Path(busybox).is_file(), "provide a Linux static BusyBox test binary")
                snapshots = Path(temp) / "smart"
                snapshots.mkdir(mode=0o755)
                devices = (
                    ("nvme", "/dev/nvme0", "nvme", "NVMe", "fixture-nvme", {"nvme_smart_health_information_log": {"temperature": 32, "critical_warning": 0}}),
                    ("wd", "/dev/sda", "sat", "ATA", "fixture-wd", {"ata_smart_attributes": {"table": []}, "temperature": {"current": 33}}),
                )
                for name, device, dtype, protocol, serial, fields in devices:
                    payload = {"device": {"name": device, "type": dtype, "protocol": protocol}, "model_name": "fixture-" + name,
                               "serial_number": serial, "smart_status": {"passed": True}, "user_capacity": {"bytes": 1000000}, **fields}
                    (snapshots / f"{name}.json").write_text(json.dumps(payload))
                smart_args = [
                    "--mount", f"type=bind,src={busybox},dst=/bin/busybox,readonly",
                    "--mount", f"type=bind,src={ROOT / 'beszel-smartctl'},dst=/usr/local/bin/smartctl,readonly",
                    "--mount", f"type=bind,src={snapshots},dst=/var/lib/beszel-smart,readonly",
                    "--env", "SMART_DEVICES=/dev/nvme0:nvme,/dev/sda:sat",
                ]
            socket_path = str(Path(temp) / "docker.sock")
            network = "beszel-agent-api-it-" + uuid.uuid4().hex[:10]
            hub_name = "beszel-hub-api-it-" + uuid.uuid4().hex[:10]
            agent_name = "beszel-agent-api-it-" + uuid.uuid4().hex[:10]
            network_created = False
            FakeDockerHandler.calls.clear()
            docker_api = ThreadingUnixHTTPServer(socket_path, FakeDockerHandler)
            api_thread = threading.Thread(target=docker_api.serve_forever, daemon=True)
            api_thread.start()
            rejected: list[tuple[str, str]] = []

            def record_denied_request(request: proxy.DockerSocketProxyHandler) -> None:
                rejected.append((request.command, request.path))
                proxy.DockerSocketProxyHandler._deny(request)

            handler = type(
                "FixtureProxyHandler",
                (proxy.DockerSocketProxyHandler,),
                {"docker_socket": socket_path, "_deny": record_denied_request},
            )
            proxy_server = proxy.DockerSocketProxyServer(("0.0.0.0", 0), handler)
            proxy_thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
            proxy_thread.start()
            port = proxy_server.server_address[1]
            try:
                subprocess.run(["docker", "network", "create", network], capture_output=True, text=True, check=True)
                network_created = True
                hub_run = subprocess.run(
                    [
                        "docker", "run", "--detach", "--name", hub_name, "--network", network,
                        "--network-alias", "beszel-hub", "--publish", "127.0.0.1::8090",
                        "--memory=256m", "--cpus=0.25", "--pids-limit=64",
                        "--env", "APP_URL=http://localhost:8090", "--env", "CHECK_UPDATES=false",
                        "--env", "DISABLE_SSH=true", "--env", "USER_EMAIL=beszel-it@example.invalid",
                        "--env", "USER_PASSWORD=integration-only-password-483720", hub_image,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(hub_run.returncode, 0, "pinned Beszel Hub did not start")
                published = subprocess.run(["docker", "port", hub_name, "8090/tcp"], capture_output=True, text=True, check=True).stdout.strip()
                self.assertTrue(published.startswith("127.0.0.1:"), "disposable Hub must bind only to loopback")
                hub_base = "http://127.0.0.1:" + published.rsplit(":", 1)[1]

                auth: dict[str, object] | None = None
                auth_deadline = time.monotonic() + 60
                while time.monotonic() < auth_deadline:
                    try:
                        request = Request(
                            hub_base + "/api/collections/users/auth-with-password",
                            data=json.dumps({"identity": "beszel-it@example.invalid", "password": "integration-only-password-483720"}).encode(),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urlopen(request, timeout=3) as response:
                            auth = json.loads(response.read(64 * 1024))
                        break
                    except (HTTPError, URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
                        time.sleep(1)
                self.assertIsInstance(auth, dict, "disposable Beszel Hub did not accept first-user login")
                self.assertTrue(auth.get("token"), "disposable Beszel Hub login did not return an auth token")
                user_id = auth.get("record", {}).get("id")  # type: ignore[union-attr]
                self.assertTrue(user_id, "disposable Beszel Hub login did not return a user id")
                headers = {"Authorization": "Bearer " + str(auth["token"]), "Content-Type": "application/json"}

                with urlopen(Request(hub_base + "/api/beszel/info", headers=headers), timeout=3) as response:
                    hub_info = json.loads(response.read(64 * 1024))
                hub_key = hub_info.get("key")
                self.assertIsInstance(hub_key, str)
                self.assertTrue(hub_key.startswith("ssh-ed25519 "), "Hub did not return its public key")

                system_request = Request(
                    hub_base + "/api/collections/systems/records",
                    data=json.dumps({"name": "beszel-api-fixture", "host": "127.0.0.1", "port": "45876", "users": user_id}).encode(),
                    headers=headers,
                    method="POST",
                )
                with urlopen(system_request, timeout=5) as response:
                    system = json.loads(response.read(64 * 1024))
                token = uuid.uuid4().hex
                fingerprint_request = Request(
                    hub_base + "/api/collections/fingerprints/records",
                    data=json.dumps({"system": system["id"], "token": token}).encode(),
                    headers=headers,
                    method="POST",
                )
                with urlopen(fingerprint_request, timeout=5) as response:
                    response.read(64 * 1024)

                run = subprocess.run(
                    [
                        "docker", "run", "--detach", "--name", agent_name, "--platform=linux/amd64",
                        "--network", network, "--add-host=host.docker.internal:host-gateway",
                        "--pull=never", "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                        "--cap-drop=ALL", "--security-opt", "no-new-privileges:true",
                        "--memory=128m", "--cpus=0.25", "--pids-limit=64",
                        "--env", "DISABLE_SSH=true", "--env", "DOCKER_HOST=tcp://host.docker.internal:" + str(port),
                        "--env", "DOCKER_IMAGE_CHECK=false", "--env", "FILESYSTEM=/tmp", "--env", "DATA_DIR=/tmp",
                        "--env", "HUB_URL=http://beszel-hub:8090", "--env", "KEY=" + str(hub_key),
                        "--env", "TOKEN=" + token,
                        *(smart_args if smart_enabled else ["--env", "SMART_DEVICES="]), image,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(run.returncode, 0, "pinned Beszel agent container did not start")
                deadline = time.monotonic() + 90
                rows: list[dict[str, object]] = []
                while time.monotonic() < deadline:
                    try:
                        query = urlencode({"filter": f'system="{system["id"]}"', "perPage": "1", "sort": "-created"})
                        with urlopen(Request(hub_base + "/api/collections/container_stats/records?" + query, headers=headers), timeout=3) as response:
                            rows = json.loads(response.read(256 * 1024)).get("items", [])
                        if rows and rows[0].get("stats"):
                            break
                    except (HTTPError, URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
                        pass
                    time.sleep(0.25)
                self.assertEqual(
                    proxy_server.denied_request_count,
                    0,
                    f"pinned agent requested Docker API methods or paths outside the existing allowlist: {rejected}",
                )
                forwarded = [path for method, path in FakeDockerHandler.calls if method == "GET"]
                self.assertIn("/version", forwarded)
                self.assertIn("/info", forwarded)
                self.assertIn("/containers/json", forwarded)
                self.assertIn(f"/containers/{CONTAINER_ID[:12]}/stats?stream=0&one-shot=1", forwarded)
                self.assertTrue(rows and rows[0].get("stats"), "Hub dashboard API did not store container metrics")
                recorded = next((value for value in rows[0]["stats"] if value.get("n") == "beszel-api-fixture"), None)  # type: ignore[union-attr]
                self.assertIsInstance(recorded, dict, "Hub dashboard API did not retain the fixture container")
                self.assertIsInstance(recorded.get("c"), (int, float), "Hub dashboard API did not retain container CPU")  # type: ignore[union-attr]
                self.assertIsInstance(recorded.get("m"), (int, float), "Hub dashboard API did not retain container memory")  # type: ignore[union-attr]

                container_query = urlencode({"filter": f'system="{system["id"]}"', "perPage": "100"})
                with urlopen(Request(hub_base + "/api/collections/containers/records?" + container_query, headers=headers), timeout=5) as response:
                    containers = json.loads(response.read(256 * 1024)).get("items", [])
                container_record = next((value for value in containers if value.get("name") == "beszel-api-fixture"), None)
                self.assertIsInstance(container_record, dict, "Hub dashboard API did not retain container state")
                self.assertEqual(container_record.get("status"), "Up 1 minute")  # type: ignore[union-attr]
                self.assertEqual(container_record.get("system"), system["id"])  # type: ignore[union-attr]
                if smart_enabled:
                    refresh = Request(hub_base + "/api/beszel/smart/refresh?" + urlencode({"system": system["id"]}),
                                      data=b"", headers=headers, method="POST")
                    with urlopen(refresh, timeout=20) as response:
                        self.assertEqual(response.status, 200)
                    smart_rows: list[dict[str, object]] = []
                    smart_deadline = time.monotonic() + 90
                    while time.monotonic() < smart_deadline:
                        try:
                            query = urlencode({"filter": f'system="{system["id"]}"', "perPage": "100"})
                            with urlopen(Request(hub_base + "/api/collections/smart_devices/records?" + query, headers=headers), timeout=3) as response:
                                smart_rows = json.loads(response.read(256 * 1024)).get("items", [])
                            if len(smart_rows) >= 2: break
                        except (HTTPError, URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
                            pass
                        time.sleep(1)
                    self.assertEqual({row.get("model") for row in smart_rows}, {"fixture-nvme", "fixture-wd"}, "native SMART page did not receive both fixture drives")
                    self.assertEqual({row.get("state") for row in smart_rows}, {"PASSED"})
                    wd_before = next(row for row in smart_rows if row.get("model") == "fixture-wd")
                    wd_updated = wd_before.get("updated")
                    os.utime(snapshots / "wd.json", (time.time() - 901, time.time() - 901))
                    refresh = Request(hub_base + "/api/beszel/smart/refresh?" + urlencode({"system": system["id"]}),
                                      data=b"", headers=headers, method="POST")
                    with urlopen(refresh, timeout=20) as response:
                        self.assertEqual(response.status, 200)
                    query = urlencode({"filter": f'system="{system["id"]}"', "perPage": "100"})
                    with urlopen(Request(hub_base + "/api/collections/smart_devices/records?" + query, headers=headers), timeout=3) as response:
                        after = json.loads(response.read(256 * 1024)).get("items", [])
                    wd_after = next(row for row in after if row.get("model") == "fixture-wd")
                    self.assertEqual(wd_after.get("updated"), wd_updated, "an expired WD snapshot was presented as fresh")
            finally:
                subprocess.run(["docker", "rm", "--force", agent_name, hub_name], capture_output=True, check=False)
                if network_created:
                    subprocess.run(["docker", "network", "rm", network], capture_output=True, check=False)
                proxy_server.shutdown()
                proxy_server.server_close()
                docker_api.shutdown()
                docker_api.server_close()
                proxy_thread.join(timeout=3)
                api_thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
