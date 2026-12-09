"""Kino's chat: the conversation worker, its tool limits, the quick commands, and the gateway's acknowledgement."""
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import curator as c  # noqa: E402
import devops_run as dr  # noqa: E402
import fakegram  # noqa: E402
from test_curator import FakeNet, MOVIES, curate, fake_jellyfin, reset  # noqa: E402


class FakeKino:
    """Stands in for run_agent: records each call and answers from a script (text, or an exception)."""

    def __init__(self, *answers, during=None):
        self.calls, self.answers, self.during = [], list(answers), during

    def __call__(self, prompt, session=None, resume=False, timeout=None, max_turns=None):
        self.calls.append({"prompt": prompt, "session": session, "resume": resume, "max_turns": max_turns})
        if self.during:
            self.during()
        answer = self.answers.pop(0) if self.answers else "Sure."
        if isinstance(answer, Exception):
            raise answer
        return answer, session


def outbox():
    return fakegram.drain(cr.SPOOL / "outbox")


class Conversation(unittest.TestCase):
    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        outbox()
        self.run_patch = patch.object(c.subprocess, "run")
        self.units = self.run_patch.start()

    def tearDown(self):
        self.run_patch.stop()
        c.RUN.unlink(missing_ok=True)

    def test_answers_in_kinos_chat_and_keeps_one_conversation(self):
        c.enqueue_chat("Hello", None)
        kino = FakeKino("Evening! **Heat** would suit a night like this.", "Glad you liked it.")
        self.assertEqual(c.chat(agent=kino), 1)
        reply, = outbox()
        self.assertEqual((reply["agent"], reply["thread"]), ("curator", None))
        self.assertIn("**Heat**", reply["blocks"][0]["text"])
        self.assertIn("Mode: CHAT", kino.calls[0]["prompt"])
        self.assertIn("<<<\nHello\n>>>", kino.calls[0]["prompt"])
        self.assertFalse(kino.calls[0]["resume"])
        c.enqueue_chat("thanks!", "88")
        c.chat(agent=kino)
        self.assertEqual((kino.calls[1]["session"], kino.calls[1]["resume"]), (kino.calls[0]["session"], True))  # same conversation
        self.assertEqual(outbox()[0]["thread"], "88")
        self.assertEqual(c.db().execute("SELECT COUNT(*) FROM chat_queue").fetchone()[0], 0)
        self.assertEqual([r["owner"] for r in c.db().execute("SELECT owner FROM chat_log")], ["Hello", "thanks!"])
        self.assertFalse(c.RUN.exists())  # the chat-mode run is closed again

    def test_a_reply_to_a_card_carries_the_card(self):
        c.enqueue_chat("why this one?", "91", "🎬 Tonight's programme")
        kino = FakeKino("Because…")
        c.chat(agent=kino)
        self.assertIn("(replying to your card: 🎬 Tonight's programme)\nwhy this one?", kino.calls[0]["prompt"])

    def test_lost_conversation_restarts_with_a_recap(self):
        c.enqueue_chat("Hello", None)
        kino = FakeKino("Hi there.", c.Refused("session not found"), "Fresh start, still here.")
        c.chat(agent=kino)
        c.enqueue_chat("what did I say?", None)
        c.chat(agent=kino)
        retry = kino.calls[2]
        self.assertFalse(retry["resume"])
        self.assertNotEqual(retry["session"], kino.calls[0]["session"])
        self.assertIn("EARLIER IN THIS CHAT", retry["prompt"])
        self.assertIn("owner: Hello", retry["prompt"])
        self.assertIn("Fresh start", outbox()[-1]["blocks"][0]["text"])

    def test_a_failed_run_still_answers(self):
        c.enqueue_chat("Hello", None)
        c.chat(agent=FakeKino(c.Refused("the curator agent failed: overloaded")))
        self.assertIn("lost my train of thought", outbox()[0]["blocks"][0]["text"])
        self.assertEqual(c.db().execute("SELECT COUNT(*) FROM chat_queue").fetchone()[0], 0)  # no retry loop

    def test_daily_limit(self):
        conn = c.db()
        for _ in range(c.DEFAULTS["chat_per_day"]):
            conn.execute("INSERT INTO chat_log(ts, owner, reply) VALUES(?,?,?)", (time.time(), "x", "y"))
        conn.commit()
        self.assertIn("all the chatting", c.enqueue_chat("one more", None))

    def test_waits_for_a_programme_run_and_says_so(self):
        held = c.take_lock(0)
        c.enqueue_chat("Hello", "5")
        with patch.object(c, "take_lock", side_effect=[c.Refused("busy"), open(os.devnull)]):
            c.chat(agent=FakeKino("Hi."))
        held.close()
        busy, reply = outbox()
        self.assertIn("middle of setting the programme", busy["text"])
        self.assertEqual((busy["thread"], busy["agent"]), ("5", "curator"))
        self.assertIn("Hi.", reply["blocks"][0]["text"])

    def test_rework_starts_a_programme_run_after_the_chat(self):
        def agent_reworks():
            c.Tools.__init__  # noqa: B018  (the tool runs as `curate rework` inside the chat)
            st = c.active_run()
            st["rework"] = True
            c.save_run(st)
        c.enqueue_chat("more noir on the shelves", None)
        c.chat(agent=FakeKino("On it: a programme card will follow.", during=agent_reworks))
        started = [call.args[0] for call in self.units.call_args_list if "home-server-curator.service" in call.args[0]]
        self.assertEqual(len(started), 1)


