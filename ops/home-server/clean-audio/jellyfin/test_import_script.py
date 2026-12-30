"""The import script inside the pinned Sonarr and Radarr images: whatever happens, the import goes on.

Jellyfin is a small stand-in here that can misbehave; test_container_imports and test_container_arr use the real one.
"""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .testkit import ARR_SCRIPT, Container, docker, need_docker, pinned_image

SHOW = 'series/Library/Tom\'s "Garden" & $(touch pwned) `Tales`'
ITEMS = [
    {"Id": "s1", "Type": "Series", "Name": "Show\n[MoveStatus] MoveComplete", "Path": f"/media/{SHOW}", "Tags": ["x", "clean-ready"],
     "LockedFields": [], "LockData": False, "Overview": "Ünïcode \"quotes\"", "Status": "Ended", "Chapters": [1]},
    {"Id": "n1", "Type": "Season", "Name": "Season", "Path": f"/media/{SHOW}/Season 01", "Tags": ["clean-ready"]},
    {"Id": "e1", "Type": "Episode", "Name": "One", "Path": f"/media/{SHOW}/Season 01/1.mkv", "Tags": ["clean-ready"]},
    {"Id": "e2", "Type": "Episode", "Name": "Two", "Path": f"/media/{SHOW}/Season 01/2.mkv", "Tags": ["clean-ready"]},
    {"Id": "s2", "Type": "Series", "Name": "Near", "Path": f"/media/{SHOW} 2", "Tags": ["clean-ready"]},
]


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.mode, self.posts, self.asked = "ok", {}, []
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def answer(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        mode, where = self.server.mode, urlparse(self.path)
        if mode == "hang":
            time.sleep(60)
        if mode == "drip":  # keeps the connection busy for ever
            self.send_response(200)
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b" ")
                    time.sleep(0.2)
            except OSError:
                return
        self.server.asked.append((self.headers.get("Authorization"), parse_qs(where.query)))
        status = {"refuse": 401, "break": 500}.get(mode, 200)
        text = {"nonsense": "<html>", "wrong shape": '{"Items": "x"}'}.get(mode, json.dumps({"Items": ITEMS}))
        if self.command == "POST":
            self.server.posts[where.path.split("/")[-1]] = json.loads(body)
            status, text = (500 if mode == "read only" else 204), ""
        self.send_response(status)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text.encode())

    do_GET = do_POST = answer

    def log_message(self, *args) -> None:
        pass


