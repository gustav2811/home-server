import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp())
for k, v in {"CHAT_SPOOL": "spool", "CHAT_STATE": "state", "CHAT_CONFIG": "etc/chat.json", "DEVOPS_VAR": "var",
             "DEVOPS_INCIDENTS": "incidents", "DEVOPS_STAGE": "etc/stage", "CHAT_AUDIT": "log/chat.log"}.items():
    os.environ[k] = str(TMP / v)
for d in ("spool/inbox", "spool/outbox", "spool/tmp", "state", "etc", "var", "incidents"):
    (TMP / d).mkdir(parents=True, exist_ok=True)
sys.path.insert(0, os.path.dirname(__file__))
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_run as d  # noqa: E402

OWNER = 111222333
UID = os.getuid()


def update(text="/status", user=OWNER, chat=OWNER, chat_type="private", age=0, reply_to=None, is_bot=False):
    msg = {"from": {"id": user, "is_bot": is_bot}, "chat": {"id": chat, "type": chat_type},
           "date": int(time.time()) - age, "text": text}
    if reply_to:
        msg["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": 1, "message": msg}


def clear(*dirs):
    for sub in dirs:
        for p in (TMP / sub).iterdir():
            p.unlink()


class GatewayAccepts(unittest.TestCase):
    def test_only_fresh_private_owner_text(self):
        now = time.time()
        self.assertEqual(gw.accepted(update(), OWNER, OWNER, now), ("/status", None))
        for bad in (update(user=999), update(chat=999), update(chat_type="group"), update(is_bot=True),
                    update(age=gw.MAX_MESSAGE_AGE + 5), update(text="x" * 2001), {"update_id": 2, "edited_message": {}},
                    {"update_id": 3, "message": {"from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"}, "date": int(now)}}):
            self.assertIsNone(gw.accepted(bad, OWNER, OWNER, now), bad)

    def test_rate_limit(self):
        r = gw.RateLimit(3)
        self.assertEqual([r.allow(0), r.allow(1), r.allow(2), r.allow(3)], [True, True, True, False])
        self.assertTrue(r.allow(61))

    def test_token_format_checked(self):
        with self.assertRaises(SystemExit):
            gw.Telegram("not-a-token")
        gw.Telegram("123456789:" + "A" * 35)


class GatewayInterpret(unittest.TestCase):
    def test_commands(self):
        self.assertEqual(gw.interpret("/status", None), ("inbox", "status", ""))
        self.assertEqual(gw.interpret("/status@my_bot", None), ("inbox", "status", ""))
        self.assertEqual(gw.interpret("/details", None), ("inbox", "details", ""))
        self.assertEqual(gw.interpret("/details #A7F3", None), ("inbox", "details", "a7f3"))
        self.assertEqual(gw.interpret("/stop", None), ("inbox", "stop", ""))
        self.assertEqual(gw.interpret("/pause", None), ("inbox", "pause", ""))
        self.assertEqual(gw.interpret("/resume", None), ("inbox", "resume", ""))
        self.assertEqual(gw.interpret("/help", None)[0], "reply")

    def test_reply_details_uses_notification(self):
        self.assertEqual(gw.interpret("details", "beef"), ("inbox", "details", "beef"))
        self.assertEqual(gw.interpret("Logs", "beef"), ("inbox", "details", "beef"))
        self.assertEqual(gw.interpret("/details", "beef"), ("inbox", "details", "beef"))

    def test_free_text_and_bad_ids_never_reach_root(self):
        for text in ("restart immich please", "details", "/details ../../etc/shadow", "/details 1234;rm", "/elevate", ""):
            self.assertEqual(gw.interpret(text, None)[0], "reply", text)

    def test_handle_writes_inbox_and_maps_replies(self):
        clear("spool/inbox")
        g = gw.Gateway.__new__(gw.Gateway)
        g.owner_user = g.owner_chat = OWNER
        g.lock, g.rate, g.dropped, g.msg_map = __import__("threading").Lock(), gw.RateLimit(10), 0, {"42": "beef"}
        sent = []
        g.send = lambda text, silent=False, notif=None: sent.append(text)
        g.handle(update("details", reply_to=42), time.time())
        g.handle(update("/status", user=999), time.time())
        g.handle(update("hello"), time.time())
        files = list((TMP / "spool/inbox").iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text())[ "arg"], "beef")
        self.assertEqual(g.dropped, 1)
        self.assertEqual(len(sent), 1)  # the free-text reply


