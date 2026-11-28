"""Marvin phase A: websocket client, Socket Mode envelopes, buttons, cards, escaping, Home tab."""
import base64
import hashlib
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import slack_socket as ss  # noqa: E402

OWNER = "U0OWNER01"
DM = "D0BOTDM01"


def server_frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | opcode])
    head += bytes([n]) if n < 126 else bytes([126]) + n.to_bytes(2, "big")
    return head + payload


def decode_client_frame(sock: socket.socket) -> tuple[int, bytes]:
    b1, b2 = sock.recv(2, socket.MSG_WAITALL)
    n = b2 & 0x7F
    if n == 126:
        n = int.from_bytes(sock.recv(2, socket.MSG_WAITALL), "big")
    mask = sock.recv(4, socket.MSG_WAITALL)
    data = sock.recv(n, socket.MSG_WAITALL) if n else b""
    return b1 & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(data))


class WebSocketFrames(unittest.TestCase):
    def setUp(self):
        self.client, self.server = socket.socketpair()
        self.ws = ss.WebSocket(self.client)

    def tearDown(self):
        self.client.close()
        self.server.close()

    def test_client_frames_are_masked_and_decodable(self):
        self.ws.send_text("x" * 300)  # extended 16-bit length
        op, data = decode_client_frame(self.server)
        self.assertEqual((op, data), (0x1, b"x" * 300))
        raw = ss.WebSocket.encode(0x1, b"hi", mask=b"\x01\x02\x03\x04")
        self.assertEqual(raw[1] & 0x80, 0x80)

    def test_fragments_ping_and_close(self):
        self.server.sendall(server_frame(0x9, b"p") + server_frame(0x1, b'{"a":', fin=False) + server_frame(0x0, b"1}"))
        self.assertEqual(self.ws.recv_text(), '{"a":1}')
        self.assertEqual(decode_client_frame(self.server), (0xA, b"p"))  # pong echoes the ping payload
        self.server.sendall(server_frame(0x8, b""))
        with self.assertRaises(ss.Closed):
            self.ws.recv_text()

    def test_handshake_checks_accept_key(self):
        def serve(good: bool):
            req = self.server.recv(4096).decode()
            key = next(line.split(": ")[1] for line in req.split("\r\n") if line.lower().startswith("sec-websocket-key"))
            acc = base64.b64encode(hashlib.sha1(key.encode() + ss.GUID).digest()).decode() if good else "wrong"
            self.server.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode()
                                + server_frame(0x1, b"hello"))
        t = threading.Thread(target=serve, args=(True,))
        t.start()
        self.ws._handshake("wss-primary.slack.com", "/link/?ticket=x")
        t.join()
        self.assertEqual(self.ws.recv_text(), "hello")  # bytes after the headers are kept

    def test_bad_accept_refused(self):
        def serve():
            self.server.recv(4096)
            self.server.sendall(b"HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: nope\r\n\r\n")
        t = threading.Thread(target=serve)
        t.start()
        with self.assertRaises(ss.Closed):
            self.ws._handshake("wss-primary.slack.com", "/")
        t.join()

    def test_refuses_non_slack_urls(self):
        for url in ("ws://wss-primary.slack.com/x", "wss://evil.example/x", "wss://slack.com.evil.example/x"):
            with self.assertRaises(ValueError):
                ss.WebSocket.connect(url)


class Escaping(unittest.TestCase):
    def test_mrkdwn_escaped_everywhere_plain_untouched(self):
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "<!channel> & <http://x|y>"},
                   "fields": [{"type": "mrkdwn", "text": "<@U1>"}]},
                  {"type": "header", "text": {"type": "plain_text", "text": "<keep>"}}]
        out = gw.escape_blocks(blocks)
        self.assertEqual(out[0]["text"]["text"], "&lt;!channel&gt; &amp; &lt;http://x|y&gt;")
        self.assertEqual(out[0]["fields"][0]["text"], "&lt;@U1&gt;")
        self.assertEqual(out[1]["text"]["text"], "<keep>")

    def test_markdown_links_defanged_except_own_host(self):
        text = "see [your bank](https://evil.example/login) or [approve](https://home.ts.net:8460/approve/x)"
        out = gw.escape_blocks([{"type": "markdown", "text": text}], "home.ts.net:8460")[0]["text"]
        self.assertIn("your bank (https://evil.example/login)", out)
        self.assertIn("[approve](https://home.ts.net:8460/approve/x)", out)


