import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402  (must come before the modules under test)
TMP = testenv.ROOT
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_run as d  # noqa: E402
from fakegram import OWNER, STRANGER, FakeBot, gateway, message, drain  # noqa: E402

UID = os.getuid()


def clear(*dirs):
    for sub in dirs:
        for p in (TMP / sub).iterdir():
            p.unlink()


def inbox():
    return drain(TMP / "spool/inbox")


class OwnerText(unittest.TestCase):
    def test_only_fresh_plain_owner_messages_in_the_private_chat(self):
        now = time.time()
        self.assertEqual(gw.owner_text(message(), OWNER, now), "status")
        for bad in (message(uid=STRANGER, chat=STRANGER), message(uid=STRANGER), message(chat=-100123, ctype="group"),
                    message(is_bot=True), message(age=gw.MAX_MESSAGE_AGE + 5), message(text="x" * 2001), message(text="  "),
                    {**message(), "date": "garbage"}, {**message(), "text": None}):
            self.assertIsNone(gw.owner_text(bad, OWNER, now), bad)

    def test_token_format_checked(self):
        for bad in ("not-a-token", "xoxb-123-456-" + "a" * 24, "12:short"):
            with self.assertRaises(SystemExit):
                gw.Telegram(bad)
        gw.Telegram("123456789:AA" + "a" * 33)

    def test_rate_limit(self):
        r = gw.RateLimit(3)
        self.assertEqual([r.allow(0), r.allow(1), r.allow(2), r.allow(3)], [True, True, True, False])
        self.assertTrue(r.allow(61))


class TelegramRetries(unittest.TestCase):
    """The real client against a fake connection: passing network trouble is retried, ambiguous sends are not."""

    def client(self, outcomes):
        bot = gw.Telegram("123456789:" + "A" * 35)
        seen = []

        class Resp:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return self.body

        def open_(req, timeout):
            seen.append(req.full_url.rsplit("/", 1)[1])
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return Resp(json.dumps({"ok": True, "result": out}).encode())
        bot._opener = type("O", (), {"open": staticmethod(open_)})()
        return bot, seen

    def test_connect_failure_retried_even_for_send(self):
        bot, seen = self.client([gw.URLError("down"), {"message_id": 5}])
        with patch.object(gw.time, "sleep"):
            self.assertEqual(bot.call("sendMessage", chat_id=1, text="x"), {"message_id": 5})
        self.assertEqual(seen, ["sendMessage", "sendMessage"])

    def test_timeout_retried_for_pin_but_not_for_send(self):
        bot, seen = self.client([TimeoutError(), True])
        with patch.object(gw.time, "sleep"):
            self.assertTrue(bot.call("pinChatMessage", chat_id=1, message_id=2))
        bot, seen = self.client([TimeoutError(), {"message_id": 5}])
        with patch.object(gw.time, "sleep"), self.assertRaises(gw.TelegramError):
            bot.call("sendMessage", chat_id=1, text="x")  # it may have arrived: never send twice
        self.assertEqual(seen, ["sendMessage"])

    def test_gives_up_after_two_retries_and_never_retries_polling(self):
        bot, seen = self.client([gw.URLError("down")] * 3)
        with patch.object(gw.time, "sleep"), self.assertRaises(gw.TelegramError) as ctx:
            bot.call("editMessageText", chat_id=1)
        self.assertEqual(len(seen), 3)
        self.assertNotIn("AAAA", str(ctx.exception))  # the token never shows up in errors
        bot, seen = self.client([gw.URLError("down")])
        with self.assertRaises(gw.TelegramError):
            bot.call("getUpdates", timeout=0)
        self.assertEqual(len(seen), 1)


