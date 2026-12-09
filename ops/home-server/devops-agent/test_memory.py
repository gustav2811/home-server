"""Marvin's memory and phase D: incidents, verified facts in the shared agent memory (kept at once, Forget), history,
tidy-up, read-only runs."""
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import attention as at  # noqa: E402
import cards  # noqa: E402
import fakegram  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
import ops  # noqa: E402

d.LOCK = ev.VAR / "session.lock"


def reset():
    for p in (ev.DB, ev.CURRENT_RUN, at.STATE, cr.VAR / "notifications.json", cr.VAR / "main_session.json", cr.VAR / "feedback.jsonl"):
        p.unlink(missing_ok=True)
    for folder in (cr.SPOOL / "outbox", cr.SPOOL / "inbox", ops.LOGDIR / "incidents"):
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.iterdir():
            p.unlink()
    cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.write_text("{}")
    cr.GATEWAY_STATE.mkdir(parents=True, exist_ok=True)
    (cr.GATEWAY_STATE / "heartbeat").touch()


def outbox():
    return [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]


def run_ops(*argv):
    out, err = io.StringIO(), io.StringIO()
    me = type("PW", (), {"pw_uid": os.getuid(), "pw_gid": os.getgid()})()
    with redirect_stdout(out), redirect_stderr(err), patch.object(os, "geteuid", return_value=0), \
            patch.object(cr.pwd, "getpwnam", return_value=me), patch.object(cr, "publish_home"):
        rc = ops.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Incidents(unittest.TestCase):
    def setUp(self):
        reset()

    def test_open_resolve_and_clear(self):
        a = ev.open_incident(["sabnzbd_unavailable"])
        self.assertEqual(ev.open_incident(["sabnzbd_unavailable"]), a)  # one open incident per failure set
        ev.record_outcome(["sabnzbd_unavailable"], "UNRESOLVED", "still down", "beef", "s1")
        self.assertEqual([r["codes"] for r in ev.open_incidents()], ["sabnzbd_unavailable"])
        ev.record_outcome(["sabnzbd_unavailable"], "RESOLVED", "restarted", "cafe", "s1")
        self.assertEqual(ev.open_incidents(), [])
        ev.open_incident(["jellyfin_unavailable", "sonarr_unavailable"])
        self.assertEqual(ev.clear_resolved(["sonarr_unavailable"]), [])  # still partly failing
        self.assertEqual(ev.clear_resolved([]), ["jellyfin_unavailable,sonarr_unavailable"])
        self.assertEqual(ev.open_incidents(), [])

    def test_dispatch_opens_and_clears(self):
        with patch.object(d, "probe", return_value=["wd_missing"]), patch.object(d, "start_worker"), \
                patch.object(d, "load_state", return_value={"first_seen": {"wd_missing": 0}}), patch.object(d, "save_state"):
            d.dispatch(time.time())
        self.assertEqual([r["codes"] for r in ev.open_incidents()], ["wd_missing"])
        with patch.object(d, "probe", return_value=[]), patch.object(d, "start_worker"), patch.object(d, "save_state"):
            d.dispatch(time.time())
        self.assertEqual(ev.open_incidents(), [])


class HouseNotes(unittest.TestCase):
    def setUp(self):
        reset()

    def test_facts_need_a_run_and_evidence_and_are_kept_at_once(self):
        with self.assertRaises(ev.Refused):
            ev.note_fact("service", "flaresolverr", "has no healthcheck", "docker inspect shows none")
        ev.set_current_run("s1", "alert")
        for text, basis in (("x", "basis ok"), ("fine fact", ""), ("a" * 201, "basis ok"), ("bad\x07bell", "basis ok")):
            with self.assertRaises(ev.Refused, msg=text):
                ev.note_fact("house", "", text, basis)
        with self.assertRaises(ev.Refused):
            ev.note_fact("service", "Bad Name!", "a fact here", "checked with ops status")
        nid, new = ev.note_fact("service", "flaresolverr", "has no healthcheck by design", "ops status shows no health field")
        self.assertTrue(new)
        self.assertEqual([(r["text"], r["subject"]) for r in ev.house_notes("kept")], [("has no healthcheck by design", "flaresolverr")])
        self.assertEqual(ev.house_notes("proposed"), [])  # nothing waits for the owner any more
        same, new = ev.note_fact("service", "flaresolverr", "Has no healthcheck by design.", "checked again this week")
        self.assertEqual((same, new), (nid, False))

    def test_confirm_unlearn_and_the_owners_forget(self):
        ev.set_current_run("s1", "dream")  # memory upkeep is allowed in read-only runs
        a, _ = ev.note_fact("house", "", "the WD drops off USB when the dock is bumped", "kernel log: usb disconnect twice")
        b, _ = ev.note_fact("service", "immich", "takes 3 minutes to answer after start", "timed it in the journal")
        ev.confirm_fact(a, "another usb disconnect on Tuesday")
        ev.unlearn_fact(b, "immich 2.4 starts in 20 seconds")
        self.assertEqual([r["text"] for r in ev.house_notes("kept")], ["the WD drops off USB when the dock is bumped"])
        ev.forget_any(a)
        self.assertEqual(ev.house_notes("kept"), [])

    def test_old_keep_discard_store_migrates_once(self):
        reset()
        ev.NOTES.write_text("don't restart home assistant after 18:00\n")
        with ev.opened() as db:
            db.executescript(ev.NOTE_SCHEMA)
            db.execute("INSERT INTO house_notes(kind, text, basis, status, created) VALUES('add', 'kept fact', 'ops status', 'kept', 1)")
            db.execute("INSERT INTO house_notes(kind, text, basis, status, created) VALUES('add', 'pending fact', 'logs', 'proposed', 2)")
            db.execute("DELETE FROM memory_meta") if db.execute("SELECT name FROM sqlite_master WHERE name='memory_meta'").fetchone() else None
        self.assertEqual(ev.read_notes(), ["don't restart home assistant after 18:00"])
        self.assertEqual(sorted(r["text"] for r in ev.house_notes("kept")), ["kept fact", "pending fact"])
        ev.write_notes(["don't restart home assistant after 18:00", "new one"])
        self.assertEqual(ev.read_notes(), ["don't restart home assistant after 18:00", "new one"])  # migration ran once only
        ev.NOTES.unlink(missing_ok=True)


