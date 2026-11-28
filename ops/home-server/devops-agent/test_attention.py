"""Marvin phase C: quiet hours, snooze, held messages, digest, feedback."""
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import attention as at  # noqa: E402
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402

d.LOCK = ev.VAR / "session.lock"


def sast(h, m=0):
    return datetime(2026, 12, 1, h, m, tzinfo=at.TZ).timestamp()


def reset():
    for p in (at.STATE, ev.DB, ev.CURRENT_RUN, cr.VAR / "notifications.json", cr.VAR / "feedback.jsonl"):
        p.unlink(missing_ok=True)
    for folder in (cr.SPOOL / "outbox", cr.SPOOL / "inbox"):
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.iterdir():
            p.unlink()
    cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.write_text("{}")
    cr.GATEWAY_STATE.mkdir(parents=True, exist_ok=True)
    (cr.GATEWAY_STATE / "heartbeat").touch()


def outbox():
    return [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]


class QuietHours(unittest.TestCase):
    def test_window(self):
        with patch.object(at, "QUIET_OFF", False):
            self.assertEqual([at.quiet(sast(h, m)) for h, m in ((21, 59), (22, 0), (3, 0), (6, 59), (7, 0), (12, 0))],
                             [False, True, True, True, False, False])

    def test_off_switch(self):
        with patch.object(at, "QUIET_OFF", True):
            self.assertFalse(at.quiet(sast(3)))


class Snooze(unittest.TestCase):
    def setUp(self):
        reset()

    def test_snooze_hours_morning_and_invalid(self):
        now = sast(14)
        self.assertEqual(at.snooze("2h", now), now + 7200)
        self.assertEqual(at.snooze("morning", now), sast(7) + 86400)
        self.assertEqual(at.snooze("morning", sast(5)), sast(7))  # before 07:00: this morning
        for bad in ("0h", "13h", "forever", "2"):
            with self.assertRaises(ValueError):
                at.snooze(bad, now)
        at.snooze("2h", now)
        self.assertTrue(at.unsnooze(now))
        self.assertFalse(at.unsnooze(now))

    def test_snooze_end_fires_once_with_held_items(self):
        now = time.time()
        at.snooze("1h", now)
        at.hold("[Marvin] RESOLVED: x #beef", "beef", now)
        self.assertFalse(at.snooze_just_ended(now + 60))
        with patch.object(at, "quiet", return_value=False):
            self.assertTrue(at.snooze_just_ended(now + 3601))
            self.assertFalse(at.snooze_just_ended(now + 3700))


    def test_manual_unsnooze_releases_held_on_next_tick(self):
        now = time.time()
        at.snooze("3h", now)
        at.hold("[Marvin] RESOLVED: x #beef", "beef", now)
        self.assertTrue(at.unsnooze(now + 10))
        with patch.object(at, "quiet", return_value=False):
            self.assertTrue(at.snooze_just_ended(now + 20))


class Holding(unittest.TestCase):
    def setUp(self):
        reset()

    def test_only_low_priority_progress_is_held(self):
        at.snooze("1h")
        with patch.object(d, "ntfy") as ntfy:
            d.notify("[Marvin] RESOLVED: a", "fixed", 3, kind="report")
            d.notify("[Marvin] UNRESOLVED: b", "needs you", 4, kind="report")
            d.notify("[Marvin] ROOT REQUESTED", "root?", 5, kind="approval")
            d.notify("[Marvin] digest", "summary", 3, kind="digest")
            d.notify("[Marvin] RESOLVED: c", "fixed", 3, kind="report", update_key="progress-x")  # an edit never buzzes
        ntfy.assert_not_called()
        sent = [o["text"].split(" #")[0] for o in outbox()]
        self.assertEqual(sent, ["[Marvin] UNRESOLVED: b", "[Marvin] ROOT REQUESTED", "[Marvin] digest", "[Marvin] RESOLVED: c"])
        self.assertEqual([h["title"].split(" #")[0] for h in at.load()["held"]], ["[Marvin] RESOLVED: a"])

    def test_no_live_card_while_holding(self):
        at.snooze("1h")
        ev.enqueue("alert", {"codes": ["sabnzbd_unavailable"]})
        with patch.object(d, "run_claude", lambda p, s, r: ("OUTCOME: RESOLVED\nINCIDENT: sabnzbd_unavailable\nSUMMARY: ok", False, 2)), \
                patch.object(d, "ntfy"), patch.object(cr, "publish_home"):
            d.work()
        self.assertEqual([o for o in outbox() if o.get("type", "message") == "message"], [])  # nothing buzzed
        self.assertEqual(len(at.load()["held"]), 1)