class Interpret(unittest.TestCase):
    def test_commands_are_exact_words(self):
        for word in ("status", "Status", "stop", "pause", "resume", "/status", "!stop", "/status@marvin_home_bot"):
            self.assertEqual(gw.interpret(word, None), ("inbox", word.lstrip("/!").split("@")[0].lower(), ""))
        self.assertEqual(gw.interpret("details", None), ("inbox", "details", ""))
        self.assertEqual(gw.interpret("/details #A7F3", None), ("inbox", "details", "a7f3"))
        self.assertEqual(gw.interpret("/home", None), ("inbox", "home", ""))
        for word in ("help", "/start", "/help"):
            self.assertEqual(gw.interpret(word, None)[0], "reply")

    def test_reply_details_uses_notification(self):
        self.assertEqual(gw.interpret("details", "beef"), ("inbox", "details", "beef"))
        self.assertEqual(gw.interpret("Logs", "beef"), ("inbox", "details", "beef"))

    def test_free_text_goes_to_agent_never_as_a_command(self):
        for text in ("stop restarting immich", "pause please", "restart immich", "elevate", "status now"):
            self.assertEqual(gw.interpret(text, None), ("inbox", "message", text), text)
        self.assertEqual(gw.interpret("forget", None), ("inbox", "forget", ""))
        for text in ("details ../../etc/shadow", "details 1234;rm", ""):
            self.assertEqual(gw.interpret(text, None)[0], "reply", text)

    def test_curator_chat_has_no_marvin_commands(self):
        """In the curator's chat everything but help is feedback for the curator: "pause" there must not pause Marvin."""
        for text in ("pause", "/status", "stop", "less neon please"):
            self.assertEqual(gw.interpret(text, None, "curator"), ("inbox", "message", text), text)
        self.assertEqual(gw.interpret("/start", None, "curator")[0], "reply")


