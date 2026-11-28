import json
import os
import sys
import tempfile
import threading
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

OWNER = "U0OWNER01"
UID = os.getuid()


def ts(offset=0.0):
    return f"{time.time() + offset:.6f}"


def msg(text="status", user=OWNER, age=0, **extra):
    return {"type": "message", "user": user, "text": text, "ts": ts(-age), **extra}


def clear(*dirs):
    for sub in dirs:
        for p in (TMP / sub).iterdir():
            p.unlink()


class FakeSlack:
    """Records calls; serves canned history and thread replies."""

    def __init__(self, history=(), replies=None):
        self.history, self.replies, self.calls, self.n = list(history), replies or {}, [], 0

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "conversations.history":
            return {"messages": self.history}
        if method == "conversations.replies":
            return {"messages": self.replies.get(params["ts"], [])}
        if method == "chat.postMessage":
            self.n += 1
            return {"ts": f"1800000000.{self.n:06d}"}
        raise AssertionError(method)


def gateway(slack, msg_map=None):
    g = gw.Gateway.__new__(gw.Gateway)
    g.slack, g.owner_user, g.channel = slack, OWNER, "D0BOTDM01"
    g.lock, g.rate, g.msg_map = threading.Lock(), gw.RateLimit(20), dict(msg_map or {})
    g.last_top, g.seen_replies = ts(-60), {}
    return g


def posted(slack):
    return [p for m, p in slack.calls if m == "chat.postMessage"]


def inbox():
    return [json.loads(p.read_text()) for p in sorted((TMP / "spool/inbox").iterdir())]


class OwnerText(unittest.TestCase):
    def test_only_fresh_plain_owner_messages(self):
        now = time.time()
        self.assertEqual(gw.owner_text(msg(), OWNER, now), "status")
        for bad in (msg(user="U0STRANGER"), msg(bot_id="B1"), msg(subtype="message_changed"), msg(subtype="bot_message"),
                    msg(age=gw.MAX_MESSAGE_AGE + 5), msg(text="x" * 2001), msg(text="  "), {**msg(), "ts": "garbage"},
                    {**msg(), "type": "reaction_added"}):
            self.assertIsNone(gw.owner_text(bad, OWNER, now), bad)

    def test_escape_blocks_mentions_and_links(self):
        self.assertEqual(gw.escape("<!channel> & <http://x|y>"), "&lt;!channel&gt; &amp; &lt;http://x|y&gt;")

    def test_token_format_checked(self):
        for bad in ("not-a-token", "xoxp-1-2-" + "a" * 30, "123456789:" + "A" * 35):
            with self.assertRaises(SystemExit):
                gw.Slack(bad)
        gw.Slack("xoxb-123-456-" + "a" * 24)

    def test_rate_limit(self):
        r = gw.RateLimit(3)
        self.assertEqual([r.allow(0), r.allow(1), r.allow(2), r.allow(3)], [True, True, True, False])
        self.assertTrue(r.allow(61))


class Interpret(unittest.TestCase):
    def test_commands_are_exact_words(self):
        for word in ("status", "Status", "stop", "pause", "resume", "/status", "!stop"):
            self.assertEqual(gw.interpret(word, None), ("inbox", word.lstrip("/!").lower(), ""))
        self.assertEqual(gw.interpret("details", None), ("inbox", "details", ""))
        self.assertEqual(gw.interpret("details #A7F3", None), ("inbox", "details", "a7f3"))
        self.assertEqual(gw.interpret("help", None)[0], "reply")

    def test_thread_reply_details_uses_notification(self):
        self.assertEqual(gw.interpret("details", "beef"), ("inbox", "details", "beef"))
        self.assertEqual(gw.interpret("Logs", "beef"), ("inbox", "details", "beef"))

    def test_free_text_goes_to_agent_never_as_a_command(self):
        for text in ("stop restarting immich", "pause please", "restart immich", "elevate", "status now"):
            self.assertEqual(gw.interpret(text, None), ("inbox", "message", text), text)
        self.assertEqual(gw.interpret("forget", None), ("inbox", "forget", ""))
        for text in ("details ../../etc/shadow", "details 1234;rm", ""):
            self.assertEqual(gw.interpret(text, None)[0], "reply", text)


