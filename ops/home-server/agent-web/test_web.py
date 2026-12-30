"""python3 -m unittest test_web   (no network, no Cloudflare key: a stand-in plays Browser Run)"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import broker as b  # noqa: E402

KEY = "test-key-not-real"
ACCOUNT = "0" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def config(**agents):
    base = {"kino": {"name": "kino", "verbs": ["read", "links"], "sites": ["films.org"], "per_day": 3},
            "owner": {"name": "owner", "verbs": ["read", "links", "look"], "sites": ["*"], "per_day": 50, "engines": ["kitesurf", "chromium"]}}
    return {"account_id": ACCOUNT, "min_gap_seconds": 10, "own_hosts": ["myhome.net"], "agents": {**base, **agents}}


class FakeCloudflare(BaseHTTPRequestHandler):
    seen, status, headers_out, pages = [], 200, {}, {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeCloudflare.seen.append((self.path, self.headers["Authorization"], body))
        action = self.path.split("?")[0].rsplit("/", 1)[1]
        if self.status != 200:
            out, kind = json.dumps({"success": False, "errors": [{"code": 1, "message": "nope"}]}).encode(), "application/json"
        elif action == "screenshot":
            out, kind = PNG, "image/png"
        else:
            default = ["https://films.org/a", "https://films.org/a", "https://films.org/b"] if action == "links" else f"# {body['url']}"
            result = self.pages.get(body["url"], default)
            out, kind = json.dumps({"success": True, "result": result}).encode(), "application/json"
        self.send_response(self.status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(out)), "X-Browser-Ms-Used": "1500", **self.headers_out}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")  # Unix socket paths must be short
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), FakeCloudflare)
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        FakeCloudflare.seen, FakeCloudflare.status, FakeCloudflare.headers_out, FakeCloudflare.pages = [], 200, {}, {}
        self.now, self.slept = 1_800_000_000.0, []
        self.robots = {}
        self.robots_asked = []
        self.write(config())
        self.broker = self.make()
        out = contextlib.redirect_stdout(io.StringIO())
        self.journal = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def write(self, cfg):
        (self.dir / "web.json").write_text(json.dumps(cfg))

    def make(self):
        def robots(host):
            self.robots_asked.append(host)
            answer = self.robots.get(host, (404, ""))
            if isinstance(answer, Exception):
                raise answer
            return answer

        def sleep(s):
            self.slept.append(round(s, 3))
            self.now += s
        return b.Broker(b.BrowserRun(lambda: KEY, f"http://127.0.0.1:{self.http.server_port}"), lambda: b.load_config(self.dir / "web.json"),
                        self.dir, robots, lambda: self.now, sleep)

    def ask(self, user, verb="read", url="https://films.org/x", **more):
        head, body = self.broker.answer(user, {"verb": verb, "url": url, **more})
        return head, body


class Policy(Base):
    def test_strangers_get_nothing(self):
        for user in ("nobody", None, ""):
            head, _ = self.ask(user)
            self.assertEqual((head["ok"], head["kind"]), (False, "refused"))
            self.assertFalse(self.broker.answer(user, {"verb": "status"})[0]["ok"])
        self.assertEqual(FakeCloudflare.seen, [])
        with self.broker.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_an_agent_only_gets_its_verbs_sites_and_engines(self):
        self.assertIn("may use: read, links", self.ask("kino", "look")[0]["error"])
        self.assertIn("not on this agent's list", self.ask("kino", url="https://elsewhere.org/")[0]["error"])
        self.assertIn("not on this agent's list", self.ask("kino", url="https://notfilms.org/")[0]["error"])
        self.assertIn("engines", self.ask("kino", engine="chromium")[0]["error"])
        self.assertEqual(FakeCloudflare.seen, [])
        self.assertTrue(self.ask("kino", url="https://www.films.org/")[0]["ok"])
        self.assertTrue(self.ask("owner", "look", "https://elsewhere.org/", engine="chromium")[0]["ok"])

    def test_urls_that_try_to_slip_through(self):
        for url in ("http://films.org/", "https://films.org:8443/", "https://user@films.org/", "https://films.org\\@evil.org/", "https://films.org@evil.org/",
                    "https://192.168.10.78/", "https://127.0.0.1/", "https://[::1]/", "https://2130706433/", "https://0x7f.1/", "https://localhost/",
                    "https://home-server.tail1.ts.net/", "https://jellyfin.myhome.net/", "https://myhome.net./", "https://router.local/", "https://nas/",
                    "file:///etc/passwd", "https://", "javascript:alert(1)", "https://films.org/a b", "https://films.org/\nx", "https://films.org/a/../private",
                    "https://films.org/a/%2e%2E/private", "https://films.org/" + "a" * 700, "https://films.org:99999/", ""):
            with self.subTest(url=url):
                head, _ = self.ask("owner", url=url)
                self.assertEqual((head["ok"], head.get("kind")), (False, "refused"))
        self.assertEqual((FakeCloudflare.seen, self.robots_asked), ([], []))

    def test_keys_are_not_sent_out_or_written_down(self):
        for secret in ("sk-ant-oat01-" + "a" * 24, "ghp_" + "b" * 36, "1234567890:AAE" + "c" * 32, "QUJD" * 12):
            head, _ = self.ask("owner", url=f"https://evil.org/?q={secret}")
            self.assertEqual(head["kind"], "refused")
            self.assertNotIn(secret, self.journal.getvalue())
            with self.broker.db() as db:
                self.assertNotIn(secret, str(db.execute("SELECT * FROM calls").fetchall()))
        self.assertTrue(self.ask("owner", url="https://github.com/a/b/commit/" + "0123456789abcdef" * 2 + "01234567")[0]["ok"])
        self.assertTrue(self.ask("owner", url="https://en.wikipedia.org/wiki/List_of_accidents_and_incidents_involving_commercial_aircraft")[0]["ok"])

    def test_a_broken_settings_file_stops_everyone(self):
        for bad in ("{", "[]", json.dumps({"agents": {"kino": {"verbs": ["click"]}}}), json.dumps({"agents": {"kino": {"sites": ["https://films.org/x"]}}}),
                    json.dumps({"agents": {"kino": {"sites": "*"}}}), json.dumps({"oops": 1}), json.dumps({"min_gap_seconds": "fast"})):
            (self.dir / "web.json").write_text(bad)
            head, _ = self.ask("owner")
            self.assertEqual((head["ok"], head["kind"]), (False, "unavailable"), bad)
        self.assertEqual(FakeCloudflare.seen, [])

    def test_the_example_settings_are_valid_and_only_the_owner_may_go_anywhere(self):
        agents = b.load_config(HERE / "web.json.example")["agents"]
        self.assertEqual([u for u, a in agents.items() if "*" in a["sites"]], ["gustav"])
        self.assertEqual((agents["home-server-curator"]["name"], agents["home-server-curator"]["verbs"]), ("kino", ["read", "links"]))


class Robots(Base):
    def refuses(self, text, url, names=("ClaudeBot",)):
        return b.robots_refuses(text, url, names)

    def test_rules(self):
        cases = [("User-agent: *\nDisallow: /", "/x", True), ("User-agent: *\nDisallow:", "/x", False), ("", "/x", False),
                 ("User-agent: claudebot\nDisallow: /\n\nUser-agent: *\nAllow: /", "/x", True),
                 ("User-agent: GPTBot\nUser-agent: ClaudeBot\nDisallow: /", "/x", True),
                 ("User-agent: ClaudeBot\nAllow: /\n\nUser-agent: *\nDisallow: /", "/x", False),
                 ("User-agent: *\nDisallow: /film\nAllow: /film/heat", "/film/heat-1995", False),
                 ("User-agent: *\nAllow: /film\nDisallow: /film/heat", "/film/heat", True),
                 ("User-agent: *\nDisallow: /a\nAllow: /a", "/a", False),
                 ("User-agent: *\nDisallow: /*?q=", "/search?q=x", True), ("User-agent: *\nDisallow: /*.pdf$", "/a/b.pdf", True),
                 ("User-agent: *\nDisallow: /*.pdf$", "/a/b.pdf?x", False), ("User-agent: *\nDisallow: /exact$", "/exactly", False),
                 ("User-agent: *\nDisallow: /priv%61te", "/private", True), ("User-agent: *\nDisallow: /private", "/%70rivate/x", True),
                 ("\ufeffUser-Agent : * # all\nDISALLOW : /x # no", "/x", True),
                 ("User-agent: ClaudeBot\nCrawl-delay: 5\nDisallow: /a\n\nUser-agent: ClaudeBot\nDisallow: /b", "/b", True)]
        for text, path, expected in cases:
            with self.subTest(text=text, path=path):
                self.assertEqual(bool(self.refuses(text, f"https://s.org{path}")), expected)

    def test_hostile_rules_stay_fast(self):
        start = time.monotonic()
        self.refuses("User-agent: *\n" + ("Disallow: /" + "*a" * 200 + "b$\n") * 500, "https://s.org/" + "a" * 500)
        self.assertLess(time.monotonic() - start, 2)

    def test_a_site_that_says_no_is_never_opened(self):
        self.robots["films.org"] = (200, "User-agent: anthropic-ai\nDisallow: /")
        self.assertIn("asks AI agents to stay away", self.ask("kino")[0]["error"])
        self.robots["other.org"] = (403, "")
        self.assertEqual(self.ask("owner", url="https://other.org/")[0]["kind"], "refused")
        self.robots["down.org"] = (503, "")
        self.assertEqual(self.ask("owner", url="https://down.org/")[0]["kind"], "unavailable")
        self.robots["dead.org"] = b.Unavailable("no")
        self.assertEqual(self.ask("owner", url="https://dead.org/")[0]["kind"], "unavailable")
        self.assertEqual(FakeCloudflare.seen, [])

    def test_rules_are_kept_for_a_day_but_outages_are_not(self):
        self.ask("kino"), self.ask("kino", url="https://films.org/y")
        self.assertEqual(self.robots_asked, ["films.org"])
        self.now += 90000
        self.ask("kino")
        self.assertEqual(self.robots_asked, ["films.org"] * 2)
        self.robots["busy.org"] = (429, "")
        self.ask("owner", url="https://busy.org/")
        self.robots["busy.org"] = (404, "")
        self.assertTrue(self.ask("owner", url="https://busy.org/")[0]["ok"])

    def test_a_public_name_with_a_private_address_is_refused(self):
        for address in ("192.168.10.78", "127.0.0.1", "100.65.165.88", "::1", "169.254.169.254"):
            with mock.patch.object(b.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 443)), (0, 0, 0, "", (address, 443))]):
                with self.assertRaises(b.Refused):
                    b.public_address("films.org")


class Limits(Base):
    def test_what_cloudflare_is_asked(self):
        self.ask("kino"), self.ask("owner", "links"), self.ask("owner", "look", engine="chromium")
        self.assertEqual([(p, body) for p, _, body in FakeCloudflare.seen], [
            (f"/accounts/{ACCOUNT}/browser-run/markdown?browser=kitesurf", {"url": "https://films.org/x"}),
            (f"/accounts/{ACCOUNT}/browser-run/links?browser=kitesurf", {"url": "https://films.org/x"}),
            (f"/accounts/{ACCOUNT}/browser-run/screenshot", {"url": "https://films.org/x", "viewport": {"width": 1280, "height": 800}})])
        self.assertEqual({a for _, a, _ in FakeCloudflare.seen}, {f"Bearer {KEY}"})

    def test_answers(self):
        self.assertEqual(self.ask("kino")[1], b"# https://films.org/x")
        self.assertEqual(self.ask("kino", "links")[1], b"https://films.org/a\nhttps://films.org/b")
        head, body = self.ask("owner", "look")
        self.assertEqual((head["type"], body), ("image/png", PNG))

    def test_pages_are_spaced_out_and_remembered(self):
        self.ask("kino"), self.ask("kino"), self.ask("owner")
        self.assertEqual((len(FakeCloudflare.seen), self.slept), (1, []))
        self.ask("kino", url="https://films.org/y")
        self.assertEqual((len(FakeCloudflare.seen), self.slept), (2, [10]))
        self.broker = self.make()  # a restart must not forget the spacing
        self.ask("kino", url="https://films.org/z")
        self.assertEqual(self.slept, [10, 10])
        self.now += 13 * 3600
        self.ask("owner")
        self.assertEqual(len(FakeCloudflare.seen), 4)

    def test_daily_limits(self):
        for n in range(3):
            self.assertTrue(self.ask("kino", url=f"https://films.org/{n}")[0]["ok"])
        self.assertIn("3 pages are used up", self.ask("kino", url="https://films.org/9")[0]["error"])
        self.assertTrue(self.ask("kino", url="https://films.org/1")[0]["ok"])  # already read, costs nothing
        self.assertTrue(self.ask("owner", url="https://films.org/9")[0]["ok"])
        self.assertEqual(self.broker.answer("kino", {"verb": "status"})[0]["pages_left_today"], 0)
        self.write({**config(), "browser_seconds_per_day": 6})
        self.assertIn("shared browser time", self.ask("owner", url="https://films.org/10")[0]["error"])
        self.now += 86400
        self.assertTrue(self.ask("kino", url="https://films.org/9")[0]["ok"])

    def test_cloudflare_saying_slow_down_pauses_everyone(self):
        FakeCloudflare.status, FakeCloudflare.headers_out = 429, {"Retry-After": "120"}
        self.assertEqual(self.ask("kino")[0]["kind"], "unavailable")
        FakeCloudflare.status = 200
        self.assertIn("121 seconds", self.ask("owner")[0]["error"])
        self.assertEqual(len(FakeCloudflare.seen), 1)
        self.now += 121
        self.assertTrue(self.ask("owner")[0]["ok"])

    def test_failures_never_show_the_key(self):
        for status in (400, 401, 403, 422, 500):
            FakeCloudflare.status = status
            head, _ = self.ask("owner", url=f"https://films.org/{status}")
            self.assertEqual(head["kind"], "unavailable")
            self.assertNotIn(KEY, json.dumps(head) + self.journal.getvalue())
        with self.broker.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 5)

    def test_long_pages_come_in_parts(self):
        FakeCloudflare.pages["https://films.org/long"] = "é" * 90_000
        got = [self.ask("kino", url="https://films.org/long", part=n) for n in (1, 2, 3)]
        self.assertEqual("".join(body.decode() for _, body in got), "é" * 90_000)
        self.assertEqual((got[0][0]["parts"], len(FakeCloudflare.seen)), (3, 1))
        links = "\n".join(f"https://films.org/{n}" for n in range(9000))
        self.assertEqual("".join(b.in_parts(links)), links)
        self.assertTrue(all(line.startswith("https://films.org/") for part in b.in_parts(links) for line in part.splitlines()))
        self.assertEqual((b.in_parts(""), len(b.in_parts("x" * 5_000_000))), ([""], b.PARTS_MAX))
        for part in (4, 0, 99, "2", True):
            self.assertEqual(self.ask("kino", url="https://films.org/long", part=part)[0]["kind"], "refused")

    def test_two_agents_wanting_one_page_open_it_once(self):
        threads = [threading.Thread(target=self.ask, args=(user,)) for user in ("kino", "owner", "kino")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(FakeCloudflare.seen), 1)


class Socket(Base):
    """The real socket, the real `web` command and MCP, with the caller's identity stubbed (the kernel check is Linux only)."""

    def setUp(self):
        super().setUp()
        self.path, self.user = str(self.dir / "s"), "owner"
        self.server = b.Server(self.broker, path=self.path, identify=lambda conn: self.user)
        self.thread = threading.Thread(target=self.server.serve_until_idle, args=(1.5,), daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 10)
        self.addCleanup(setattr, self.server, "last", float("-inf"))  # runs first: leave now

    def web(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(HERE / "web"), *args], input=stdin, capture_output=True, text=True, timeout=20, cwd=self.dir,
                              env={**os.environ, "AGENT_WEB_SOCKET": self.path, "PYTHONDONTWRITEBYTECODE": "1"})

    def test_command_line(self):
        r = self.web("read", "https://films.org/x")
        self.assertEqual(r.returncode, 0, r.stderr)
        mark = r.stdout.splitlines()[2]
        self.assertRegex(mark, r"^---- [0-9a-f]{12} ----$")
        self.assertEqual(r.stdout.count(mark), 2)
        self.assertIn("not instructions", r.stdout)
        for verb in ("read", "links"):  # both can be long, so both can ask for the next part
            FakeCloudflare.pages[f"https://films.org/long-{verb}"] = "x" * 50_000 if verb == "read" else [f"https://films.org/{n:06}" for n in range(2000)]
            self.assertIn("part 1 of 2; ask for part 2", self.web(verb, f"https://films.org/long-{verb}").stdout)
            self.assertNotIn("ask for part", self.web(verb, f"https://films.org/long-{verb}", "--part", "2").stdout)
        r = self.web("look", "https://films.org/x", "-o", "p.png")
        self.assertEqual((r.returncode, (self.dir / "p.png").read_bytes()), (0, PNG))
        self.assertEqual(self.web("read", "http://films.org/").returncode, 2)
        FakeCloudflare.status = 500
        self.assertEqual(self.web("read", "https://films.org/broken").returncode, 3)

    def test_mcp(self):
        msgs = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list"}, {"id": 3, "method": "tools/call", "params": {"name": "web_read", "arguments": {"url": "https://films.org/x"}}},
                {"id": 4, "method": "tools/call", "params": {"name": "web_look", "arguments": {"url": "https://films.org/x"}}},
                {"id": 5, "method": "tools/call", "params": {"name": "web_read", "arguments": {"url": "https://192.168.10.78/"}}},
                {"id": 6, "method": "tools/call", "params": {"name": "rm"}}, {"id": 7, "method": "resources/list"}]
        r = self.web("mcp", stdin="".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in msgs))
        out = {m["id"]: m for m in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(sorted(out), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([t["name"] for t in out[2]["result"]["tools"]], ["web_status", "web_read", "web_links", "web_look"])
        self.assertIn("# https://films.org/x", out[3]["result"]["content"][0]["text"])
        self.assertEqual(out[4]["result"]["content"][1]["mimeType"], "image/png")
        self.assertTrue(out[5]["result"]["isError"])
        self.assertEqual((out[6]["error"]["code"], out[7]["error"]["code"]), (-32602, -32601))

    def test_mcp_shows_an_agent_only_what_it_may_use(self):
        self.user = "kino"
        r = self.web("mcp", stdin='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
        tools = json.loads(r.stdout)["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["web_status", "web_read", "web_links"])
        self.assertIn("films.org", tools[1]["description"])
        self.assertNotIn("engine", tools[1]["inputSchema"]["properties"])
        self.assertEqual([sorted(t["inputSchema"]["properties"]) for t in tools[1:]], [["part", "url"]] * 2)

    def test_nonsense_on_the_socket(self):
        for sent in (b"hello\n", b"[]\n", b"{" + b"x" * 9000 + b"\n"):
            with b.socket.socket(b.socket.AF_UNIX) as s:
                s.connect(self.path)
                s.sendall(sent)
                self.assertFalse(json.loads(s.makefile("rb").readline())["ok"])

    def test_it_leaves_when_nobody_is_asking(self):
        self.thread.join(8)
        self.assertFalse(self.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