class Digest(unittest.TestCase):
    def setUp(self):
        reset()

    def test_nothing_to_say_sends_nothing(self):
        self.assertFalse(d.digest("morning"))
        self.assertEqual(outbox(), [])

    def test_digest_groups_and_clears(self):
        now = time.time()
        at.hold("[Marvin] RESOLVED: sabnzbd_unavailable #a1b2", "a1b2", now)
        at.hold("[Marvin] NO-ACTION-NEEDED: drill #c3d4", "c3d4", now)
        cr.register_notification(None, now=now, title="[Marvin] UNRESOLVED: jellyfin_unavailable", kind="report")
        self.assertTrue(d.digest("morning", now + 10))
        card = outbox()[-1]
        flat = json.dumps(card["blocks"], ensure_ascii=False)
        self.assertTrue(card["text"].startswith("☀️ Morning!"))
        for needle in ("Flagged for you", "UNRESOLVED: jellyfin_unavailable", "Sorted while you were away", "sabnzbd_unavailable",
                       "Other updates I held back", "NO-ACTION-NEEDED: drill"):
            self.assertIn(needle, flat)
        self.assertEqual(at.load().get("held", []), [])
        self.assertFalse(d.digest("morning", now + 20))  # already summarised

    def test_morning_digest_waits_for_snooze(self):
        at.hold("[Marvin] RESOLVED: x #a1b2", "a1b2")
        at.snooze("3h")
        self.assertFalse(d.digest("morning"))
        self.assertEqual(len(at.load()["held"]), 1)


class Commands(unittest.TestCase):
    def setUp(self):
        reset()

    def test_snooze_unsnooze_and_feedback(self):
        self.assertIn("Snoozed until", cr.cmd_snooze("2h"))
        self.assertIn("back to telling you", cr.cmd_unsnooze(""))
        nid = cr.register_notification("x.md", title="[Marvin] RESOLVED: y", kind="report", session="s1")
        kind, text = cr.cmd_feedback(f"down:{nid}")
        self.assertEqual(kind, "ephemeral")
        row = json.loads((cr.VAR / "feedback.jsonl").read_text().splitlines()[-1])
        self.assertEqual((row["vote"], row["nid"], row["session"]), ("down", nid, "s1"))

    def test_inbox_validation_and_ephemeral(self):
        for cmd, arg in (("snooze", "forever"), ("feedback", "maybe:beef"), ("feedback", "up:../x")):
            (cr.SPOOL / "inbox" / f"{time.time_ns()}-{os.urandom(4).hex()}.json").write_text(json.dumps({"cmd": cmd, "arg": arg}))
        self.assertEqual(cr.drain_inbox(os.getuid()), 0)
        nid = cr.register_notification(None, title="t", kind="owner")
        (cr.SPOOL / "inbox" / f"{time.time_ns()}-{os.urandom(4).hex()}.json").write_text(json.dumps({"cmd": "feedback", "arg": f"up:{nid}"}))
        self.assertEqual(cr.drain_inbox(os.getuid()), 1)
        self.assertEqual(outbox()[-1]["type"], "ephemeral")