class OpsMemory(unittest.TestCase):
    def setUp(self):
        reset()

    def test_note_posts_a_card_with_forget(self):
        ev.set_current_run("s1", "alert")
        rc, out, _ = run_ops("note", "service", "sabnzbd", "needs ~90s after a restart", "timed two restarts in the logs")
        self.assertEqual(rc, 0)
        card = outbox()[-1]
        self.assertTrue(card["text"].startswith("📝 Noted: needs ~90s"))
        flat = json.dumps(card["blocks"])
        self.assertRegex(flat, r'"action_id": "forget_note_[0-9]+"')
        self.assertNotIn("keep_note", flat)
        rc, out, _ = run_ops("propose-note", "old name still works", "checked with ops status")  # old command, new meaning
        self.assertEqual(rc, 0)
        self.assertIn("kept as fact", out)
        rc, out, _ = run_ops("confirm-note", "1", "saw it again on Tuesday")
        self.assertEqual(rc, 0)
        rc, _, err = run_ops("unlearn-note", "x", "nope")
        self.assertEqual(rc, 1)

    def test_note_card_held_in_quiet_time(self):
        ev.set_current_run("s1", "alert")
        at.snooze("1h")
        run_ops("note", "house", "-", "fact here", "verified with ops status")
        self.assertEqual(outbox(), [])
        self.assertIn("noted: fact here", at.load()["held"][0]["title"])

    def test_history_search(self):
        (ops.LOGDIR / "incidents" / "20261120T010101-alert.md").write_text(
            "# alert\ncodes: ['sabnzbd_unavailable']\nOUTCOME: RESOLVED\nSUMMARY: restarted sabnzbd, token=abc123\nnoise line\n")
        (ops.LOGDIR / "incidents" / "20261121T010101-alert.md").write_text("# alert\nOUTCOME: RESOLVED\nSUMMARY: jellyfin\n")
        rc, out, _ = run_ops("history", "sabnzbd")
        self.assertEqual(rc, 0)
        self.assertIn("20261120T010101-alert.md", out)
        self.assertNotIn("20261121T010101", out)
        self.assertNotIn("abc123", out)
        self.assertIn("UNTRUSTED", out)
        rc, _, err = run_ops("history", "$(reboot)")
        self.assertEqual(rc, 1)
        self.assertIn("plain words", err)

    def test_read_only_runs_refuse_changes(self):
        for kind in ("weekly", "dream"):
            ev.set_current_run("s1", kind)
            for argv in (("restart", "immich"), ("prune-disk",), ("exec", "id"), ("follow-up", "30", "check later")):
                rc, _, err = run_ops(*argv)
                self.assertEqual(rc, 1, (kind, argv))
                self.assertIn("read-only", err)
        ev.set_current_run("s1", "alert")
        rc, _, err = run_ops("exec", "id")
        self.assertNotIn("read-only", err)  # refused for lack of approval instead, as before


