#!/usr/bin/python3
"""Seerr's webhook doorbell (runs as the unprivileged home-server-seerr-hook user).

Seerr posts a webhook on every request event (pending, approved, auto-approved, available, declined,
failed). This listener checks the shared secret, ignores the payload, and touches one file. A
systemd path unit then starts `curator.py requests` as root, which re-reads Seerr's API itself.
So a webhook can only make root look sooner; it never hands root any data.

Listens only on the Docker bridge address Seerr reaches the host by (SEERR_HOOK_LISTEN). The secret
comes from systemd's credential store (LoadCredential=secret), never from the environment.
"""
import hmac
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SPOOL = Path(os.environ.get("SEERR_HOOK_SPOOL", "/var/spool/home-server-seerr-hook"))
BELL = "kick"
PATH = "/seerr"
MAX_BODY = 64 * 1024


def ring() -> None:
    """Coalescing: any number of webhooks before the root run starts make one run."""
    (SPOOL / BELL).touch()


class Hook(BaseHTTPRequestHandler):
    server_version = "doorbell"
    sys_version = ""
    timeout = 10

    def reply(self, code: int) -> None:
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != PATH:
            return self.reply(404)
        given = self.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(given, b"Bearer " + self.server.secret):
            return self.reply(401)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.reply(400)
        if not 0 <= n <= MAX_BODY:
            return self.reply(413)
        self.rfile.read(n)  # read and drop: root re-reads Seerr's API
        ring()
        self.reply(204)

    def do_GET(self):
        self.reply(404)

    def log_message(self, fmt, *args):  # no request logging: nothing here is worth keeping
        pass


def serve(host: str, port: int, secret: bytes) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Hook)
    httpd.secret = secret
    return httpd


def main() -> int:
    host = os.environ.get("SEERR_HOOK_LISTEN", "")
    port = int(os.environ.get("SEERR_HOOK_PORT", "8791"))
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if not host or not creds:
        print("SEERR_HOOK_LISTEN and the systemd credential 'secret' are required", file=sys.stderr)
        return 2
    secret = "".join(Path(creds, "secret").read_text().split()).encode()
    if len(secret) < 32:
        print("secret too short", file=sys.stderr)
        return 2
    print(f"listening on {host}:{port}{PATH}", flush=True)
    serve(host, port, secret).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