class ChatTools(unittest.TestCase):
    """In a chat, Kino may only suggest, propose-request, remember and rework."""

    def setUp(self):
        reset()
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "jellyfin_public_url": "https://tv.example.org"}))
        c.save_run({"id": "k", "mode": "chat", "started": time.time(), "read_only": False, "changes": [], "note": "",
                    "art_ids": [], "left": {"requests": 1, "suggest": 2, "remember": 1, "rework": 1}})
        outbox()

    def tearDown(self):
        self.patch.stop()
        c.RUN.unlink(missing_ok=True)

    def test_programme_writes_are_refused_in_chat(self):
        rc, out = curate("shelf", "noir", "Noir", "Dark streets", f"{MOVIES[0]['Id']},{MOVIES[1]['Id']}")
        self.assertEqual(rc, 1)
        self.assertIn("in a chat you can only", out)
        rc, out = curate("playlist", "7" * 32, MOVIES[0]["Id"])
        self.assertIn("in a chat you can only", out)

    def test_suggest_posts_a_card_with_an_open_button_at_once(self):
        with patch.object(c.attention, "quiet", return_value=True):  # chat answers are never held overnight
            rc, out = curate("suggest", MOVIES[0]["Id"], "A sharp little film for a weeknight.")
        self.assertEqual(rc, 0, out)
        card, = outbox()
        self.assertEqual(card["agent"], "curator")
        url = next(e["url"] for b in card["blocks"] if b["type"] == "actions" for e in b["elements"])
        self.assertEqual(url, f"https://tv.example.org/web/#/details?id={MOVIES[0]['Id']}")
        rc, out = curate("suggest", "0" * 32, "not ours")
        self.assertIn("in the library", out)
        self.assertTrue(out.startswith("REFUSED"))

    def test_remember_and_rework_keep_the_owners_words(self):
        self.assertEqual(curate("remember", "No horror for Ron.")[0], 0)
        self.assertEqual(curate("rework", "More film noir on the front shelves.")[0], 0)
        self.assertIn("limit", curate("rework", "again")[1])
        self.assertEqual(c.taste_profile(c.db())["owner_words"][:2], ["More film noir on the front shelves.", "No horror for Ron."])
        self.assertTrue(c.active_run()["rework"])

    def test_chat_tools_are_refused_in_a_programme_run(self):
        c.save_run({"id": "p", "started": time.time(), "read_only": False, "changes": [], "note": "", "art_ids": [],
                    "left": {cap: 5 for cap in c.CAPS}})
        self.assertIn("only for a chat", curate("remember", "x y z")[1])


class QuickCommands(unittest.TestCase):
    def setUp(self):
        reset()
        outbox()

    def test_gateway_maps_kinos_menu(self):
        self.assertEqual(gw.interpret("/requests", None, "curator"), ("inbox", "kino_requests", ""))
        self.assertEqual(gw.interpret("/new@kino_bot", None, "curator"), ("inbox", "kino_new", ""))
        self.assertEqual(gw.interpret("/pick", None, "curator")[:2], ("inbox", "message"))
        self.assertEqual(gw.interpret("requests please", None, "curator")[1], "message")  # free text stays a chat
        self.assertEqual(gw.interpret("/requests", None, "marvin")[1], "message")  # not a Marvin command
        self.assertIn("/pick", gw.CURATOR_HELP)
        self.assertEqual([c for c, _ in gw.COMMANDS["curator"]], ["pick", "requests", "new", "memory", "help"])

    def test_root_accepts_them_only_as_commands(self):
        for cmd in ("kino_requests", "kino_new"):
            path = cr.SPOOL / "inbox" / f"{time.time_ns()}-0000abcd.json"
            path.write_text(json.dumps({"cmd": cmd, "arg": "", "agent": "curator"}))
            self.assertIsNotNone(cr.read_request(path, os.getuid()))
            path.write_text(json.dumps({"cmd": cmd, "arg": "x", "agent": "curator"}))
            self.assertIsNone(cr.read_request(path, os.getuid()))
            path.unlink()

    def test_requests_card(self):
        now = time.time()
        rows = [({"title": "Heat", "year": "1995", "by": "Ron"}, "pending", now - 600),
                ({"title": "Slow Horses", "year": "2022", "by": "Ann"}, "available", now - 2 * 86400)]
        text, blocks = cards.kino_requests_card(rows, now)
        body = blocks[0]["text"]["text"]
        self.assertIn("🙋 *Heat (1995)*: waiting for you · Ron, 10 min ago", body)
        self.assertIn("✅ *Slow Horses (2022)*: in Jellyfin · Ann, 2 days ago", body)
        self.assertIn("1 waiting for you", json.dumps(blocks))
        self.assertIn("Nobody", json.dumps(cards.kino_requests_card([])[1]))

    def test_new_card_links_only_with_https(self):
        rows = [{"id": "a" * 32, "title": "Heat", "type": "Movie", "added": "2026-12-08", "asked_by": "Ron"}]
        _, blocks = cards.kino_new_card(rows, 1, 14, "https://tv.example.org")
        self.assertIn("asked by Ron", blocks[0]["text"]["text"])
        self.assertEqual(blocks[1]["elements"][0]["url"], f"https://tv.example.org/web/#/details?id={'a' * 32}")
        _, blocks = cards.kino_new_card(rows, 1, 14, "http://insecure.example.org")
        self.assertFalse(any(b["type"] == "actions" for b in blocks))


