import http.client
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode, urlsplit

from contract.config import load_config
from contract.record import KEEP, REMOVE, STORY, Store

from . import testset as testset_module
from .mark import Desk, Refused, Server, read_clock
from .replay import import_run, replay
from .standins import WORDS, StandInJudge, decide, save, transcript, version
from .testset import DESIGN, HELD_BACK, TestSet
from .widesearch import search_title

EVIL = '<script>alert(1)</script> "><img src=x onerror=alert(2)> \'banana\' </title>'


class Page(HTMLParser):
    """Collects what a browser would build, so escaping is judged by structure rather than by eye."""

    def __init__(self, text):
        super().__init__()
        self.tags, self.attributes, self.fields, self.text = [], [], {}, ""
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes += [name for name, _ in attrs]
        d = dict(attrs)
        if tag == "input" and d.get("type") == "hidden":
            self.fields[d["name"]] = d["value"]

    def handle_data(self, data):
        self.text += data


class Served(unittest.TestCase):
    """One held-back film with awkward subtitles and one M1 film with cuts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.set = TestSet(self.tmp)
        self.film = transcript('a "quoted" <b>film<i>.mkv', ["quiet start", EVIL, "a turnip there", "bananna one",
                                                              "bananna two", "bananna three"])
        search_title(self.set, self.film, WORDS, HELD_BACK)
        m1 = transcript("m1.mkv", ["what the banana", "we pray to the pumpkin", "a turnip"])
        store = Store(self.tmp)
        save(store, m1)
        self.set.add_title(m1, DESIGN, m1=True)
        run = replay(store, ["m1.mkv"], decide, WORDS, StandInJudge(), load_config(), version("7"), self.tmp / "c", "7")
        import_run(self.set, run)
        self.start()

    def start(self, **kw):
        self.server = Server(self.set, **kw)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.host = urlsplit(self.server.link).netloc
        self.port = self.server.server_address[1]
        self.cookie = ""

    def ask(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        base = {"Host": self.host, "Cookie": self.cookie}
        if method == "POST":
            base.update({"Origin": f"http://{self.host}", "Content-Type": "application/x-www-form-urlencoded"})
        merged = {k: v for k, v in {**base, **headers}.items() if v is not None}
        conn.putrequest(method, path, skip_host=True)
        data = body.encode() if isinstance(body, str) else body
        if data is not None and "Content-Length" not in merged:
            merged["Content-Length"] = str(len(data))
        for k, v in merged.items():
            conn.putheader(k, v)
        conn.endheaders(data)
        answer = conn.getresponse()
        text = answer.read().decode()
        conn.close()
        return answer, text

    def enter(self):
        answer, _ = self.ask("GET", f"/start?token={self.server.token}")
        self.assertEqual((answer.status, answer.headers["Location"]), (303, "/"))
        self.cookie = answer.headers["Set-Cookie"].split(";")[0]

    def post(self, path, **fields):
        answer, text = self.ask("POST", path, urlencode({"csrf": self.server.pages.csrf, **fields}))
        return answer.status, answer.headers.get("Location"), text

    def key(self, title=None):
        return Store.key(title or self.film.title)

    def marks(self, title=None):
        return self.set.load(title or self.film.title).marks


class Security(Served):
    def test_the_link_works_once(self):
        token = self.server.token
        self.assertEqual(self.ask("GET", "/")[0].status, 403)
        self.assertEqual(self.ask("GET", "/start?token=wrong")[0].status, 403)
        self.assertEqual(self.ask("GET", "/start")[0].status, 403)
        self.enter()
        self.assertEqual(self.ask("GET", "/")[0].status, 200)
        for cookie in ("", "marking=x", "marking=\u00e9".encode("utf-8").decode("latin-1")):
            self.assertEqual(self.ask("GET", "/", Cookie=cookie)[0].status, 403)
            self.assertEqual(self.ask("GET", f"/start?token={token}", Cookie=cookie)[0].status, 403)
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_headers(self):
        cookie = self.ask("GET", f"/start?token={self.server.token}")[0].headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.cookie = cookie.split(";")[0]
        for path in ("/", "/page.js", "/nothing"):
            headers = self.ask("GET", path)[0].headers
            self.assertIn("default-src 'none'; script-src 'self'", headers["Content-Security-Policy"])
            self.assertNotIn("unsafe", headers["Content-Security-Policy"])
            self.assertEqual((headers["Cache-Control"], headers["X-Content-Type-Options"]), ("no-store", "nosniff"))

    def test_forged_requests_change_nothing(self):
        self.enter()
        good = {"csrf": self.server.pages.csrf, "t": self.key(), "m": self.marks()[0].id, "answer": REMOVE}
        tries = {
            "another site": (good, dict(Origin="http://evil.example")),
            "no origin": (good, dict(Origin=None)),
            "null origin": (good, dict(Origin="null")),
            "another port": (good, dict(Origin="http://127.0.0.1:1")),
            "rebound host": (good, dict(Host="evil.example")),
            "no session": (good, dict(Cookie="")),
            "no csrf": ({**good, "csrf": ""}, {}),
            "wrong csrf": ({**good, "csrf": "é"}, {}),
            "too long": (good, {"Content-Length": "99999999"}),
            "no length": (good, {"Content-Length": "x"}),
        }
        for name, (fields, headers) in tries.items():
            with self.subTest(name):
                self.assertIn(self.ask("POST", "/word", urlencode(fields), **headers)[0].status, (403, 413, 421))
        self.assertEqual(self.ask("GET", "/", Host="evil.example")[0].status, 421)
        self.assertEqual(self.ask("GET", "/word?" + urlencode(good))[0].status, 200)  # reading never answers
        self.assertEqual([m.verdict for m in self.marks()], [None] * len(self.marks()))
        self.assertEqual(self.post("/word", **{k: v for k, v in good.items() if k != "csrf"})[0], 303)
        self.assertEqual(self.marks()[0].verdict, REMOVE)

    def test_nonsense_is_refused(self):
        self.enter()
        mark, turnip = self.marks()[0].id, next(m.id for m in self.marks() if m.text == "turnip")
        for path, fields in (("/word", dict(t=self.key(), m=mark, answer="maybe")), ("/word", dict(t=self.key(), m="m99", answer=KEEP)),
                             ("/word", dict(t="../../etc", m=mark, answer=KEEP)), ("/word", {}), ("/other", {}),
                             ("/count-done", dict(t=self.key(), done="1")),
                             ("/listen", dict(t=self.key(), e="e0", score="9")),
                             ("/add", dict(t=self.key(), when="1:2:3:4", text="x", category="strong")),
                             ("/add", dict(t=self.key(), when="1:00", text="banana", category="mild")),
                             ("/add", dict(t=self.key(), when="99:00:00", text="banana", category="strong"))):
            with self.subTest(path=path, fields=fields):
                status, _, text = self.post(path, **fields)
                self.assertIn(status, (400, 404, 409))
        self.assertEqual(self.ask("POST", "/word", b"\xff\xfe=1")[0].status, 400)
        for method in ("GET", "POST"):
            self.assertEqual(self.ask(method, "http://[", f"csrf={self.server.pages.csrf}")[0].status, 400)
        self.assertEqual(self.server.desk.past, [])
        self.assertTrue(turnip)

    def test_subtitles_cant_break_out(self):
        self.enter()
        pages = ["/", f"/title?t={self.key()}"] + [f"/word?t={self.key()}&m={m.id}" for m in self.marks()]
        seen = ""
        for path in pages:
            answer, text = self.ask("GET", path)
            page = Page(text)
            self.assertEqual(answer.status, 200)
            self.assertEqual(page.tags.count("script"), 1)  # our own
            self.assertFalse({"img", "b", "i"} & set(page.tags))
            self.assertFalse([a for a in page.attributes if a.startswith("on")])
            seen += page.text
        self.assertIn("<script>alert(1)</script>", seen)  # shown as text
        self.assertIn("<b>film<i>", seen)

    def test_through_a_tunnel(self):
        self.start(public_origin="https://box.example:8443")
        self.assertTrue(self.server.url.startswith("https://box.example:8443/start?token="))
        answer, _ = self.ask("GET", f"/start?token={self.server.token}")
        self.assertIn("; Secure", answer.headers["Set-Cookie"])
        for bad in ("box.example/path", "http://["):
            with self.assertRaises(ValueError):
                Server(self.set, public_origin=bad)


class Marking(Served):
    def test_marking_saves_at_once_moves_on_and_resumes(self):
        self.enter()
        first, second = self.marks()[:2]
        status, where, _ = self.post("/word", t=self.key(), m=first.id, answer=REMOVE)
        self.assertEqual((status, where), (303, f"/word?t={self.key()}&m={second.id}"))
        saved = self.marks()[0]
        self.assertEqual((saved.verdict, saved.judged_by, saved.ambiguous), (REMOVE, "owner", False))
        self.server.shutdown()
        self.start()  # a new process would find the same
        self.enter()
        self.assertIn(f"/word?t={self.key()}&amp;m={second.id}", self.ask("GET", f"/title?t={self.key()}")[1])

    def test_story_close_call_and_keep(self):
        self.enter()
        turnip = next(m for m in self.marks() if m.text == "turnip")
        self.post("/word", t=self.key(), m=turnip.id, answer=STORY, ambiguous="1")
        saved = self.set.load(self.film.title).mark(turnip.id)
        self.assertEqual((saved.verdict, saved.keep_kind, saved.ambiguous), (KEEP, STORY, True))
        self.post("/word", t=self.key(), m=turnip.id, answer=KEEP)
        self.assertEqual(self.set.load(self.film.title).mark(turnip.id).keep_kind, "innocent")
        pumpkin = next(m for m in self.marks("m1.mkv") if m.text == "pumpkin")
        self.assertNotIn("the scene is about", self.ask("GET", f"/word?t={self.key('m1.mkv')}&m={pumpkin.id}")[1])
        self.assertEqual(self.post("/word", t=self.key("m1.mkv"), m=pumpkin.id, answer=STORY)[0], 400)

    def test_undo_step_by_step(self):
        self.enter()
        a, b = self.marks()[:2]
        self.post("/word", t=self.key(), m=a.id, answer=REMOVE)
        self.post("/word", t=self.key(), m=b.id, answer=KEEP)
        self.assertEqual(self.post("/undo")[1], f"/word?t={self.key()}&m={b.id}")
        self.assertEqual([m.verdict for m in self.marks()[:2]], [REMOVE, None])
        self.post("/undo")
        self.assertEqual(self.marks()[0].verdict, None)
        self.assertEqual(self.post("/undo")[1], "/")

    def test_same_answer_for_the_same_spelling(self):
        self.enter()
        near = [m for m in self.marks() if m.text == "bananna"]
        self.assertIn("other 2 spelled like this", self.ask("GET", f"/word?t={self.key()}&m={near[0].id}")[1])
        self.post("/word", t=self.key(), m=near[0].id, answer=KEEP, same="1")
        self.assertEqual([m.verdict for m in self.marks() if m.text == "bananna"], [KEEP] * 3)
        self.post("/undo")
        self.assertEqual([m.verdict for m in self.marks() if m.text == "bananna"], [None] * 3)
        listed = next(m for m in self.marks("m1.mkv"))
        self.assertNotIn("spelled like this", self.ask("GET", f"/word?t={self.key('m1.mkv')}&m={listed.id}")[1])

    def test_the_systems_decision_stays_hidden(self):
        """The page for a word the system keeps and one it removes differ in nothing but the words themselves."""
        self.enter()
        pages = {}
        for m in self.marks("m1.mkv"):
            text = self.ask("GET", f"/word?t={self.key('m1.mkv')}&m={m.id}")[1]
            pages[m.text] = Page(text)
            for hint in ("chosen", "system", "wide-search", "sincere", "aria-pressed"):
                self.assertNotIn(hint, text)
        self.assertEqual(pages["banana"].tags.count("button"), pages["turnip"].tags.count("button"))
        overview = self.ask("GET", f"/title?t={self.key('m1.mkv')}")[1]
        self.assertIn("open once every word is marked", overview)
        self.post("/count-done", t=self.key("m1.mkv"), done="1")  # not enough while words are unmarked
        self.assertEqual(self.ask("GET", f"/sentence?t={self.key('m1.mkv')}&e=e0")[0].status, 409)
        self.assertEqual(self.post("/listen", t=self.key("m1.mkv"), e="e0", score="5")[0], 409)

    def test_sentences_and_listening(self):
        self.enter()
        key = self.key("m1.mkv")
        for m in self.marks("m1.mkv"):
            self.post("/word", t=key, m=m.id, answer=REMOVE)
        for path in ("sentence", "listen"):  # they would show what the system found before the count is done
            self.assertEqual(self.ask("GET", f"/{path}?t={key}&e=e0")[0].status, 409)
        self.assertEqual(self.post("/sentence", t=key, e="e0", ok="1")[0], 409)
        self.assertIn("the hand count is finished", self.ask("GET", f"/title?t={key}")[1])
        self.post("/count-done", t=key, done="1")
        self.assertIn("what the", self.ask("GET", f"/sentence?t={key}&e=e0")[1])
        self.assertEqual(self.post("/sentence", t=key, e="e0", ok="1")[1], f"/sentence?t={key}&e=e1")
        self.assertEqual(self.post("/sentence", t=key, e="e1", ok="")[1], f"/title?t={key}")
        self.post("/listen", t=key, e="e0", score="4")
        edits = self.set.load("m1.mkv").edits
        self.assertEqual([(e.sense, e.sense_by, e.ratings) for e in edits],
                         [(True, "owner", {"owner": 4}), (False, "owner", {})])
        self.post("/undo")
        self.assertEqual(self.set.load("m1.mkv").edits[0].ratings, {})

    def test_counting_by_hand(self):
        self.enter()
        key = self.key("m1.mkv")
        self.assertEqual(self.post("/add", t=key, when="0:03", text=" banana ", category="strong")[0], 303)
        self.post("/count-done", t=key, done="1")
        t = self.set.load("m1.mkv")
        added = next(m for m in t.marks if m.origin == "hand-count")
        self.assertEqual((added.start, added.verdict, added.slack, t.count_done), (3.0, REMOVE, 3.0, True))
        self.assertEqual([read_clock(x) for x in ("75", "1:15", "1:02:03")], [75, 75, 3723])
        for bad in ("", "a", "-1", "1:2:3:4", "٣"):
            with self.assertRaises(Refused):
                read_clock(bad)

    def test_a_failed_save_is_shown_and_not_undoable(self):
        self.enter()
        with mock.patch.object(testset_module, "write_json", side_effect=OSError("disk full")):
            status, _, text = self.post("/word", t=self.key(), m=self.marks()[0].id, answer=REMOVE)
        self.assertEqual(status, 500)
        self.assertIn("Nothing was saved", text)
        self.assertEqual((self.marks()[0].verdict, self.server.desk.past), (None, []))


class Together(Served):
    """More than one hand at work on the same file."""

    def race(self, *work):
        """Runs these at once, with reading slowed down so that an unguarded save would overwrite another."""
        real, errors = TestSet._read, []

        def slow(self, path):
            found = real(self, path)
            time.sleep(0.03)
            return found

        def safely(f):
            try:
                f()
            except Exception as exc:
                errors.append(exc)
        with mock.patch.object(TestSet, "_read", slow):
            threads = [threading.Thread(target=safely, args=(f,)) for f in work]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])

    def test_answers_at_the_same_moment(self):
        desk, ids = Desk(self.set), [m.id for m in self.marks()]
        self.race(*(lambda i=i: desk.answer(self.key(), i, REMOVE, False) for i in ids))
        self.assertEqual([m.verdict for m in self.marks()], [REMOVE] * len(ids))
        self.assertEqual(len(desk.past), len(ids))

    def test_two_servers_and_a_search(self):
        ids = [m.id for m in self.marks()]
        one, two, command = Desk(TestSet(self.tmp)), Desk(TestSet(self.tmp), "person"), TestSet(self.tmp)
        extra = [dict(start=9, end=9.4, text="mate", category="strong")]
        self.race(lambda: one.answer(self.key(), ids[0], REMOVE, False),
                  lambda: two.answer(self.key(), ids[1], KEEP, False),
                  lambda: command.add_unmarked(self.film.title, extra, "system"),
                  lambda: search_title(command, self.film, WORDS, HELD_BACK))
        by_id = {m.id: m for m in self.marks()}
        self.assertEqual((by_id[ids[0]].verdict, by_id[ids[1]].verdict), (REMOVE, KEEP))
        self.assertIn("mate", [m.text for m in self.marks()])

    def test_the_lock_holds_between_processes(self):
        code = "import sys; from eval.testset import TestSet\n" \
               "with TestSet(sys.argv[1]).locked(): print('in', flush=True); sys.stdin.read()"
        other = subprocess.Popen([sys.executable, "-c", code, str(self.tmp)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 cwd=Path(__file__).parent.parent)
        self.assertEqual(other.stdout.readline(), b"in\n")
        done = threading.Event()
        thread = threading.Thread(target=lambda: (Desk(self.set).answer(self.key(), self.marks()[0].id, REMOVE, False),
                                                  done.set()))
        thread.start()
        self.assertFalse(done.wait(0.3))
        other.communicate()
        self.assertTrue(done.wait(5))
        thread.join()

    def test_undo_touches_only_its_own_answer(self):
        ids = [m.id for m in self.marks()]
        one, two = Desk(self.set), Desk(self.set, "person")
        one.answer(self.key(), ids[0], REMOVE, False)
        two.answer(self.key(), ids[1], KEEP, False)
        self.set.add_unmarked(self.film.title, [dict(start=9, end=9.4, text="mate", category="strong")], "system")
        one.undo()
        by_id = {m.id: m for m in self.marks()}
        self.assertEqual((by_id[ids[0]].verdict, by_id[ids[1]].verdict), (None, KEEP))
        self.assertIn("mate", [m.text for m in self.marks()])
        two.answer(self.key(), ids[2], KEEP, False)
        one.answer(self.key(), ids[2], REMOVE, False)  # the owner overrules
        with self.assertRaisesRegex(Refused, "changed this since"):
            two.undo()
        self.assertEqual(self.set.load(self.film.title).mark(ids[2]).judged_by, "owner")

    def test_undo_takes_back_an_added_word_and_a_finished_count(self):
        desk, key = Desk(self.set), self.key("m1.mkv")
        desk.add(key, "0:03", "banana", "strong")
        desk.count_done(key, True)
        desk.undo()
        self.assertFalse(self.set.load("m1.mkv").count_done)
        desk.undo()
        self.assertNotIn("hand-count", [m.origin for m in self.marks("m1.mkv")])

    def test_a_second_person_cant_overrule_the_owner(self):
        key, first = self.key("m1.mkv"), self.marks("m1.mkv")[0].id
        owner = Desk(self.set)
        for m in self.marks("m1.mkv"):
            owner.answer(key, m.id, REMOVE, False)
        owner.count_done(key, True)
        owner.sense(key, "e0", True)
        self.start(who="person")
        self.enter()
        self.assertEqual(self.post("/word", t=key, m=first, answer=KEEP)[0], 409)
        self.assertEqual(self.post("/sentence", t=key, e="e0", ok="")[0], 409)
        self.assertEqual(self.post("/listen", t=key, e="e0", score="2")[0], 303)  # ratings are per listener
        saved = self.set.load("m1.mkv")
        self.assertEqual((saved.marks[0].verdict, saved.marks[0].judged_by, saved.edits[0].sense), (REMOVE, "owner", True))
        text = self.ask("GET", f"/word?t={key}&m={first}")[1]
        self.assertIn("owner has already answered", text)
        self.assertNotIn("name=answer", text)


def has_playwright():
    node = shutil.which("node")
    return bool(node) and subprocess.run([node, "-e", "require('playwright')"], capture_output=True).returncode == 0


@unittest.skipUnless(has_playwright(), "needs node with Playwright")
class Browser(Served):
    def test_in_a_real_browser(self):
        shots = self.tmp / "shots"
        shots.mkdir()
        script = Path(__file__).parent / "browser_check.js"
        done = subprocess.run(["node", str(script), self.server.url, str(shots)], capture_output=True, text=True, timeout=80)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        first, second = self.marks()[:2]
        self.assertEqual((first.verdict, second.verdict, second.ambiguous), (REMOVE, None, False))
        self.assertEqual(len(re.findall("ok ", done.stdout)), 7, done.stdout)


if __name__ == "__main__":
    unittest.main()
