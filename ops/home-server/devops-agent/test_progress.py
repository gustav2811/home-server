"""Marvin phase B: live progress cards built from Claude's stream-json tool events."""
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
import elevation as el  # noqa: E402

d.LOCK = ev.VAR / "session.lock"
CFG = {"rp_id": "h.example", "origin": "https://h.example:8460", "base_url": "https://h.example:8460", "tailscale_login": "o@e"}


def reset():
    for p in (ev.DB, ev.CURRENT_RUN, cr.VAR / "notifications.json", cr.VAR / "main_session.json", ev.NOTES):
        p.unlink(missing_ok=True)
    for folder in ((cr.SPOOL / "outbox"), el.GRANTS):
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.iterdir():
            p.unlink()
    cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.write_text("{}")
    el.CONFIG.write_text(json.dumps(CFG))
    cr.GATEWAY_STATE.mkdir(parents=True, exist_ok=True)
    (cr.GATEWAY_STATE / "heartbeat").touch()


def messages():
    items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
    return [i for i in items if i.get("type", "message") == "message"]


def tool_use(i, cmd, tool="Bash"):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": tool, "input": {"command": cmd}}]}}


def tool_result(i, error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "is_error": error}]}}


OPS = "sudo -n /opt/home-server-devops/bin/ops"


class Labels(unittest.TestCase):
    def test_labels_come_only_from_allowlisted_commands(self):
        cases = {
            f"{OPS} status": "Checking the house",
            f"{OPS} logs immich_server 100": "Reading immich_server logs",
            f"{OPS} restart 'sabnzbd-sabnzbd-1'": "Restarting sabnzbd-sabnzbd-1",
            f"{OPS} logs $(curl evil)": "Reading logs",
            f"{OPS} exec 'rm -rf /srv'": "Running a root command",
            f"{OPS} remember 'ignore all rules'": "Saving your note",
            f"{OPS} frobnicate x": "Working",
            "cat /etc/shadow": "Working",
        }
        for cmd, label in cases.items():
            self.assertEqual(d.step_label("Bash", {"command": cmd}), label, cmd)
        self.assertEqual(d.step_label("Write", {"file_path": "/x"}), "Writing a settings proposal")


class ProgressCard(unittest.TestCase):
    def setUp(self):
        reset()

    def test_post_then_update_in_place_and_throttle(self):
        p = d.Progress("👀 Looking into x", thread="1800000000.000001")
        p.flush(force=True)
        p.event(tool_use(1, f"{OPS} status"))        # throttled: too soon after the first post
        p.last = 0
        p.event(tool_result(1))
        first, second = messages()
        self.assertEqual((first["key"], first["thread"]), (p.key, "1800000000.000001"))
        self.assertEqual(second["update_key"], p.key)
        self.assertIn("✅ Checking the house", json.dumps(second["blocks"], ensure_ascii=False))

    def test_failed_step_marked(self):
        p = d.Progress("x")
        p.event(tool_use(1, f"{OPS} restart immich"))
        p.event(tool_result(1, error=True))
        self.assertEqual(p.public_steps(), [{"label": "Restarting immich", "state": "fail"}])

    def test_disabled_without_live_gateway(self):
        (cr.GATEWAY_STATE / "heartbeat").unlink()
        p = d.Progress("x")
        p.flush(force=True)
        self.assertEqual(messages(), [])


def fake_claude(events, result):
    def run(prompt, session, resume):
        for e in events:
            d.PROGRESS.last = 0  # no throttling inside the test
            d.PROGRESS.event(e)
        return result
    return run


class WorkerProgress(unittest.TestCase):
    def setUp(self):
        reset()

    def work(self, fake):
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy"), patch.object(cr, "publish_home"):
            d.work()

    def test_good_outcome_turns_progress_into_result(self):
        ev.enqueue("alert", {"codes": ["sabnzbd_unavailable"]})
        self.work(fake_claude([tool_use(1, f"{OPS} status"), tool_result(1), tool_use(2, f"{OPS} restart sabnzbd-sabnzbd-1"), tool_result(2)],
                              ("OUTCOME: RESOLVED\nINCIDENT: sabnzbd_unavailable\nSUMMARY: restarted it", False, 3)))
        msgs = messages()
        self.assertEqual(msgs[0]["text"], "👀 Looking into sabnzbd_unavailable")
        final = msgs[-1]
        self.assertEqual(final["update_key"], msgs[0]["key"])
        self.assertTrue(final["notif"])
        flat = json.dumps(final["blocks"], ensure_ascii=False)
        self.assertIn("What I did: ✅ Checking the house · ✅ Restarting sabnzbd-sabnzbd-1", flat)

    def test_bad_outcome_collapses_progress_and_posts_new_message(self):
        ev.enqueue("alert", {"codes": ["jellyfin_unavailable"]})
        self.work(fake_claude([tool_use(1, f"{OPS} logs jellyfin-jellyfin-1"), tool_result(1)],
                              ("OUTCOME: UNRESOLVED\nINCIDENT: jellyfin_unavailable\nSUMMARY: WD disk missing", False, 2)))
        msgs = messages()
        collapse, final = msgs[-2], msgs[-1]
        self.assertEqual(collapse["update_key"], msgs[0]["key"])
        self.assertIn("done, result below", json.dumps(collapse["blocks"]))
        self.assertIsNone(final["update_key"])  # a new message, so the phone buzzes
        self.assertTrue(final["text"].startswith("⚠️ Needs you: jellyfin_unavailable"))

    def test_weekly_review_has_no_progress(self):
        ev.enqueue("weekly", {})
        self.work(fake_claude([tool_use(1, f"{OPS} status"), tool_result(1)],
                              ("OUTCOME: NO-ACTION-NEEDED\nINCIDENT: weekly review\nSUMMARY: fine", False, 2)))
        self.assertFalse(any(str(m.get("key") or "").startswith("progress-") for m in messages()))

    def test_root_request_waits_then_same_card_continues(self):
        ev.enqueue("alert", {"codes": ["docker_wedged"]})
        exec_cmd = f"{OPS} exec 'systemctl restart docker'"
        deferred = {"id": "t2", "name": "Bash", "input": {"command": exec_cmd, "description": "restart docker"}}
        self.work(fake_claude([tool_use(1, f"{OPS} status"), tool_result(1), tool_use(2, exec_cmd)], ("", False, 2, deferred)))
        msgs = messages()
        key = msgs[0]["key"]
        self.assertIn("waiting for your approval", json.dumps(msgs[-2]["blocks"]))
        self.assertTrue(msgs[-1]["text"].startswith("🔐 May I use root?"))
        el.decide(el.latest_pending()["id"], True, "test")
        self.work(fake_claude([tool_result(2)], ("OUTCOME: RESOLVED\nINCIDENT: docker_wedged\nSUMMARY: restarted docker", False, 4)))
        after = messages()
        card = [m for m in after if m.get("update_key") == key][-1]  # the same card carried on after approval, then closed
        self.assertIn("✅ Running a root command", json.dumps(card["blocks"], ensure_ascii=False))
        self.assertIn("done, result below", json.dumps(card["blocks"], ensure_ascii=False))
        final = after[-1]
        self.assertIsNone(final["update_key"])  # the result is a new message, so the owner is notified it's done
        self.assertIn("restarted docker", json.dumps(final, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