class GatewayC(unittest.TestCase):
    def test_words(self):
        self.assertEqual(gw.interpret("snooze", None), ("inbox", "snooze", "1h"))
        self.assertEqual(gw.interpret("snooze 3h", None), ("inbox", "snooze", "3h"))
        self.assertEqual(gw.interpret("snooze tomorrow", None), ("inbox", "snooze", "morning"))
        self.assertEqual(gw.interpret("snooze forever", None)[0], "reply")
        self.assertEqual(gw.interpret("unsnooze", None), ("inbox", "unsnooze", ""))
        self.assertEqual(gw.interpret("snooze the alerts for a bit please", None)[1], "message")  # free text goes to Marvin

    def test_buttons_and_ephemeral(self):
        for p in (cr.SPOOL / "inbox").iterdir():
            p.unlink()
        g = gw.Gateway.__new__(gw.Gateway)
        g.owner_user, g.channel, g.allowed_host, g.lock, g.msg_map = "U0OWNER01", "D0BOTDM01", None, threading.Lock(), {}
        for action_id, value in (("snooze_morning", "morning"), ("snooze", "99h"), ("feedback_up", "up:beef"), ("feedback_down", "evil"), ("unsnooze", None)):
            g.on_block_actions({"user": {"id": "U0OWNER01"}, "container": {}, "actions": [{"action_id": action_id, **({"value": value} if value else {})}]})
        got = [(r["cmd"], r["arg"]) for r in (json.loads(p.read_text()) for p in sorted((cr.SPOOL / "inbox").iterdir()))]
        self.assertEqual(got, [("snooze", "morning"), ("snooze", "1h"), ("feedback", "up:beef"), ("unsnooze", "")])
        calls = []
        g.slack = type("S", (), {"call": lambda self, m, **p: calls.append((m, p)) or {}})()
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()
        cr.queue_message("Thanks! Noted", item_type="ephemeral")
        g.flush_outbox()
        self.assertEqual((calls[0][0], calls[0][1]["user"]), ("chat.postEphemeral", "U0OWNER01"))


class CardsC(unittest.TestCase):
    def test_action_ids_unique_in_every_card_and_view(self):
        """Slack rejects a block (and a Home view) with duplicate action_ids: that broke the Home tab once."""
        built = [cards.report_card("RESOLVED", "x", "ok", "none", "a7f3", "alert", running=True)[1],
                 cards.report_card("UNRESOLVED", "x", "bad", "do y", "a7f3", "alert", steps=[{"label": "s", "state": "ok"}])[1],
                 cards.reply_blocks("hi", "a7f3", [{"label": "s", "state": "ok"}])[1],
                 cards.root_request_card("id", "why", "https://h/a", time.time(), "a7f3")[1],
                 cards.exec_card("id")[1], cards.weekly_card("w", "a7f3")[1],
                 cards.digest_card("g", ["a"], ["b"], ["c"], "id")[1],
                 cards.home_view(["s"], {"command": "id", "url": "https://h/a"}, [], [], False, "awake", False)["blocks"],
                 cards.home_view(["s"], None, [], [], True, "snoozed", True)["blocks"]]
        for blocks in built:
            ids = [e["action_id"] for b in blocks if b.get("type") == "actions" for e in b["elements"]]
            self.assertEqual(len(ids), len(set(ids)), ids)
        for blocks in built:  # every action_id a card uses is one the gateway understands (or a link button)
            for b in blocks:
                for e in b.get("elements", []) if b.get("type") == "actions" else []:
                    self.assertTrue(e["action_id"] in gw.ACTIONS or e.get("url"), e["action_id"])

    def test_buttons_present(self):
        _, blocks = cards.report_card("RESOLVED", "x", "ok", "none", "a7f3", "alert")
        flat = json.dumps(blocks, ensure_ascii=False)
        for needle in ('"action_id": "snooze"', '"action_id": "feedback_up"', '"value": "up:a7f3"', '"value": "down:a7f3"'):
            self.assertIn(needle, flat)
        _, reply = cards.reply_blocks("hi", "a7f3")
        self.assertIn('"value": "up:a7f3"', json.dumps(reply))
        home = json.dumps(cards.home_view(["s"], None, [], [], False, "Snoozed until 14:00", True))
        self.assertIn("Unsnooze", home)


def tearDownModule():
    at.STATE.unlink(missing_ok=True)  # never leave a snooze or held items behind for other test modules


if __name__ == "__main__":
    unittest.main()
