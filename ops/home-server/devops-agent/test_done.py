"""Marvin closes the loop: a long or approved job ends with a new (notifying) message, and a run cut off by a reboot
wakes up afterwards to check and report."""
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
from test_events import FakeClaude, reset  # noqa: E402
from test_progress import OPS, tool_result, tool_use  # noqa: E402

SPOOL = cr.SPOOL


def items():
    return [json.loads(p.read_text()) for p in sorted((SPOOL / "outbox").iterdir())]


def working(prompt, session, resume):
    """A run that uses a tool, so the "On it…" card is posted."""
    d.PROGRESS.last = 0
    d.PROGRESS.event(tool_use(1, f"{OPS} status"))
    d.PROGRESS.event(tool_result(1))
    return "All done: Sonarr is back and healthy.", False, 3


class LateResults(unittest.TestCase):
    def setUp(self):
        reset()

    def run_work(self, fake):
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy"):
            d.work()

    def test_quick_answer_turns_the_card_into_the_reply(self):
        ev.enqueue("owner", {"text": "is sonarr up?", "thread": None, "notif": None})
        self.run_work(working)
        reply = [i for i in items() if i.get("notif")][-1]
        self.assertTrue(str(reply["update_key"]).startswith("progress-"))  # same message, edited

    def test_long_job_ends_with_a_new_message(self):
        ev.enqueue("owner", {"text": "upgrade the arr apps", "thread": None, "notif": None})
        with patch.object(d, "LATE_SECONDS", -1):  # any run counts as long
            self.run_work(working)
        out = items()
        reply = [i for i in out if i.get("notif")][-1]
        self.assertIsNone(reply["update_key"])  # a new message: Telegram notifies
        self.assertIn("All done", json.dumps(reply["blocks"]))
        closed = [i for i in out if str(i.get("update_key") or "").startswith("progress-")][-1]
        self.assertIn("done, result below", json.dumps(closed["blocks"]))

    def test_resumed_after_approval_counts_as_late(self):
        self.assertTrue(d.finished_late({"resumed": True, "started": time.time()}))
        self.assertFalse(d.finished_late({"started": time.time()}))


class FreshAfterNewRunbook(unittest.TestCase):
    def setUp(self):
        reset()

    def test_a_changed_runbook_starts_a_fresh_conversation(self):
        now = time.time()
        with patch.object(d, "runbook_version", return_value="v1"):
            d.note_main_session("sess-old", now)
            self.assertEqual(d.main_session(now), "sess-old")
        with patch.object(d, "runbook_version", return_value="v2"):
            self.assertIsNone(d.main_session(now))  # new tools: start over, with a recap

    def test_a_conversation_from_before_the_check_is_refreshed_too(self):
        d.MAIN_SESSION.write_text(json.dumps({"session": "sess-legacy", "started": time.time(), "messages": 3}))  # no runbook key
        with patch.object(d, "runbook_version", return_value="v1"):
            self.assertIsNone(d.main_session(time.time()))

    def test_recap_says_the_runbook_wins(self):
        with patch.object(d, "recap", return_value="[Wed 10:09] you: I still can't send pictures"):
            prompt = d.owner_prompt(["chart please"], resumed=False)
        self.assertIn("beats anything you said you couldn't do", prompt)


class Interrupted(unittest.TestCase):
    def setUp(self):
        reset()

    def test_a_reboot_mid_run_wakes_the_same_conversation_to_report(self):
        ev.enqueue("owner", {"text": "reboot to load the new kernel", "thread": None, "notif": None})
        ev.claim_next()  # the worker had claimed it ...
        ev.set_current_run("sess-reboot", "owner")  # ... and was running Claude when the machine went down
        fake = FakeClaude([("OUTCOME: RESOLVED\nINCIDENT: reboot\nSUMMARY: Back on kernel 7.0.0-48; all containers healthy.", False, 4)])
        with patch.object(d.chat_root, "session_running", return_value=False), patch.object(d, "start_worker") as start, \
                patch.object(d, "probe", return_value=[]):
            d.dispatch(time.time())
            start.assert_called_once()  # the dispatch tick notices the cut-off run
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy"):
            d.work()
        self.assertEqual(len(fake.calls), 1)  # the old event is not replayed; one follow-up runs
        call = fake.calls[0]
        self.assertEqual((call["session"], call["resume"]), ("sess-reboot", True))
        self.assertIn("stopped part-way", call["prompt"])
        with ev.opened() as db:
            self.assertEqual([r["result"] for r in db.execute("SELECT result FROM events WHERE kind='owner'")], ["INTERRUPTED"])
        self.assertFalse(ev.CURRENT_RUN.exists())
        self.assertTrue(any("Back on kernel" in json.dumps(i) for i in items()))

    def test_no_marker_no_follow_up(self):
        self.assertEqual(d.recover_interrupted(), 0)
        self.assertEqual(ev.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
