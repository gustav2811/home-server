"""Minimal outbound WebSocket client for Slack Socket Mode (RFC 6455, standard library only).

Only what Socket Mode needs: a TLS client connection, text frames (masked, as the client must),
fragmented messages, ping/pong and close. Slack hands out the wss:// URL from
apps.connections.open; we never listen on a port.
"""
import base64
import hashlib
import os
import socket
import ssl
import struct
from urllib.parse import urlsplit

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 4 * 1024 * 1024
ALLOWED_HOST_SUFFIX = ".slack.com"


class Closed(Exception):
    pass


class WebSocket:
    def __init__(self, sock):
        self.sock = sock
        self._buf = b""

    @classmethod
    def connect(cls, url: str, timeout: float = 30) -> "WebSocket":
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "wss" or not (host == "slack.com" or host.endswith(ALLOWED_HOST_SUFFIX)):
            raise ValueError("refusing a non-Slack or non-TLS websocket URL")
        raw = socket.create_connection((host, parts.port or 443), timeout=timeout)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        ws = cls(sock)
        ws._handshake(host, (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        return ws

    def _handshake(self, host: str, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise Closed("connection closed during handshake")
            head += chunk
            if len(head) > 65536:
                raise Closed("handshake too large")
        head, self._buf = head.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if not lines[0].startswith("HTTP/1.1 101"):
            raise Closed(f"handshake refused: {lines[0][:60]}")
        headers = {k.strip().lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line)}
        expect = base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()
        if headers.get("sec-websocket-accept") != expect:
            raise Closed("bad Sec-WebSocket-Accept")

    # ---------- frames ----------

    @staticmethod
    def encode(opcode: int, payload: bytes, mask: bytes | None = None) -> bytes:
        mask = mask if mask is not None else os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise Closed("connection closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _frame(self) -> tuple[bool, int, bytes]:
        b1, b2 = self._read(2)
        fin, opcode, masked, n = bool(b1 & 0x80), b1 & 0x0F, bool(b2 & 0x80), b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read(8))[0]
        if n > MAX_MESSAGE:
            raise Closed("frame too large")
        mask = self._read(4) if masked else None
        data = self._read(n)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return fin, opcode, data

    def send_text(self, text: str) -> None:
        self.sock.sendall(self.encode(0x1, text.encode()))

    def ping(self) -> None:
        self.sock.sendall(self.encode(0x9, b"keepalive"))

    def recv_text(self) -> str:
        """Next complete text message. Answers pings; raises Closed on close. Socket timeouts propagate."""
        parts, kind = [], None
        while True:
            fin, opcode, data = self._frame()
            if opcode == 0x9:
                self.sock.sendall(self.encode(0xA, data))
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                raise Closed("server closed the connection")
            if opcode in (0x1, 0x2):
                parts, kind = [data], opcode
            elif opcode == 0x0 and kind is not None:
                parts.append(data)
            else:
                raise Closed(f"unexpected opcode {opcode}")
            if sum(map(len, parts)) > MAX_MESSAGE:
                raise Closed("message too large")
            if fin:
                return b"".join(parts).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self.sock.sendall(self.encode(0x8, b""))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