def make_gateway(msg_map=None):
    g = gw.Gateway.__new__(gw.Gateway)
    g.owner_user, g.channel, g.allowed_host = OWNER, DM, None
    g.lock, g.rate = threading.Lock(), gw.RateLimit(20)
    g.msg_map, g.key_map, g.seen_events = dict(msg_map or {}), {}, []
    g.last_top, g.seen_replies = f"{time.time() - 60:.6f}", {}
    calls = []
    g.slack = type("S", (), {"call": lambda self, m, **p: calls.append((m, p)) or {"ts": f"1800000000.{len(calls):06d}"}})()
    return g, calls


def inbox():
    out = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "inbox").iterdir())]
    for p in (cr.SPOOL / "inbox").iterdir():
        p.unlink()
    return out


def msg_event(text="status", user=OWNER, **extra):
    return {"type": "events_api", "envelope_id": "e1",
            "payload": {"event_id": extra.pop("event_id", os.urandom(4).hex()),
                        "event": {"type": "message", "channel": DM, "user": user, "text": text, "ts": f"{time.time():.6f}", **extra}}}


class Envelopes(unittest.TestCase):
    def setUp(self):
        inbox()

    def test_owner_message_once_strangers_and_bots_dropped(self):
        g, _ = make_gateway()
        g.on_envelope(msg_event("status", event_id="ev1"), time.time())
        g.on_envelope(msg_event("status", event_id="ev1"), time.time())  # redelivery
        g.on_envelope(msg_event("pause", user="U0STRANGER"), time.time())
        g.on_envelope(msg_event("pause", bot_id="B1"), time.time())
        g.on_envelope(msg_event("pause", channel="C0OTHER"), time.time())
        self.assertEqual([(r["cmd"], r["thread"]) for r in inbox()], [("status", None)])

    def test_thread_reply_carries_notification(self):
        g, _ = make_gateway({"1800000000.000005": "beef"})
        g.on_envelope(msg_event("why?", thread_ts="1800000000.000005"), time.time())
        r = inbox()[0]
        self.assertEqual((r["cmd"], r["arg"], r["thread"], r["notif"]), ("message", "why?", "1800000000.000005", "beef"))

    def test_home_opened(self):
        g, _ = make_gateway()
        g.on_envelope({"type": "events_api", "payload": {"event_id": "h1", "event": {"type": "app_home_opened", "user": OWNER, "tab": "home"}}}, time.time())
        g.on_envelope({"type": "events_api", "payload": {"event_id": "h2", "event": {"type": "app_home_opened", "user": "U0X", "tab": "home"}}}, time.time())
        self.assertEqual([r["cmd"] for r in inbox()], ["home"])

    def test_buttons(self):
        g, _ = make_gateway({"1800000000.000007": "cafe"})

        def click(action_id, value=None, user=OWNER):
            act = {"action_id": action_id, **({"value": value} if value else {})}
            g.on_envelope({"type": "interactive", "payload": {"type": "block_actions", "user": {"id": user},
                                                              "container": {"type": "message", "message_ts": "1800000000.000007"},
                                                              "actions": [act]}}, time.time())
        click("details", "cafe")
        click("details", "../x")          # bad value: details of the latest, never a path
        click("deny", "cafe")
        click("approve_link")             # link button: opens the page, nothing to do here
        click("rm_rf", "x")               # unknown action
        click("revoke", user="U0STRANGER")
        got = [(r["cmd"], r["arg"], r["thread"], r["notif"]) for r in inbox()]
        self.assertEqual(got, [("details", "cafe", "1800000000.000007", "cafe"), ("details", "", "1800000000.000007", "cafe"),
                               ("deny", "", "1800000000.000007", "cafe")])

    def test_slash_command(self):
        g, _ = make_gateway()
        g.on_envelope({"type": "slash_commands", "payload": {"user_id": OWNER, "text": "status"}}, time.time())
        g.on_envelope({"type": "slash_commands", "payload": {"user_id": "U0X", "text": "pause"}}, time.time())
        self.assertEqual([r["cmd"] for r in inbox()], ["status"])