class Script(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.apps = {}
        cls.tmp = Path(tempfile.mkdtemp(prefix="clean-audio-script-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.tmp.chmod(0o777)
        shutil.copy(ARR_SCRIPT, cls.tmp)
        (cls.tmp / "key").write_text("sekrit\n")
        for app in ("sonarr", "radarr"):
            image = pinned_image("media-arr/compose.yaml", app)
            need_docker(image)
            cls.apps[app] = Container(image, None, "--network", "host", "-v", f"{cls.tmp}:/clean-audio",
                                      "--entrypoint", "sleep", command=["900"])
            cls.addClassCleanup(cls.apps[app].remove)

    def setUp(self) -> None:
        self.stub = Stub()
        self.addCleanup(self.stub.server_close)
        self.addCleanup(self.stub.shutdown)
        self.markers = self.tmp / "imports"
        shutil.rmtree(self.markers, ignore_errors=True)
        self.markers.mkdir()
        self.markers.chmod(0o777)
        self.settings()

    def settings(self, **over) -> None:
        values = {"JELLYFIN_URL": f"http://127.0.0.1:{self.stub.server_port}", "API_KEY_FILE": "/clean-audio/key",
                  "MAX_SECONDS": 6, **over}
        (self.tmp / "clean-audio-import.conf").write_text("# a comment\n" + "".join(f"{k}={v}\r\n" for k, v in values.items()))

    def run_script(self, env: dict | None = None, args: tuple | None = None, app: str = "sonarr", limit: float = 12):
        destination = f"/media/{SHOW}/Season 01/2.mkv"
        env = {"sonarr_series_path": f"/media/{SHOW}", "sonarr_destinationpath": destination} if env is None else env
        args = ("/media/downloads/x.mkv", destination) if args is None else args
        started = time.monotonic()
        done = docker("exec", "-u", "1000:1000", *(x for k, v in env.items() for x in ("-e", f"{k}={v}")), self.apps[app].name,
                      f"/clean-audio/{ARR_SCRIPT.name}", *args, check=False)
        self.took = time.monotonic() - started
        self.assertEqual((done.returncode, done.stdout), (0, "[MoveStatus] DeferMove\n"), done.stderr)
        self.assertLess(self.took, limit)
        # The app reads stderr as well, one line at a time.
        self.assertFalse([x for x in done.stderr.splitlines() if x.startswith("[")], done.stderr)
        self.assertNotIn("sekrit", done.stderr)
        return done

    def marker(self) -> dict:
        [path] = self.markers.glob("*.json")
        self.assertEqual(len(list(self.markers.iterdir())), 1)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_takes_the_tag_off(self) -> None:
        for app in self.apps:
            with self.subTest(app):
                self.setUp()
                self.run_script(app=app)
                self.assertEqual(set(self.stub.posts), {"s1", "n1", "e2"})      # not episode 1, nor the show next to it
                self.assertEqual(self.stub.posts["s1"], {"Name": ITEMS[0]["Name"], "LockData": False, "Status": "Ended",
                                                         "Overview": "Ünïcode \"quotes\"", "Tags": ["x"]})
                self.assertEqual(self.marker(), {"schema": 1, "app": "sonarr", "folder": f"/media/{SHOW}", "source": "/media/downloads/x.mkv",
                                                 "destination": f"/media/{SHOW}/Season 01/2.mkv"})
                self.assertEqual(self.stub.asked[0][0], 'MediaBrowser Token="sekrit"')
        self.assertFalse((self.tmp / "pwned").exists())

    def test_radarr_variables(self) -> None:
        self.run_script({"radarr_movie_path": "/media/movies/Library/Turnip/", "radarr_destinationpath": "x"},
                        ("a", "/media/movies/Library/Turnip/t.mkv"), app="radarr")
        self.assertEqual({k: self.marker()[k] for k in ("app", "folder", "destination")},
                         {"app": "radarr", "folder": "/media/movies/Library/Turnip", "destination": "/media/movies/Library/Turnip/t.mkv"})

    def test_jellyfin_misbehaves(self) -> None:
        for mode in ("hang", "drip", "refuse", "break", "nonsense", "wrong shape", "read only"):
            with self.subTest(mode):
                self.setUp()
                self.stub.mode = mode
                self.assertIn("left to the reconciler", self.run_script().stderr)
                self.marker()

    def test_nothing_listens(self) -> None:
        for url in ("http://127.0.0.1:1", "http://192.0.2.1:8096", "http://no.such.host.invalid", "nonsense", ""):
            with self.subTest(url):
                self.setUp()
                self.settings(JELLYFIN_URL=url)
                self.assertIn("left to the reconciler", self.run_script().stderr)
                self.marker()

    def test_bad_settings(self) -> None:
        for name, change in {
            "no file": lambda: (self.tmp / "clean-audio-import.conf").unlink(),
            "empty": lambda: (self.tmp / "clean-audio-import.conf").write_text(""),
            "junk": lambda: (self.tmp / "clean-audio-import.conf").write_bytes(os.urandom(500)),
            "a program": lambda: (self.tmp / "clean-audio-import.conf").write_text("exit 3\nMAX_SECONDS=$(sleep 99)\nPATH=/none\n"),
            "no key": lambda: self.settings(API_KEY_FILE="/none"),
            "a silly limit": lambda: self.settings(MAX_SECONDS="-1; exit 5"),
        }.items():
            with self.subTest(name):
                self.setUp()
                change()
                self.run_script(limit=25)
                self.marker()

    def test_no_place_for_markers(self) -> None:
        self.markers.chmod(0o555)
        done = self.run_script()
        self.assertIn("couldn't write a marker", done.stderr)
        self.assertEqual(set(self.stub.posts), {"s1", "n1", "e2"})     # the tag still goes
        shutil.rmtree(self.markers)
        self.run_script()

    def test_odd_environments(self) -> None:
        for name, (env, args) in {
            "nothing": ({}, ()),
            "a Test event": ({"sonarr_eventtype": "Test"}, ()),
            "a Test event from Radarr": ({"radarr_eventtype": "Test", "radarr_movie_path": "/x"}, ("a", "b")),
            "no folder": ({}, ("a", "/media/b.mkv")),
            "no destination": ({"sonarr_series_path": "/media/x"}, ()),
        }.items():
            with self.subTest(name):
                self.setUp()
                self.run_script(env, args)
                self.assertEqual((list(self.markers.iterdir()), self.stub.asked), ([], []))
        self.run_script({"sonarr_series_path": "/media/a\nb\\", "x": "y" * 50000}, ("a", "/media/a\nb\\/c\t.mkv"))
        self.assertEqual(self.marker()["destination"], "/media/a\nb\\/c\t.mkv")

    def test_being_stopped(self) -> None:
        self.stub.mode = "hang"
        out: list = []
        thread = threading.Thread(target=lambda: out.append(self.run_script()))
        thread.start()
        time.sleep(1.5)
        docker("exec", self.apps["sonarr"].name, "pkill", "-TERM", "-f", ARR_SCRIPT.name)
        thread.join(15)
        self.assertEqual(len(out), 1)                                   # its checks passed: DeferMove, and exit 0


if __name__ == "__main__":
    unittest.main()