class Receiving(unittest.TestCase):
    def setUp(self):
        clear("spool/inbox")

    def test_updates_handled_once_and_strangers_dropped(self):
        bot = FakeBot([{"update_id": 5, "message": message("status")},
                       {"update_id": 6, "message": message("pause", uid=STRANGER, chat=STRANGER)},
                       {"update_id": 7, "message": message("pause", chat=-100555, ctype="group")},
                       {"update_id": 8, "message": message("status", age=3600)}])
        g = gateway(bot)
        g.poll_once("marvin", timeout=0)
        g.poll_once("marvin", timeout=0)
        self.assertEqual([(r["cmd"], r["thread"], r["agent"]) for r in inbox()], [("status", None, "marvin")])
        polls = [p for m, p in bot.calls if m == "getUpdates"]
        self.assertEqual(polls[1]["offset"], 9)  # acknowledged, never fetched again
        self.assertEqual(gw.Gateway({"marvin": bot}, OWNER).offsets, {"marvin": 9})  # survives a restart

    def test_swipe_reply_maps_to_notification_and_quotes_the_question(self):
        g = gateway()
        g.msg_map["marvin:101"] = "beef"
        g.on_update("marvin", {"message": message("why did it fail?", mid=12, reply_to=101)}, time.time())
        g.on_update("marvin", {"message": message("hello there", mid=13)}, time.time())
        got = [(r["arg"], r["thread"], r["notif"]) for r in inbox()]
        self.assertEqual(got, [("why did it fail?", "12", "beef"), ("hello there", None, None)])

    def test_each_bot_feeds_its_own_agent(self):
        g = gateway()
        g.msg_map["marvin:101"] = "beef"
        g.on_update("curator", {"message": message("more film noir", reply_to=101)}, time.time())  # 101 in the curator chat is another message
        r = inbox()[0]
        self.assertEqual((r["cmd"], r["arg"], r["notif"], r["agent"]), ("message", "more film noir", None, "curator"))

    def test_help_answered_locally(self):
        g = gateway()
        g.on_update("marvin", {"message": message("/start")}, time.time())
        self.assertEqual(inbox(), [])
        self.assertIn("Marvin", g.bots["marvin"].sent()[0]["text"])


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
        self.put({"cmd": "status", "arg": "", "thread": "1800000000.000001"})
        self.put({"cmd": "status", "arg": "", "agent": "someone"})
        self.put({"cmd": "pause", "arg": "", "agent": "curator"})  # the curator's chat cannot pause Marvin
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
            "xoxb-111-222-SLACKSECRETSLACKSECRET 123456789:AAtelegramSECRETtelegramSECRETtelegram\n")
        nid = cr.register_notification("20261128T101010-alert.md")
        self.put({"cmd": "details", "arg": nid, "thread": "4711"})
        self.put({"cmd": "details", "arg": "ffff" if nid != "ffff" else "eeee"})
        self.assertEqual(cr.drain_inbox(UID), 2)
        out = sorted(self.outbox(), key=lambda o: o["thread"] is None)  # same-millisecond files: order by content
        self.assertIn("restarted sabnzbd", out[0]["text"])
        self.assertEqual(out[0]["thread"], "4711")
        for secret in ("abc123", "SECRETSECRET", "SLACKSECRET", "telegramSECRET"):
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

    def test_chat_when_gateway_alive_and_ntfy_when_stale(self):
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

    def test_flush_sends_escaped_replies_and_drops_stale(self):
        cr.queue_message("hello <b>&</b> #beef", notif="beef")
        cr.queue_message("answer", thread="4711", silent=True)
        cr.queue_message("🎬 Tonight's programme", agent="curator", key="prog")
        stale = TMP / "spool/outbox" / "1000000000000-00000000.json"
        stale.write_text(json.dumps({"text": "old", "ts": 0}))
        g = gateway()
        g.flush_outbox()
        self.assertEqual(list((TMP / "spool/outbox").iterdir()), [])
        sent = g.bots["marvin"].sent()
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["text"], "hello &lt;b&gt;&amp;&lt;/b&gt; #beef")
        self.assertEqual((sent[0]["chat_id"], sent[0]["parse_mode"], sent[0]["disable_notification"]), (OWNER, "HTML", False))
        self.assertNotIn("reply_parameters", sent[0])
        self.assertEqual(sent[1]["reply_parameters"]["message_id"], 4711)
        self.assertTrue(sent[1]["disable_notification"])
        self.assertEqual(g.bots["curator"].sent()[0]["text"], "🎬 Tonight&#x27;s programme".replace("&#x27;", "'"))
        self.assertEqual(g.msg_map, {"marvin:101": "beef"})
        self.assertEqual(g.key_map, {"prog": "curator:101"})

    def test_follow_up_replies_to_its_notification(self):
        cr.queue_message("first", notif="cafe")
        cr.queue_message("follow-up result", reply_to_notif="cafe")
        g = gateway()
        g.flush_outbox()
        self.assertEqual(g.bots["marvin"].sent()[1]["reply_parameters"]["message_id"], 101)

    def test_curator_falls_back_to_marvins_bot(self):
        cr.queue_message("🧹 Clear out X?", agent="curator")
        g = gateway(curator=False)
        g.flush_outbox()
        self.assertEqual(len(g.bots["marvin"].sent()), 1)

    def test_failed_send_keeps_item(self):
        cr.queue_message("retry me")
        g = gateway(FakeBot(fail={"sendMessage": "Bad Gateway"}))
        with self.assertRaises(gw.TelegramError):
            g.flush_outbox()
        self.assertEqual(len(list((TMP / "spool/outbox").iterdir())), 1)

    def test_markup_refused_is_sent_plain(self):
        cr.queue_message("x", blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": "*odd* card"}}])
        bot = FakeBot(fail={"sendMessage": ["Bad Request: can't parse entities: unclosed tag"]})
        gateway(bot).flush_outbox()
        retry = bot.sent()[1]
        self.assertNotIn("parse_mode", retry)
        self.assertEqual(retry["text"], "odd card")


if __name__ == "__main__":
    unittest.main()