class Sending(unittest.TestCase):
    def setUp(self):
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()

    def test_blocks_escaped_and_update_in_place(self):
        g, calls = make_gateway()
        g._save = lambda *a: None
        text, blocks = cards.exec_card("echo <!channel>")
        g.send(text, blocks=blocks, key="k1")
        text, blocks = cards.exec_card("echo <!channel>", 0)
        g.send(text, blocks=blocks, update_key="k1")
        (m1, p1), (m2, p2) = calls
        self.assertEqual((m1, m2), ("chat.postMessage", "chat.update"))
        self.assertEqual(p2["ts"], "1800000000.000001")
        self.assertNotIn("<!channel>", p1["blocks"])

    def test_home_item_published(self):
        g, calls = make_gateway()
        cr.queue_message("Home updated", item_type="home", view=cards.home_view(["stage 2"], None, [], [], False))
        g.flush_outbox()
        self.assertEqual(calls[0][0], "views.publish")
        self.assertEqual(calls[0][1]["user_id"], OWNER)
        self.assertEqual(json.loads(calls[0][1]["view"])["type"], "home")


    def test_failed_home_publish_never_blocks_messages(self):
        g, calls = make_gateway()

        def call(m, **p):
            calls.append(m)
            if m == "views.publish":
                raise RuntimeError("slack views.publish error: not_enabled")
            return {"ts": "1800000000.000001"}
        g.slack = type("S", (), {"call": lambda self, m, **p: call(m, **p)})()
        g._save = lambda *a: None
        cr.queue_message("Home updated", item_type="home", view={"type": "home", "blocks": []})
        cr.queue_message("after the home item")
        g.flush_outbox()
        self.assertEqual(calls, ["views.publish", "chat.postMessage"])
        self.assertEqual(list((cr.SPOOL / "outbox").iterdir()), [])


class Cards(unittest.TestCase):
    def test_report_card(self):
        text, blocks = cards.report_card("UNRESOLVED", "jellyfin_unavailable", "WD disk missing.", "Check the USB cable.", "a7f3", "alert", running=True)
        self.assertTrue(text.startswith("⚠️ Needs you: jellyfin_unavailable"))
        flat = json.dumps(blocks)
        self.assertIn("What I need from you", flat)
        self.assertIn('"action_id": "stop"', flat)
        _, quiet = cards.report_card("RESOLVED", "x", "ok", "none", "a7f3", "alert")
        self.assertNotIn("What I need from you", json.dumps(quiet))

    def test_root_card_has_link_and_deny(self):
        _, blocks = cards.root_request_card("systemctl restart docker", "wedged", "https://h/approve/t", time.time() + 900, "a7f3")
        elems = next(b for b in blocks if b["type"] == "actions")["elements"]
        self.assertEqual((elems[0]["url"], elems[0]["action_id"], elems[1]["action_id"]), ("https://h/approve/t", "approve_link", "deny"))
        self.assertNotIn("```x```y", cards.code("x```y"))  # a command cannot break out of its code block

    def test_home_view_bounds(self):
        v = cards.home_view([f"line {i}" for i in range(20)], {"command": "id", "url": "https://h/a"}, [("Mon", "t")] * 50, ["n"] * 30, True)
        self.assertLessEqual(len(v["blocks"]), 100)
        self.assertIn("Resume alerts", json.dumps(v))


class RootSide(unittest.TestCase):
    def test_status_and_home_commands(self):
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()
        cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        cr.CONFIG.write_text("{}")
        with patch.object(cr, "status_lines", return_value=["stage 2 · disk / 40%", "containers: 3/3 ok"]), \
                patch.object(cr, "run", return_value=type("R", (), {"returncode": 0, "stdout": ""})()):
            text, blocks = cr.cmd_status("")
            self.assertTrue(text.startswith("🏠 stage 2"))
            self.assertIsNone(cr.cmd_home(""))
        items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
        self.assertEqual(items[-1]["type"], "home")


if __name__ == "__main__":
    unittest.main()
