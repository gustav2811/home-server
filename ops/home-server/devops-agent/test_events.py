"""Event inbox, worker, follow-ups and owner notes (phase 2). Claude itself is mocked."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
sys.path.insert(0, os.path.dirname(__file__))
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402

SPOOL = cr.SPOOL
for sub in ("inbox", "outbox", "tmp"):
    (SPOOL / sub).mkdir(parents=True, exist_ok=True)
ev.VAR.mkdir(parents=True, exist_ok=True)
d.INCIDENTS.mkdir(parents=True, exist_ok=True)
d.LOCK = ev.VAR / "session.lock"


def reset():
    for path in (ev.DB, ev.CURRENT_RUN, ev.NOTES, cr.VAR / "notifications.json", cr.VAR / "main_session.json", Path(str(ev.DB) + "-wal"), Path(str(ev.DB) + "-shm")):
        path.unlink(missing_ok=True)
    for p in (SPOOL / "outbox").iterdir():
        p.unlink()
    cr.GATEWAY_STATE.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.write_text("{}")
    (cr.GATEWAY_STATE / "heartbeat").touch()


def outbox(include_progress: bool = False):
    """Result messages (the worker also publishes the Home tab and live progress cards)."""
    items = [json.loads(p.read_text()) for p in sorted((SPOOL / "outbox").iterdir())]
    return [i for i in items if i.get("type", "message") == "message" and (include_progress or not is_progress(i))]

def is_progress(item: dict) -> bool:
    """A live progress card (first post or an interim update), not a result."""
    return str(item.get("key") or "").startswith("progress-") or (
        str(item.get("update_key") or "").startswith("progress-") and not item.get("notif"))



class FakeClaude:
    """Stands in for run_claude: records prompts, can write notes like the agent would via ops."""

    def __init__(self, replies=None, on_run=None):
        self.calls, self.replies, self.on_run = [], list(replies or []), on_run

    def __call__(self, prompt, session, resume):
        self.calls.append({"prompt": prompt, "session": session, "resume": resume, "run": ev.current_run()})
        if self.on_run:
            self.on_run(len(self.calls))
        r = self.replies.pop(0) if self.replies else ("OUTCOME: RESOLVED\nINCIDENT: x\nSUMMARY: fixed", False, 3)
        return r


class Inbox(unittest.TestCase):
    def setUp(self):
        reset()

    def test_dedup_only_while_open(self):
        self.assertIsNotNone(ev.enqueue("alert", {"codes": ["a"]}, dedup="alert-k"))
        self.assertIsNone(ev.enqueue("alert", {"codes": ["a"]}, dedup="alert-k"))
        batch = ev.claim_next()
        ev.finish([batch[0]["id"]], "done")
        self.assertIsNotNone(ev.enqueue("alert", {"codes": ["a"]}, dedup="alert-k"))

    def test_owner_messages_batched_per_conversation(self):
        ev.enqueue("owner", {"text": "one", "notif": "beef"})
        ev.enqueue("owner", {"text": "other thread", "notif": "cafe"})
        ev.enqueue("owner", {"text": "two", "notif": "beef"})
        ev.enqueue("alert", {"codes": ["a"]})
        texts = [json.loads(r["payload"])["text"] for r in ev.claim_next()]
        self.assertEqual(texts, ["one", "two"])
        self.assertEqual(json.loads(ev.claim_next()[0]["payload"])["text"], "other thread")
        self.assertEqual(ev.claim_next()[0]["kind"], "alert")
        self.assertEqual(ev.claim_next(), [])

    def test_crashed_event_retried_once_then_failed(self):
        ev.enqueue("alert", {"codes": ["a"]})
        ev.claim_next()  # worker "crashes" with the event running
        self.assertEqual(ev.recover_stale(), [])
        self.assertEqual(ev.pending_count(), 1)
        ev.claim_next()
        failed = ev.recover_stale()
        self.assertEqual(len(failed), 1)
        self.assertEqual(ev.pending_count(), 0)

    def test_cancel_pending(self):
        ev.enqueue("alert", {"codes": ["a"]})
        ev.enqueue("owner", {"text": "x"})
        self.assertEqual(ev.cancel_pending("paused"), 2)
        self.assertEqual(ev.claim_next(), [])


class FollowUps(unittest.TestCase):
    def setUp(self):
        reset()

    def test_needs_a_run_and_valid_input(self):
        with self.assertRaises(ev.Refused):
            ev.add_followup("30", "check sabnzbd")
        ev.set_current_run("sess-1", "alert")
        for minutes, reason in (("5", "too soon"), ("241", "too late"), ("x", "nan"), ("30", "no"), ("30", "bad\nnewline"),
                                ("30", "$(reboot)")):
            with self.assertRaises(ev.Refused, msg=(minutes, reason)):
                ev.add_followup(minutes, reason)
        for i in range(ev.FOLLOWUP_PENDING_MAX):
            ev.add_followup("30", f"check {i}")
        with self.assertRaises(ev.Refused):
            ev.add_followup("30", "one too many")

    def test_stale_current_run_is_ignored(self):
        ev.set_current_run("sess-1", "owner")
        self.assertIsNone(ev.current_run(now=time.time() + ev.CURRENT_RUN_MAX_AGE + 1))

    def test_fires_into_followup_event_with_notification(self):
        now = time.time()
        ev.set_current_run("sess-1", "alert")
        ev.add_followup("10", "confirm sabnzbd stayed up", now=now)
        ev.attach_notif("sess-1", "beef")
        self.assertEqual(ev.fire_due_timers(now + 60), 0)
        self.assertEqual(ev.fire_due_timers(now + 601), 1)
        self.assertEqual(ev.fire_due_timers(now + 700), 0)  # fires once
        batch = ev.claim_next()
        self.assertEqual(batch[0]["kind"], "followup")
        self.assertEqual(json.loads(batch[0]["payload"]), {"session": "sess-1", "notif": "beef", "reason": "confirm sabnzbd stayed up"})


class Notes(unittest.TestCase):
    def setUp(self):
        reset()

    def test_only_owner_runs_write_notes(self):
        with self.assertRaises(ev.Refused):
            ev.remember("no run at all")
        ev.set_current_run("s", "alert")
        with self.assertRaises(ev.Refused):
            ev.remember("planted by a hostile log")
        ev.set_current_run("s", "followup")
        with self.assertRaises(ev.Refused):
            ev.remember("planted later")
        ev.set_current_run("s", "owner")
        self.assertEqual(ev.remember("  don't restart  HA after 18:00 "), 1)
        self.assertEqual(ev.read_notes(), ["don't restart HA after 18:00"])

    def test_caps_and_forget(self):
        ev.set_current_run("s", "owner")
        for bad in ("x", "y" * 201, "line\x07bell"):
            with self.assertRaises(ev.Refused):
                ev.remember(bad)
        for i in range(ev.NOTES_MAX_LINES):
            ev.remember(f"note {i}")
        with self.assertRaises(ev.Refused):
            ev.remember("one too many")
        self.assertEqual(ev.forget_note("1"), "note 0")
        with self.assertRaises(ev.Refused):
            ev.forget_note("99")
        ev.set_current_run("s", "alert")
        with self.assertRaises(ev.Refused):
            ev.forget_note("1")


class Worker(unittest.TestCase):
    def setUp(self):
        reset()

    def run_work(self, fake):
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy") as n:
            d.work()
        return n

    def test_alert_runs_in_new_session_and_notifies_with_it(self):
        ev.enqueue("alert", {"codes": ["sabnzbd_unavailable"]})
        fake = FakeClaude()
        self.run_work(fake)
        call = fake.calls[0]
        self.assertFalse(call["resume"])
        self.assertEqual(call["run"]["kind"], "alert")
        self.assertIn("sabnzbd_unavailable", call["prompt"])
        self.assertIsNone(ev.current_run())
        nid, entry = next(iter(cr.load_index().items()))
        self.assertEqual(entry["session"], call["session"])
        card = outbox()[0]
        self.assertTrue(card["text"].startswith("✅ Fixed: x"))
        self.assertEqual(card["notif"], nid)
        self.assertIn({"type": "button", "text": {"type": "plain_text", "text": "Details", "emoji": True}, "action_id": "details", "value": nid},
                      card["blocks"][-1]["elements"])

    def test_owner_reply_in_incident_thread_resumes_that_session(self):
        nid = cr.register_notification("x.md", session="sess-incident", title="[devops] UNRESOLVED: y", kind="report")
        ev.enqueue("owner", {"text": "why?", "thread": "1800000000.000001", "notif": nid})
        fake = FakeClaude([("It kept crashing on start.", False, 2)])
        self.run_work(fake)
        call = fake.calls[0]
        self.assertEqual((call["session"], call["resume"], call["run"]["kind"]), ("sess-incident", True, "owner"))
        self.assertIn("OWNER MESSAGE:\n<<<\nwhy?\n>>>", call["prompt"])
        sent = outbox(include_progress=True)
        self.assertEqual(len(sent), 1)  # a reply that used no tools comes without a "working on it" card first
        self.assertEqual((sent[0]["text"], sent[0]["thread"], sent[0]["update_key"]), ("It kept crashing on start.", "1800000000.000001", None))
        self.assertEqual(sent[0]["blocks"][0], {"type": "markdown", "text": "It kept crashing on start."})

    def test_the_chat_is_one_long_conversation(self):
        ev.enqueue("owner", {"text": "hi", "thread": None, "notif": None})
        fake = FakeClaude([("hello", False, 1), ("still here", False, 1)])
        self.run_work(fake)
        ev.enqueue("owner", {"text": "and now?", "thread": None, "notif": None})
        self.run_work(fake)
        self.assertFalse(fake.calls[0]["resume"])
        self.assertEqual((fake.calls[1]["session"], fake.calls[1]["resume"]), (fake.calls[0]["session"], True))
        m = json.loads(d.MAIN_SESSION.read_text())
        m["last"] -= 3 * 3600  # hours later is still the same conversation (the old rule cut it after 30 minutes)
        d.MAIN_SESSION.write_text(json.dumps(m))
        ev.enqueue("owner", {"text": "back again", "thread": None, "notif": None})
        fake.replies = [("welcome back", False, 1)]
        self.run_work(fake)
        self.assertEqual((fake.calls[2]["session"], fake.calls[2]["resume"]), (fake.calls[0]["session"], True))
        self.assertEqual(json.loads(d.MAIN_SESSION.read_text())["messages"], 3)

    def test_weekly_fresh_start_carries_a_recap(self):
        ev.enqueue("owner", {"text": "is jellyfin ok?", "thread": None, "notif": None})
        fake = FakeClaude([("Jellyfin is fine.", False, 1)])
        self.run_work(fake)
        m = json.loads(d.MAIN_SESSION.read_text())
        m["started"] -= d.MAIN_MAX_AGE + 5
        d.MAIN_SESSION.write_text(json.dumps(m))
        ev.enqueue("owner", {"text": "and immich?", "thread": None, "notif": None})
        fake.replies = [("Immich too.", False, 1)]
        self.run_work(fake)
        self.assertFalse(fake.calls[1]["resume"])
        self.assertNotEqual(fake.calls[1]["session"], fake.calls[0]["session"])
        prompt = fake.calls[1]["prompt"]
        self.assertIn("EARLIER IN THIS CHAT", prompt)
        self.assertIn("owner: is jellyfin ok?", prompt)
        self.assertIn("you: Jellyfin is fine.", prompt)
        self.assertNotIn("EARLIER IN THIS CHAT", fake.calls[0]["prompt"].replace("is jellyfin", ""))  # nothing to recap the first time
        self.assertEqual(json.loads(d.MAIN_SESSION.read_text())["session"], fake.calls[1]["session"])

    def test_reply_to_an_incident_leaves_the_chat_session_alone(self):
        nid = cr.register_notification("x.md", session="incident-1", kind="report")
        ev.enqueue("owner", {"text": "why?", "thread": "12", "notif": nid})
        fake = FakeClaude([("because", False, 1)])
        self.run_work(fake)
        self.assertEqual((fake.calls[0]["session"], fake.calls[0]["resume"]), ("incident-1", True))
        self.assertFalse(d.MAIN_SESSION.exists())

    def test_note_changes_are_shown_to_owner(self):
        ev.enqueue("owner", {"text": "remember: no HA restarts after 18:00", "thread": None, "notif": None})
        fake = FakeClaude([("Will do.", False, 2)], on_run=lambda n: ev.remember("no HA restarts after 18:00"))
        self.run_work(fake)
        self.assertIn("Noted: no HA restarts after 18:00", outbox()[0]["text"])
        ev.enqueue("alert", {"codes": ["a"]})
        fake2 = FakeClaude()
        self.run_work(fake2)
        self.assertIn("1. no HA restarts after 18:00", fake2.calls[0]["prompt"])  # notes reach later runs

    def test_owner_daily_cap(self):
        with patch.object(ev, "count_since", return_value=d.OWNER_DAILY_CAP + 1):
            ev.enqueue("owner", {"text": "hi", "thread": None, "notif": None})
            fake = FakeClaude()
            self.run_work(fake)
        self.assertEqual(fake.calls, [])
        self.assertIn("Daily chat limit", outbox()[0]["text"])

    def test_failed_resume_starts_fresh(self):
        nid = cr.register_notification(None, session="gone-session", kind="owner")
        ev.enqueue("owner", {"text": "hello?", "thread": None, "notif": nid})
        fake = FakeClaude([("No conversation found", True, 0), ("fresh answer", False, 1)])
        self.run_work(fake)
        self.assertEqual([c["resume"] for c in fake.calls], [True, False])
        self.assertNotEqual(fake.calls[1]["session"], "gone-session")
        self.assertEqual(cr.load_index()[nid]["session"], fake.calls[1]["session"])  # thread now points at it
        self.assertEqual(outbox()[0]["text"], "fresh answer")

    def test_weekly_all_clear_is_one_quiet_line(self):
        ev.enqueue("weekly", {})
        self.run_work(FakeClaude([("OUTCOME: NO-ACTION-NEEDED\nINCIDENT: weekly review\nSUMMARY: fine", False, 2)]))
        item = outbox()[0]
        self.assertTrue(item["text"].startswith("🗓️ Weekly check: all quiet"))
        self.assertTrue(item["silent"])

    def test_followup_resumes_and_answers_in_original_thread(self):
        ev.enqueue("followup", {"session": "sess-1", "notif": "beef", "reason": "confirm sabnzbd"})
        fake = FakeClaude()
        self.run_work(fake)
        self.assertEqual((fake.calls[0]["session"], fake.calls[0]["resume"], fake.calls[0]["run"]["kind"]), ("sess-1", True, "followup"))
        self.assertIn("confirm sabnzbd", fake.calls[0]["prompt"])
        first = outbox(include_progress=True)[0]
        self.assertEqual(first["reply_to_notif"], "beef")            # progress card posted in the original thread
        self.assertEqual(outbox()[0]["update_key"], first["key"])    # and the result replaces it there

    def test_handler_error_marks_failed_and_continues(self):
        ev.enqueue("alert", {"codes": ["a"]})
        ev.enqueue("alert", {"codes": ["b"]})

        def boom(prompt, session, resume):
            if "INCIDENT CODES: a" in prompt:
                raise RuntimeError("disk full")
            return ("OUTCOME: RESOLVED\nINCIDENT: b\nSUMMARY: ok", False, 1)
        self.run_work(boom)
        self.assertEqual(ev.pending_count(), 0)
        self.assertIsNone(ev.current_run())
        texts = [o["text"] for o in outbox()]
        self.assertTrue(any(t.startswith("[Marvin] FAILED: alert event") for t in texts))
        self.assertTrue(any(t.startswith("✅ Fixed: b") for t in texts))

    def test_dispatch_queues_alert_and_fires_timers(self):
        with patch.object(d, "probe", return_value=["sabnzbd_unavailable"]), patch.object(d, "start_worker") as sw, \
                patch.object(d, "load_state", return_value={"first_seen": {"sabnzbd_unavailable": 0}}), patch.object(d, "save_state"):
            d.dispatch(time.time())
        sw.assert_called_once()
        batch = ev.claim_next()
        self.assertEqual(json.loads(batch[0]["payload"]), {"codes": ["sabnzbd_unavailable"]})


class Launch(unittest.TestCase):
    def test_claude_command_disables_builtin_memory_and_picks_session_flag(self):
        seen = []

        class FakePopen:
            def __init__(self, cmd, **kw):
                seen.append(cmd)
                self.stdout = iter([json.dumps({"type": "system", "subtype": "init"}) + "\n",
                                    json.dumps({"type": "result", "result": "ok", "num_turns": 1}) + "\n"])

            def wait(self):
                return 0

            def kill(self):
                pass
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with patch.dict(os.environ, clean, clear=True), patch.object(d.subprocess, "Popen", FakePopen), \
                patch.object(d.claude_auth, "credential", return_value=("ANTHROPIC_API_KEY", "sk-ant-api03-test")):
            d.run_claude("p", "sess-9", resume=False)
            d.run_claude("p", "sess-9", resume=True)
        self.assertIn("CLAUDE_CODE_DISABLE_AUTO_MEMORY=1", seen[0])
        self.assertIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS=1", seen[0])
        self.assertEqual(seen[0][seen[0].index("--session-id") + 1], "sess-9")
        self.assertEqual(seen[1][seen[1].index("--resume") + 1], "sess-9")
        self.assertNotIn("--no-session-persistence", seen[0])
        self.assertEqual(seen[0][seen[0].index("--output-format") + 1], "stream-json")
        allowed = seen[0][seen[0].index("--allowedTools") + 1:seen[0].index("--allowedTools") + 7]
        self.assertEqual(allowed, ["Bash", "Read", "Grep", "Glob", d.PROPOSALS_RULE, d.NOTEBOOK_RULE])  # writes: notebook and proposals only
        self.assertEqual(seen[0][seen[0].index("--tools") + 1], "Bash,Read,Grep,Glob,Write,Edit")
        self.assertEqual((seen[0][seen[0].index("--model") + 1], seen[0][seen[0].index("--effort") + 1]), ("claude-opus-5-5", "medium"))

    def test_refuses_when_a_stray_key_is_in_the_environment(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}), self.assertRaises(SystemExit):
            d.run_claude("p", "s", resume=False)


class ClaudeAuth(unittest.TestCase):
    """Exactly one credential reaches the agent: the Console key when present, else the subscription token."""

    def setUp(self):
        self.key, self.oauth = d.claude_auth.API_KEY_FILE, d.claude_auth.OAUTH_FILE
        self.clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_") and k != "CLAUDE_CODE_OAUTH_TOKEN"}

    def tearDown(self):
        self.key.unlink(missing_ok=True)
        self.oauth.unlink(missing_ok=True)

    def test_api_key_preferred_and_everything_else_stripped(self):
        self.oauth.write_text("oat-token\n")
        self.key.write_text(" sk-ant-api03-abc\n")
        with patch.dict(os.environ, {**self.clean, "CLAUDE_CODE_OAUTH_TOKEN": "inherited"}, clear=True):
            env, prefix = d.claude_auth.runuser_prefix("agent")
            self.assertEqual(d.claude_auth.method(), "Console API key")
        self.assertEqual(env["ANTHROPIC_API_KEY"], "sk-ant-api03-abc")
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        self.assertEqual(prefix[:6], ["runuser", "-w", "ANTHROPIC_API_KEY", "-u", "agent", "--"])
        stripped = {prefix[i + 1] for i, a in enumerate(prefix) if a == "-u" and i > 5}
        self.assertEqual(stripped, {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"})
        self.assertNotIn("sk-ant-api03-abc", " ".join(prefix))  # the secret travels in the environment, never argv

    def test_key_prefixes(self):
        with patch.dict(os.environ, self.clean, clear=True):
            for good in ("sk-ant-api03-abc", "sk-ant-usr-abc"):
                self.key.write_text(good)
                self.assertEqual(d.claude_auth.credential(), ("ANTHROPIC_API_KEY", good))
            for bad in ("sk-ant-oat01-abc", "sk-ant-admin01-abc", "hello"):
                self.key.write_text(bad)
                with self.assertRaises(d.claude_auth.Refused):
                    d.claude_auth.credential()

    def test_subscription_token_until_the_key_exists(self):
        self.oauth.write_text("oat-token")
        with patch.dict(os.environ, self.clean, clear=True):
            env, prefix = d.claude_auth.runuser_prefix("agent")
            self.assertEqual(d.claude_auth.method(), "subscription token")
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "oat-token")
        self.assertIn("ANTHROPIC_API_KEY", prefix)  # stripped

    def test_refuses_a_wrong_key_or_none(self):
        with patch.dict(os.environ, self.clean, clear=True):
            with self.assertRaises(d.claude_auth.Refused):
                d.claude_auth.credential()
            self.key.write_text("sk-ant-admin01-nope")
            with self.assertRaises(d.claude_auth.Refused):
                d.claude_auth.credential()


class RootMessages(unittest.TestCase):
    def setUp(self):
        reset()
        for p in (SPOOL / "inbox").iterdir():
            p.unlink()

    def put(self, payload):
        p = SPOOL / "inbox" / f"{int(time.time() * 1000)}-{os.urandom(4).hex()}.json"
        p.write_text(json.dumps(payload))

    def test_message_validated_and_queued(self):
        self.put({"cmd": "message", "arg": "why is jellyfin slow?", "thread": None, "notif": "beef"})
        self.put({"cmd": "message", "arg": "x" * (cr.MAX_MESSAGE + 1)})
        self.put({"cmd": "message", "arg": "   "})
        self.put({"cmd": "message", "arg": "hi", "notif": "../x"})
        with patch.object(cr, "run", return_value=type("R", (), {"returncode": 1, "stdout": ""})()) as run:
            self.assertEqual(cr.drain_inbox(os.getuid()), 1)
        batch = ev.claim_next()
        self.assertEqual(json.loads(batch[0]["payload"]), {"text": "why is jellyfin slow?", "thread": None, "notif": "beef"})
        self.assertIn(("systemctl", "start", "--no-block", cr.WORKER_UNIT), [c.args for c in run.call_args_list])
        self.assertEqual(outbox(), [])  # not busy: the agent's answer is the reply

    def test_pause_cancels_queued_events(self):
        cr.STAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        cr.STAGE_FILE.write_text("2\n")
        ev.enqueue("alert", {"codes": ["a"]})
        with patch.object(cr, "run", return_value=type("R", (), {"returncode": 1, "stdout": ""})()):
            reply = cr.cmd_pause("")
        self.assertIn("1 queued event(s) cancelled", reply)
        self.assertEqual(ev.pending_count(), 0)

    def test_forget_clears_notes(self):
        ev.write_notes(["a", "b"])
        self.assertEqual(cr.cmd_forget(""), "Forgot all 2 owner note(s).")
        self.assertEqual(ev.read_notes(), [])


if __name__ == "__main__":
    unittest.main()