class RootInbox(unittest.TestCase):
    def setUp(self):
        clear("spool/inbox", "spool/outbox")

    def put(self, payload, name=None):
        name = name or f"{int(time.time() * 1000)}-{os.urandom(4).hex()}.json"
        p = TMP / "spool/inbox" / name
        p.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        return p

    def outbox(self):
        return [json.loads(p.read_text()) for p in sorted((TMP / "spool/outbox").iterdir())]

    def test_rejects_untrusted_files_and_always_empties_inbox(self):
        self.put({"cmd": "shell", "arg": ""})
        self.put({"cmd": "details", "arg": "../../x"})
        self.put({"cmd": "status", "arg": "extra"})
        self.put("not json")
        self.put({"cmd": "status"}, name="evil.json")
        self.put("x" * (cr.MAX_INBOX_BYTES + 10))
        target = TMP / "secret.txt"
        target.write_text("{}")
        os.symlink(target, TMP / "spool/inbox" / "1700000000000-deadbeef.json")
        self.assertEqual(cr.drain_inbox(UID), 0)
        self.assertEqual(list((TMP / "spool/inbox").iterdir()), [])
        self.assertEqual(self.outbox(), [])

    def test_wrong_owner_rejected(self):
        self.put({"cmd": "details", "arg": ""})
        self.assertEqual(cr.drain_inbox(UID + 1), 0)

    def test_details_flow(self):
        (TMP / "incidents" / "20261128T101010-alert.md").write_text(
            "# alert\nOUTCOME: RESOLVED\nSUMMARY: restarted sabnzbd\nEVIDENCE: token=abc123 sk-ant-oat01-SECRETSECRET\n")
        nid = cr.register_notification("20261128T101010-alert.md")
        self.put({"cmd": "details", "arg": nid})
        self.put({"cmd": "details", "arg": "ffff" if nid != "ffff" else "eeee"})
        self.assertEqual(cr.drain_inbox(UID), 2)
        out = self.outbox()
        self.assertIn("restarted sabnzbd", out[0]["text"])
        self.assertNotIn("abc123", out[0]["text"])
        self.assertNotIn("SECRETSECRET", out[0]["text"])
        self.assertIn("No notification", out[1]["text"])

    def test_details_latest_and_trim(self):
        (TMP / "incidents" / "big.md").write_text("A" * 10000)
        cr.register_notification("big.md", now=time.time() + 1000)
        text = cr.cmd_details("")
        self.assertLess(len(text), cr.DETAILS_MAX + 200)
        self.assertIn("trimmed", text)

    def test_index_capped(self):
        for i in range(cr.INDEX_KEEP + 20):
            cr.register_notification(None, now=i)
        self.assertEqual(len(cr.load_index()), cr.INDEX_KEEP)

    def test_pause_sets_stage_1_and_stops_dispatch(self):
        (TMP / "etc/stage").write_text("2\n")
        calls = []
        with patch.object(cr, "run", lambda *c, **k: calls.append(c) or type("R", (), {"returncode": 0 if c[0] == "systemctl" else 1, "stdout": ""})()):
            reply = cr.cmd_pause("")
        self.assertEqual((TMP / "etc/stage").read_text().strip(), "1")
        self.assertIn(("systemctl", "disable", "--now", cr.DISPATCH_TIMER), calls)
        self.assertIn("Stage 2 -> 1", reply)

    def test_status_summary(self):
        status = {"stage": 2, "disk": {"/": {"total": 100, "used": 61, "free": 39}},
                  "containers": [{"name": "a", "state": "running", "status": "Up 2h (healthy)"},
                                 {"name": "b", "state": "running", "status": "Up 1h (unhealthy)"},
                                 {"name": "c", "state": "exited", "status": "Exited (1)"}],
                  "failed_units": ["home-server-image-review.service"], "reboot_required": False}
        s = cr.summarize_status(status, dispatch_on=True, running=False)
        self.assertIn("stage 2 · disk / 61%", s)
        self.assertIn("1/3 ok · problems: b (unhealthy), c (exited)", s)
        self.assertIn("home-server-image-review.service", s)
        self.assertIn("dispatch on · session idle", s)


class NotifyRouting(unittest.TestCase):
    def setUp(self):
        clear("spool/outbox")
        for p in ((TMP / "etc/chat.json"), (TMP / "state/heartbeat")):
            p.unlink(missing_ok=True)

    def test_ntfy_when_chat_not_configured(self):
        with patch.object(d, "ntfy") as n:
            d.notify("[devops] RESOLVED: x", "summary", 3, "log.md")
        title = n.call_args[0][0]
        self.assertRegex(title, r"^\[devops\] RESOLVED: x #[0-9a-f]{4}$")
        self.assertEqual(cr.load_index()[title[-4:]]["log"], "log.md")

    def test_telegram_when_gateway_alive_and_ntfy_when_stale(self):
        (TMP / "etc/chat.json").write_text("{}")
        (TMP / "state/heartbeat").touch()
        with patch.object(d, "ntfy") as n:
            d.notify("[devops] UNRESOLVED: y", "summary", 4, "log.md")
        n.assert_not_called()
        item = json.loads(next((TMP / "spool/outbox").iterdir()).read_text())
        self.assertTrue(item["text"].startswith("[devops] UNRESOLVED: y #" + item["notif"]))
        old = time.time() - cr.HEARTBEAT_MAX_AGE - 10
        os.utime(TMP / "state/heartbeat", (old, old))
        with patch.object(d, "ntfy") as n:
            d.notify("[devops] UNRESOLVED: z", "summary", 4)
        n.assert_called_once()


class GatewayOutbox(unittest.TestCase):
    def test_flush_sends_maps_and_drops_stale(self):
        clear("spool/outbox")
        cr.queue_message("hello #beef", notif="beef")
        stale = TMP / "spool/outbox" / "1000000000000-00000000.json"
        stale.write_text(json.dumps({"text": "old", "ts": 0}))
        g = gw.Gateway.__new__(gw.Gateway)
        g.lock, g.msg_map, g.owner_chat = __import__("threading").Lock(), {}, OWNER
        g.tg = type("T", (), {"call": lambda self, m, p, timeout=20: {"message_id": 77}})()
        g.flush_outbox()
        self.assertEqual(list((TMP / "spool/outbox").iterdir()), [])
        self.assertEqual(g.msg_map, {"77": "beef"})

    def test_failed_send_keeps_item(self):
        clear("spool/outbox")
        cr.queue_message("retry me")
        g = gw.Gateway.__new__(gw.Gateway)
        g.lock, g.msg_map, g.owner_chat = __import__("threading").Lock(), {}, OWNER

        def boom(*a, **k):
            raise RuntimeError("telegram sendMessage HTTP 502")
        g.tg = type("T", (), {"call": boom})()
        with self.assertRaises(RuntimeError):
            g.flush_outbox()
        self.assertEqual(len(list((TMP / "spool/outbox").iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