class Polling(unittest.TestCase):
    def setUp(self):
        clear("spool/inbox")

    def test_new_top_level_owner_messages_only_once(self):
        old = msg("status", age=120)  # before last_top: already handled
        new = msg("status")
        stranger = msg("pause", user="U0STRANGER")
        slack = FakeSlack([old, new, stranger])
        g = gateway(slack)
        g.poll_once(time.time())
        g.poll_once(time.time())
        self.assertEqual([r["cmd"] for r in inbox()], ["status"])
        self.assertIsNone(inbox()[0]["thread"])

    def test_thread_reply_maps_to_notification_and_answers_in_thread(self):
        parent = {"type": "message", "bot_id": "B1", "text": "[devops] RESOLVED #beef", "ts": ts(-30), "latest_reply": ts(-1)}
        reply = msg("details", age=1, thread_ts=parent["ts"])
        slack = FakeSlack([parent], {parent["ts"]: [parent, reply]})
        g = gateway(slack, {parent["ts"]: "beef"})
        g.poll_once(time.time())
        g.poll_once(time.time())  # latest_reply already seen: no second request
        req = inbox()
        self.assertEqual(len(req), 1)
        self.assertEqual((req[0]["cmd"], req[0]["arg"], req[0]["thread"]), ("details", "beef", parent["ts"]))
        self.assertEqual(sum(1 for m, _ in slack.calls if m == "conversations.replies"), 1)

    def test_free_text_queued_with_thread_notification(self):
        parent = {"type": "message", "bot_id": "B1", "text": "[devops] UNRESOLVED #beef", "ts": ts(-30), "latest_reply": ts(-1)}
        slack = FakeSlack([msg("hello there"), parent], {parent["ts"]: [parent, msg("why did it fail?", age=1, thread_ts=parent["ts"])]})
        gateway(slack, {parent["ts"]: "beef"}).poll_once(time.time())
        got = sorted((r["arg"], r["notif"]) for r in inbox())
        self.assertEqual(got, [("hello there", None), ("why did it fail?", "beef")])
        self.assertEqual(posted(slack), [])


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
        self.put({"cmd": "status", "arg": "", "thread": "not-a-ts"})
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

    def test_details_flow_answers_in_thread_and_redacts(self):
        (TMP / "incidents" / "20261128T101010-alert.md").write_text(
            "# alert\nOUTCOME: RESOLVED\nSUMMARY: restarted sabnzbd\nEVIDENCE: token=abc123 sk-ant-oat01-SECRETSECRET "
            "xoxb-111-222-SLACKSECRETSLACKSECRET\n")
        nid = cr.register_notification("20261128T101010-alert.md")
        self.put({"cmd": "details", "arg": nid, "thread": "1800000000.000001"})
        self.put({"cmd": "details", "arg": "ffff" if nid != "ffff" else "eeee"})
        self.assertEqual(cr.drain_inbox(UID), 2)
        out = sorted(self.outbox(), key=lambda o: o["thread"] is None)  # same-millisecond files: order by content
        self.assertIn("restarted sabnzbd", out[0]["text"])
        self.assertEqual(out[0]["thread"], "1800000000.000001")
        for secret in ("abc123", "SECRETSECRET", "SLACKSECRET"):
            self.assertNotIn(secret, out[0]["text"])
        self.assertIn("No notification", out[1]["text"])
        self.assertIsNone(out[1]["thread"])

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

    def test_slack_when_gateway_alive_and_ntfy_when_stale(self):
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
    def setUp(self):
        clear("spool/outbox")

    def test_flush_sends_escaped_maps_threads_and_drops_stale(self):
        cr.queue_message("hello <!channel> #beef", notif="beef")
        cr.queue_message("answer", thread="1800000000.000009")
        stale = TMP / "spool/outbox" / "1000000000000-00000000.json"
        stale.write_text(json.dumps({"text": "old", "ts": 0}))
        slack = FakeSlack()
        g = gateway(slack)
        g.flush_outbox()
        self.assertEqual(list((TMP / "spool/outbox").iterdir()), [])
        sent = posted(slack)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("<!channel>", sent[0]["text"])
        self.assertNotIn("thread_ts", sent[0])
        self.assertEqual(sent[1]["thread_ts"], "1800000000.000009")
        self.assertEqual(g.msg_map, {"1800000000.000001": "beef"})

    def test_failed_send_keeps_item(self):
        cr.queue_message("retry me")
        g = gateway(None)

        def boom(*a, **k):
            raise RuntimeError("slack chat.postMessage HTTP 502")
        g.slack = type("S", (), {"call": boom})()
        with self.assertRaises(RuntimeError):
            g.flush_outbox()
        self.assertEqual(len(list((TMP / "spool/outbox").iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
