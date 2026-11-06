#!/usr/bin/env python3
"""Expose only Beszel's read-only Docker API calls on localhost.

The Docker socket is not mounted into Beszel. This proxy accepts a deliberately
small HTTP API and forwards only GET requests to the local Docker socket.
"""
from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPResponse
import json
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
CONTAINER_ID = re.compile(r"^[0-9a-fA-F]{12,64}$")
DOCKER_INFO_FIELDS = ("OperatingSystem", "KernelVersion")


def permitted_request(method: str, target: str) -> bool:
    """Return true only for the Docker API reads Beszel needs."""
    if method != "GET":
        return False

    parsed = urlsplit(target)
    if (
        not target.startswith("/")
        or parsed.scheme
        or parsed.netloc
        or parsed.fragment
    ):
        return False

    path = parsed.path
    if path == "/version":
        return not parsed.query
    if path == "/info":
        return not parsed.query
    if path == "/containers/json":
        return not parsed.query

    match = re.fullmatch(r"/containers/([0-9a-fA-F]{12,64})/stats", path)
    return bool(
        match
        and CONTAINER_ID.fullmatch(match.group(1))
        and parsed.query == "stream=0&one-shot=1"
    )


def sanitize_docker_info(body: bytes) -> bytes | None:
    """Keep only daemon identity fields Beszel uses for the host summary."""
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or any(not isinstance(value.get(key), str) for key in DOCKER_INFO_FIELDS):
        return None
    return json.dumps({key: value[key] for key in DOCKER_INFO_FIELDS}, separators=(",", ":")).encode("utf-8")


class UnixHTTPConnection(HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 2.1) -> None:
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.settimeout(self.timeout)
        upstream.connect(self.socket_path)
        self.sock = upstream


class DockerSocketProxyHandler(BaseHTTPRequestHandler):
    server_version = ""
    sys_version = ""
    protocol_version = "HTTP/1.1"
    docker_socket = "/var/run/docker.sock"

    def log_message(self, _format: str, *_args: Any) -> None:
        # Docker API URLs and container names should not enter ordinary logs.
        return

    def _send_json(self, status: int, payload: dict[str, str]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _deny(self) -> None:
        self.server.denied_request_count += 1  # type: ignore[attr-defined]
        self._send_json(403, {"error": "docker_api_request_not_allowed"})

    def do_GET(self) -> None:  # noqa: N802
        if not permitted_request(self.command, self.path):
            self._deny()
            return
        if self.headers.get("Content-Length", "0") not in {"", "0"}:
            self._deny()
            return
        if self.headers.get("Transfer-Encoding"):
            self._deny()
            return

        upstream = UnixHTTPConnection(self.docker_socket)
        try:
            upstream.request("GET", self.path, headers={"Accept": "application/json"})
            response: HTTPResponse = upstream.getresponse()
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                self._send_json(502, {"error": "docker_api_response_too_large"})
                return
            if self.path == "/info":
                if response.status != 200:
                    self._send_json(502, {"error": "docker_info_unavailable"})
                    return
                sanitized = sanitize_docker_info(body)
                if sanitized is None:
                    self._send_json(502, {"error": "docker_info_invalid"})
                    return
                body = sanitized
            self.send_response(response.status)
            self.send_header(
                "Content-Type", response.getheader("Content-Type", "application/json")
            )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True
        except (OSError, TimeoutError, ValueError):
            self._send_json(502, {"error": "docker_api_unavailable"})
        finally:
            upstream.close()

    def _method_not_allowed(self) -> None:
        self._deny()

    do_HEAD = _method_not_allowed
    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_OPTIONS = _method_not_allowed


class DockerSocketProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, server_address: tuple[str, int], RequestHandlerClass: type[BaseHTTPRequestHandler]) -> None:
        self.denied_request_count = 0
        super().__init__(server_address, RequestHandlerClass)


def serve(socket_path: str, host: str, port: int) -> None:
    handler = type(
        "BoundDockerSocketProxyHandler",
        (DockerSocketProxyHandler,),
        {"docker_socket": socket_path},
    )
    server = DockerSocketProxyServer((host, port), handler)
    server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(prog="home-server-docker-api-proxy")
    parser.add_argument("--socket", default="/var/run/docker.sock")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2375)
    args = parser.parse_args()
    serve(args.socket, args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
