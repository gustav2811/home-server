"""Marvin phase D: incidents, house notes (proposed by Marvin, kept by the owner), history, tidy-up, read-only runs."""
import io
import json
import os
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import attention as at  # noqa: E402
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
import ops  # noqa: E402

d.LOCK = ev.VAR / "session.lock"


def reset():
    for p in (ev.DB, ev.CURRENT_RUN, at.STATE, cr.VAR / "notifications.json", cr.VAR / "feedback.jsonl"):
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

    def test_proposals_need_a_run_and_basis(self):
        with self.assertRaises(ev.Refused):
            ev.propose_note("flaresolverr has no healthcheck", "docker inspect shows none")
        ev.set_current_run("s1", "alert")
        for text, basis in (("x", "basis ok"), ("fine fact", ""), ("a" * 201, "basis ok"), ("bad\x07bell", "basis ok")):
            with self.assertRaises(ev.Refused, msg=text):
                ev.propose_note(text, basis)
        for i in range(ev.HOUSE_MAX_PENDING):
            ev.propose_note(f"fact {i}", "checked with ops status")
        with self.assertRaises(ev.Refused):
            ev.propose_note("one too many", "checked")

    def test_keep_discard_retire(self):
        ev.set_current_run("s1", "dream")  # proposals are allowed in read-only runs: they change nothing until kept
        a = ev.propose_note("flaresolverr has no healthcheck by design", "ops status shows no health field")
        b = ev.propose_note("guess about immich", "a hunch")
        ev.decide_note(a, True)
        ev.decide_note(b, False)
        self.assertEqual([r["text"] for r in ev.house_notes("kept")], ["flaresolverr has no healthcheck by design"])
        with self.assertRaises(ev.Refused):
            ev.decide_note(a, True)  # already decided
        with self.assertRaises(ev.Refused):
            ev.propose_note("Retire", "reason", kind="retire", target=b)  # only kept notes can be retired
        r = ev.propose_note("Retire house note", "flaresolverr gained a healthcheck in v4", kind="retire", target=a)
        ev.decide_note(r, True)
        self.assertEqual(ev.house_notes("kept"), [])


class OpsMemory(unittest.TestCase):
    def setUp(self):
        reset()

    def test_propose_note_posts_card_with_unique_buttons(self):
        ev.set_current_run("s1", "alert")
        rc, out, _ = run_ops("propose-note", "sabnzbd needs ~90s after restart", "timed two restarts in the logs")
        self.assertEqual(rc, 0)
        card = outbox()[-1]
        self.assertTrue(card["text"].startswith("📝 May I remember this?"))
        flat = json.dumps(card["blocks"])
        self.assertIn('"action_id": "keep_note_1"', flat)
        self.assertIn('"action_id": "discard_note_1"', flat)

    def test_proposal_held_in_quiet_time(self):
        ev.set_current_run("s1", "alert")
        at.snooze("1h")
        run_ops("propose-note", "fact here", "verified")
        self.assertEqual(outbox(), [])
        self.assertIn("house note to review", at.load()["held"][0]["title"])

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

    def test_buttons_reach_root_and_decide(self):
        ev.set_current_run("s1", "alert")
        note = ev.propose_note("fact to keep", "checked")
        g = gw.Gateway.__new__(gw.Gateway)
        g.owner_user, g.lock, g.msg_map = "U0OWNER01", threading.Lock(), {}
        for action in (f"keep_note_{note}", "keep_note_x", "discard_note_99999999999", "keep_note_1;rm"):
            g.on_block_actions({"user": {"id": "U0OWNER01"}, "container": {}, "actions": [{"action_id": action, "value": str(note)}]})
        reqs = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "inbox").iterdir())]
        self.assertEqual([(r["cmd"], r["arg"]) for r in reqs], [("keep_note", str(note))])
        with patch.object(cr, "publish_home"):
            self.assertEqual(cr.drain_inbox(os.getuid()), 1)
        self.assertIn("Kept. I'll remember: fact to keep", outbox()[-1]["text"])
        self.assertEqual([r["text"] for r in ev.house_notes("kept")], ["fact to keep"])

    def test_inbox_rejects_bad_note_ids(self):
        for arg in ("x", "", "1;2"):
            (cr.SPOOL / "inbox" / f"{time.time_ns()}-{os.urandom(4).hex()}.json").write_text(json.dumps({"cmd": "keep_note", "arg": arg}))
        self.assertEqual(cr.drain_inbox(os.getuid()), 0)


class PromptsAndRuns(unittest.TestCase):
    def setUp(self):
        reset()

    def test_index_in_every_prompt(self):
        ev.set_current_run("s1", "alert")
        ev.decide_note(ev.propose_note("flaresolverr has no healthcheck", "ops status"), True)
        ev.open_incident(["wd_missing"])
        p = d.build_prompt("alert", ["sabnzbd_unavailable"])
        self.assertIn("#1 flaresolverr has no healthcheck (basis: ops status)", p)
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

    def test_digest_reports_open_and_reviews(self):
        ev.open_incident(["wd_missing"])
        ev.set_current_run("s1", "alert")
        ev.propose_note("a fact", "checked")
        self.assertTrue(d.digest("morning"))
        flat = json.dumps(outbox()[-1]["blocks"])
        self.assertIn("Still open", flat)
        self.assertIn("1 house note(s) to review", flat)


class HomeMemory(unittest.TestCase):
    def test_home_sections_and_unique_ids(self):
        props = [{"id": 3, "kind": "add", "text": "f3", "basis": "b"}, {"id": 4, "kind": "retire", "target": 1, "text": "t", "basis": "stale"}]
        v = cards.home_view(["s"], None, [], [], False, "awake", False, ["wd_missing since Sat 10:00"],
                            [{"id": 1, "text": "flaresolverr has no healthcheck"}], props)
        flat = json.dumps(v)
        for needle in ("Still open", "What I know about the house", "#1 flaresolverr", "To review", "keep_note_3", "discard_note_4"):
            self.assertIn(needle, flat)
        ids = [e["action_id"] for b in v["blocks"] if b.get("type") == "actions" for e in b["elements"]]
        self.assertEqual(len(ids), len(set(ids)))


def tearDownModule():
    at.STATE.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
