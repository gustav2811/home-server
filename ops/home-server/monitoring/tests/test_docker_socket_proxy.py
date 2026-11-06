from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import http.client
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import tempfile
import threading
import unittest


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "docker_socket_proxy", REPO / "docker_socket_proxy.py"
)
assert SPEC and SPEC.loader
proxy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proxy)


class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True


class FakeDockerHandler(BaseHTTPRequestHandler):
    calls: list[tuple[str, str]] = []

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        type(self).calls.append((self.command, self.path))
        payload = (
            {"OperatingSystem": "Linux Fixture", "KernelVersion": "6.0-fixture", "NCPU": 2, "MemTotal": 4096, "ID": "must-not-cross-proxy", "Labels": ["private"]}
            if self.path == "/info"
            else {"path": self.path}
        )
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DockerSocketProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.socket_path = str(Path(cls.temp_dir.name) / "docker.sock")
        cls.docker = ThreadingUnixHTTPServer(cls.socket_path, FakeDockerHandler)
        cls.docker_thread = threading.Thread(target=cls.docker.serve_forever, daemon=True)
        cls.docker_thread.start()

        handler = type(
            "TestProxyHandler",
            (proxy.DockerSocketProxyHandler,),
            {"docker_socket": cls.socket_path},
        )
        cls.server = proxy.DockerSocketProxyServer(("127.0.0.1", 0), handler)
        cls.proxy_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.proxy_thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.docker.shutdown()
        cls.docker.server_close()
        cls.temp_dir.cleanup()

    def setUp(self) -> None:
        FakeDockerHandler.calls.clear()
        self.server.denied_request_count = 0

    def request(self, method: str, target: str) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        connection.request(method, target)
        response = connection.getresponse()
        result = response.status, response.read()
        connection.close()
        return result

    def test_forwards_only_beszel_read_endpoints(self) -> None:
        targets = [
            "/version",
            "/containers/json",
            "/containers/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/stats?stream=0&one-shot=1",
        ]
        for target in targets:
            with self.subTest(target=target):
                status, body = self.request("GET", target)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["path"], target)

        self.assertEqual(
            FakeDockerHandler.calls,
            [("GET", target) for target in targets],
        )

    def test_forwards_only_sanitized_docker_info_fields(self) -> None:
        status, body = self.request("GET", "/info")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {"OperatingSystem": "Linux Fixture", "KernelVersion": "6.0-fixture"},
        )
        self.assertEqual(FakeDockerHandler.calls, [("GET", "/info")])

    def test_rejects_container_details_and_other_read_routes(self) -> None:
        container_id = "0123456789abcdef"
        denied = [
            f"http://example.invalid/containers/{container_id}/json",
            f"/containers/{container_id}/json#fragment",
            f"/containers/{container_id}/json",
            f"/containers/{container_id}/logs?stdout=1&tail=100",
            f"/containers/{container_id}/archive?path=/",
            f"/containers/{container_id}/export?path=/",
            f"/containers/{container_id}/exec",
            f"/containers/{container_id}/start",
            f"/containers/{container_id}/restart",
            f"/containers/{container_id}/stop",
            "/version?anything=1",
            "/containers/json?anything=1",
            "/containers/json?all=1",
            "/containers/json?all=1&size=1",
            "/images/json",
            "/events",
            "/info?verbose=1",
            "/volumes",
        ]
        for target in denied:
            with self.subTest(target=target):
                status, _ = self.request("GET", target)
                self.assertEqual(status, 403)
        self.assertEqual(FakeDockerHandler.calls, [])
        self.assertEqual(self.server.denied_request_count, len(denied))

    def test_rejects_every_non_get_method_even_on_an_allowed_path(self) -> None:
        container_id = "0123456789abcdef"
        for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=method):
                status, _ = self.request(
                    method, f"/containers/{container_id}/start"
                )
                self.assertEqual(status, 403)
        self.assertEqual(FakeDockerHandler.calls, [])
        self.assertEqual(self.server.denied_request_count, 6)

    def test_rejects_unbounded_stats_queries(self) -> None:
        container_id = "0123456789abcdef"
        for query in (
            "stream=1",
            "stream=0",
            "stream=0&one-shot=1&extra=1",
            "one-shot=1&stream=0",
        ):
            with self.subTest(query=query):
                status, _ = self.request(
                    "GET", f"/containers/{container_id}/stats?{query}"
                )
                self.assertEqual(status, 403)
        self.assertEqual(FakeDockerHandler.calls, [])


if __name__ == "__main__":
    unittest.main()