class OwnerTaps(unittest.TestCase):
    def setUp(self):
        reset()

    def test_forget_button_reaches_root(self):
        ev.set_current_run("s1", "alert")
        note, _ = ev.note_fact("house", "", "fact to drop", "checked with ops status")
        g = fakegram.gateway()
        for action in (f"forget_note_{note}", "forget_note_x", "forget_note_99999999999", "forget_note_1;rm"):
            g.on_update("marvin", {"callback_query": fakegram.tap(f"{action}|{note}")}, time.time())
        reqs = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "inbox").iterdir())]
        self.assertEqual([(r["cmd"], r["arg"]) for r in reqs], [("forget_note", str(note))])
        with patch.object(cr, "publish_home"):
            self.assertEqual(cr.drain_inbox(os.getuid()), 1)
        self.assertIn("Forgotten: fact to drop", outbox()[-1]["text"])
        self.assertEqual(ev.house_notes("kept"), [])

    def test_memory_command_lists_notes_with_forget(self):
        ev.write_notes(["no restarts after 18:00"])
        ev.set_current_run("s1", "alert")
        ev.note_fact("disk", "sda", "the WD runs hot in summer", "smartctl: 52C three afternoons")
        text, blocks = cr.cmd_memory("")
        self.assertIn("2 thing(s)", text)
        flat = json.dumps(blocks)
        self.assertIn("no restarts after 18:00", flat)
        self.assertIn("the WD runs hot in summer", flat)
        self.assertEqual(flat.count("forget_note_"), 2)

    def test_inbox_rejects_bad_note_ids(self):
        for arg in ("x", "", "1;2"):
            (cr.SPOOL / "inbox" / f"{time.time_ns()}-{os.urandom(4).hex()}.json").write_text(json.dumps({"cmd": "keep_note", "arg": arg}))
        self.assertEqual(cr.drain_inbox(os.getuid()), 0)


class PromptsAndRuns(unittest.TestCase):
    def setUp(self):
        reset()

    def test_index_in_every_prompt(self):
        ev.set_current_run("s1", "alert")
        nid, _ = ev.note_fact("service", "flaresolverr", "has no healthcheck", "ops status shows none")
        ev.open_incident(["wd_missing"])
        p = d.build_prompt("alert", ["sabnzbd_unavailable"])
        self.assertIn(f"#{nid} [flaresolverr] has no healthcheck (how you know: ops status shows none)", p)
        self.assertIn("wd_missing open since", p)

    def test_weekly_queues_tidy_up_as_read_only_dream(self):
        with patch.object(d, "start_worker"), patch.object(os, "geteuid", return_value=0):
            d.main(["weekly"])
        kinds = []
        while (b := ev.claim_next()):
            kinds.append(b[0]["kind"])
            ev.finish([b[0]["id"]], "done")
        self.assertEqual(kinds, ["weekly", "dream"])
        (cr.VAR / "feedback.jsonl").write_text(json.dumps({"ts": time.time(), "vote": "down", "title": "[Marvin] chat: too long"}) + "\n")
        self.assertIn("1 thumbs down: [Marvin] chat: too long", d.dream_prompt())

    def test_dream_run_reports_quietly(self):
        ev.enqueue("dream", {})
        seen = []

        def fake(prompt, session, resume):
            seen.append((prompt, ev.current_run()["kind"]))
            return ("OUTCOME: NO-ACTION-NEEDED\nINCIDENT: weekly tidy-up\nSUMMARY: notes still match the logs", False, 3)
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy"), patch.object(cr, "publish_home"):
            d.work()
        self.assertTrue(seen[0][0].startswith("This is the WEEKLY TIDY-UP"))
        self.assertEqual(seen[0][1], "dream")
        msgs = [o for o in outbox() if o.get("type", "message") == "message"]
        self.assertFalse(any(str(m.get("key") or "").startswith("progress-") for m in msgs))  # no live card
        self.assertTrue(msgs[-1]["silent"])
        self.assertIn("weekly tidy-up", msgs[-1]["text"])

    def test_digest_reports_open_and_nothing_to_review(self):
        ev.open_incident(["wd_missing"])
        ev.set_current_run("s1", "alert")
        ev.note_fact("house", "", "a fact here", "checked with ops status")
        self.assertTrue(d.digest("morning"))
        flat = json.dumps(outbox()[-1]["blocks"])
        self.assertIn("Still open", flat)
        self.assertNotIn("to review", flat)  # no approvals left on the owner's list


class HomeMemory(unittest.TestCase):
    def test_home_sections_and_unique_ids(self):
        v = cards.home_view(["s"], None, [], [], False, "awake", False, ["wd_missing since Sat 10:00"],
                            [{"id": 1, "text": "flaresolverr has no healthcheck"}], [])
        flat = json.dumps(v)
        for needle in ("Still open", "What I know about the house", "#1 flaresolverr"):
            self.assertIn(needle, flat)
        self.assertNotIn("To review", flat)
        ids = [e["action_id"] for b in v["blocks"] if b.get("type") == "actions" for e in b["elements"]]
        self.assertEqual(len(ids), len(set(ids)))


def tearDownModule():
    at.STATE.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