class Acknowledgement(unittest.TestCase):
    """The owner sees at once that a message arrived, and "typing..." until the answer lands."""

    def setUp(self):
        reset()
        fakegram.drain(cr.SPOOL / "inbox")

    def test_message_gets_a_reaction_and_typing_until_the_answer(self):
        g = fakegram.gateway()
        kino = g.bots["curator"]
        now = time.time()
        g.on_update("curator", {"message": fakegram.message("something light for tonight?", mid=40)}, now)
        react = [p for m, p in kino.calls if m == "setMessageReaction"]
        self.assertEqual(react, [{"chat_id": fakegram.OWNER, "message_id": 40, "reaction": [{"type": "emoji", "emoji": "👀"}]}])
        self.assertIn("sendChatAction", kino.methods())
        g.typing_tick(now + 4)
        self.assertEqual(kino.methods().count("sendChatAction"), 2)
        g.send("curator", "Try Heat.")
        g.typing_tick(now + 8)
        self.assertEqual(kino.methods().count("sendChatAction"), 2)  # the answer ended it
        self.assertEqual(g.bots["marvin"].calls, [])  # Marvin's chat untouched

    def test_typing_gives_up_after_a_while(self):
        g = fakegram.gateway()
        now = time.time()
        g.on_update("marvin", {"message": fakegram.message("is sonarr ok?", mid=41)}, now)
        g.typing_tick(now + gw.TYPING_FOR + 1)
        self.assertEqual(g.bots["marvin"].methods().count("sendChatAction"), 1)
        self.assertEqual(g.typing, {})

    def test_commands_get_typing_but_no_reaction(self):
        g = fakegram.gateway()
        g.on_update("curator", {"message": fakegram.message("/requests", mid=42)}, time.time())
        self.assertNotIn("setMessageReaction", g.bots["curator"].methods())
        self.assertIn("sendChatAction", g.bots["curator"].methods())
        self.assertEqual([r["cmd"] for r in fakegram.drain(cr.SPOOL / "inbox")], ["kino_requests"])

    def test_a_failed_reaction_never_loses_the_message(self):
        g = fakegram.gateway(curator=fakegram.FakeBot(fail={"setMessageReaction": "Bad Request", "sendChatAction": "Bad Request"}))
        g.on_update("curator", {"message": fakegram.message("hi", mid=43)}, time.time())
        self.assertEqual([r["arg"] for r in fakegram.drain(cr.SPOOL / "inbox")], ["hi"])


class MarvinSeesTaps(unittest.TestCase):
    def test_owner_taps_in_context(self):
        cr.AUDIT.parent.mkdir(parents=True, exist_ok=True)
        stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S+0200", time.localtime(time.time() - ago))  # noqa: E731
        rows = [{"ts": stamp(30 * 3600), "event": "command", "cmd": "pause", "arg": ""},
                {"ts": stamp(600), "event": "command", "cmd": "snooze", "arg": "1h"},
                {"ts": stamp(500), "event": "command", "cmd": "message", "arg": "12 chars"},
                {"ts": stamp(400), "event": "rejected", "file": "x"},
                {"ts": stamp(300), "event": "command", "cmd": "deny", "arg": ""}]
        cr.AUDIT.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
        taps = dr.owner_taps()
        self.assertIn("the owner snoozed you (1h)", taps)
        self.assertIn("the owner denied the root request", taps)
        self.assertNotIn("paused", taps)  # older than a day
        self.assertNotIn("message", taps)
        self.assertIn("THE OWNER'S OWN COMMANDS AND BUTTON TAPS", dr.context_block())


if __name__ == "__main__":
    unittest.main()
