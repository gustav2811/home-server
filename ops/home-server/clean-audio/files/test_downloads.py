"""The qBittorrent client against a local stand-in, and when a torrent may go. No real qBittorrent is involved."""
import json
import os
import shutil
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from contract.record import NOTHING, Fingerprint, Store, TitleRecord

from .downloads import DownloadsError, Gone, NoDownloads, QBittorrent
from .fixtures import Library, clip, sha
from .replacer import _is_sample

DAY = 24 * 3600
A, B = "a" * 40, "b" * 40


class Fake:
    """The few answers we use, in the shape qBittorrent's Web API documents them."""

    def __init__(self, folder: Path):
        self.folder, self.torrents, self.session, self.logins = folder, {}, None, 0
        self.password: str | None = None
        self.deleted: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, code, body, **headers):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                for key, value in headers.items():
                    self.send_header(key.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if not self.allowed():
                    return self.answer(403, b"Forbidden")
                if url.path == "/api/v2/torrents/info":
                    wanted = query.get("hashes", "").split("|") if query.get("hashes") else None
                    return self.answer(200, [{k: v for k, v in t.items() if k != "files"} for h, t in fake.torrents.items()
                                             if wanted is None or h in wanted])
                if url.path == "/api/v2/torrents/files":
                    t = fake.torrents.get(query["hash"])
                    return self.answer(200, t["files"]) if t else self.answer(404, b"")
                self.answer(404, b"")

            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                if self.path == "/api/v2/auth/login":
                    fake.logins += 1
                    if form.get("password") != fake.password:
                        return self.answer(200, b"Fails.")
                    fake.session = f"SID={fake.logins}"
                    return self.answer(200, b"Ok.", Set_Cookie=f"{fake.session}; HttpOnly; path=/")
                if not self.allowed():
                    return self.answer(403, b"Forbidden")
                if self.path == "/api/v2/torrents/delete":
                    fake.deleted.append(form)
                    t = fake.torrents.pop(form["hashes"])
                    for f in t["files"]:
                        (fake.folder / f["name"]).unlink(missing_ok=True)
                    return self.answer(200, b"")
                self.answer(404, b"")

            def allowed(self):
                return fake.password is None or fake.session and fake.session in (self.headers.get("Cookie") or "")

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def add(self, torrent: str, names: list[str], state: str = "stoppedUP"):
        self.torrents[torrent] = {"hash": torrent, "save_path": "/media/downloads", "state": state, "progress": 1,
                                  "amount_left": 0, "files": [
                                      {"name": n, "size": (self.folder / n).stat().st_size} for n in names]}


class WithTorrents(Library):
    def setUp(self):
        super().setUp()
        self.down = self.lib / "downloads"
        self.down.mkdir()
        self.fake = Fake(self.down)
        self.addCleanup(self.fake.close)
        self.qb = QBittorrent(self.fake.url, {"/media": str(self.lib)}, timeout=5)

    def download(self, name: str, torrent_file: str, library_name: str | None) -> Path | None:
        target = self.down / torrent_file
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(clip(name).path, target)
        if library_name:
            os.link(target, self.lib / "movies" / library_name)
            return self.lib / "movies" / library_name
        return None

    def finish(self, days=1.0, dry_run=False):
        self.time += days * DAY
        return self.replacer(self.qb).finish_held(dry_run=dry_run)

    def replace(self, source: Path, name: str = "stereo.mkv"):
        return self.swap(source, name, self.replacer(self.qb))


class Client(WithTorrents):
    def test_matches_by_inode_through_the_path_map(self):
        film = self.download("stereo.mkv", "Film/film.mkv", "Film.mkv")
        twin = self.lib / "movies" / "Twin.mkv"  # the same bytes, but its own storage
        shutil.copyfile(film, twin)
        os.link(twin, self.root / "elsewhere")
        self.fake.add(A, ["Film/film.mkv"])
        self.assertEqual((self.qb.copy_of(film), self.qb.copy_of(twin)), (A, None))
        self.assertEqual(self.qb.files_of(A), [self.down / "Film/film.mkv"])
        self.fake.torrents[A]["progress"] = 0.5
        self.assertIsNone(self.qb.copy_of(film))

    def test_only_a_stopped_complete_torrent_has_finished(self):
        self.download("stereo.mkv", "film.mkv", None)
        for state, done in (("stoppedUP", True), ("pausedUP", True), ("uploading", False), ("stalledUP", False),
                            ("queuedUP", False), ("stoppedDL", False), ("checkingUP", False), ("missingFiles", False)):
            self.fake.add(A, ["film.mkv"], state)
            self.assertEqual(self.qb.finished_seeding(A), done, state)
            if not done:
                with self.assertRaises(DownloadsError):
                    self.qb.remove(A)
        self.assertEqual(self.fake.deleted, [])

    def test_never_more_than_the_one_torrent(self):
        for bad in ("all", "", f"{A}|{B}", "x" * 40, None):
            with self.subTest(bad), self.assertRaises(DownloadsError):
                self.qb.remove(bad)
        with self.assertRaises(Gone):
            self.qb.remove(A)
        self.assertEqual(self.fake.deleted, [])

    def test_paths_outside_the_torrent_folder_are_ignored(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        self.fake.torrents[A]["files"][0]["name"] = "../movies/Film.mkv"
        self.assertIsNone(self.qb.copy_of(film))

    def test_login_and_an_expired_session(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        self.fake.password = "right"
        with self.assertRaisesRegex(DownloadsError, "refused the login"):
            QBittorrent(self.fake.url, {"/media": str(self.lib)}, "u", "wrong").copy_of(film)
        secret = self.tmp / "secret"
        secret.write_text("right\n")
        self.assertIsInstance(QBittorrent.from_config(self.cfg), NoDownloads)
        client = QBittorrent.from_config({"downloads": {"url": self.fake.url, "path_map": {"/media": str(self.lib)},
                                                        "username": "u", "password_file": str(secret)}})
        self.assertEqual(client.copy_of(film), A)
        self.fake.session = "SID=gone"
        self.assertEqual(client.copy_of(film), A)

    def test_away(self):
        self.fake.close()
        with self.assertRaisesRegex(DownloadsError, "can't be reached"):
            self.qb.finished_seeding(A)


class Torrents(WithTorrents):
    def test_a_film_whose_torrent_has_stopped(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"], "uploading")
        self.assertTrue(self.replace(film).held.exists())  # beside the download, for the first day
        self.assertEqual(sha(self.down / "film.mkv"), sha(clip("stereo.mkv").path))
        self.assertEqual(self.finish(0.5), [])
        self.assertIn("still seeding", self.finish(0.5)[1])
        self.assertEqual((self.fake.deleted, self.shas(self.hold)), ([], []))
        self.fake.torrents[A]["state"] = "stoppedUP"
        self.assertIn("would be", self.finish(1, dry_run=True)[0])
        self.assertEqual(self.fake.deleted, [])
        self.assertIn("is removed", self.finish(0)[0])
        self.assertEqual(self.fake.deleted, [{"hashes": A, "deleteFiles": "true"}])
        self.assertFalse((self.down / "film.mkv").exists())
        self.assertComplete(clip("stereo.mkv").path, film)
        self.assertEqual(self.replacer(self.qb).pending(), [])

    def test_a_damaged_new_file_keeps_the_torrent(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        self.replace(film)
        stat = os.stat(film)
        with open(film, "r+b") as fh:
            fh.seek(stat.st_size // 2)
            fh.write(b"\0" * 64)
        os.utime(film, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaisesRegex(Exception, "back in its place"):
            self.finish()
        original = sha(clip("stereo.mkv").path)
        self.assertEqual((self.fake.deleted, sha(self.down / "film.mkv"), sha(film)), ([], original, original))

    def test_qbittorrent_away_during_the_swap(self):
        """The original is linked, and its torrent is found and removed a day later all the same."""
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        url, self.qb.url = self.qb.url, "http://127.0.0.1:1"
        held = self.replace(film).held
        self.assertTrue(held.exists())
        self.finish()
        self.assertTrue(held.exists())
        self.qb.url = url
        self.finish(0)
        self.assertEqual((held.exists(), len(self.fake.deleted), self.replacer(self.qb).pending()), (False, 1, []))

    def test_a_torrent_removed_by_hand(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"], "uploading")
        self.replace(film)
        self.fake.torrents.clear()
        self.finish()
        self.assertEqual((self.replacer(self.qb).pending(), self.fake.deleted), ([], []))

    def test_an_upgraded_title_leaves_its_torrent_alone(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        self.replace(film)
        os.replace(shutil.copy(clip("5.1.mkv").path, self.lib / "u"), film)
        self.assertIn("left alone", " ".join(self.finish()))
        self.assertEqual((self.fake.deleted, self.replacer(self.qb).pending()), ([], []))

    def season(self) -> list[Path]:
        episodes = [self.download("stereo.mkv", f"Season/e{n}.mkv", f"E{n}.mkv") for n in (1, 2, 3)]
        (self.down / "Season/info.nfo").write_text("text")
        (self.down / "Season/sample.mkv").write_bytes(bytes(1000))
        self.fake.add(B, [f"Season/{n}" for n in ("e1.mkv", "e2.mkv", "e3.mkv", "info.nfo", "sample.mkv")])
        return episodes

    def test_a_season_pack_waits_for_its_last_episode(self):
        e1, e2, e3 = self.season()
        self.replace(e1)
        self.assertIn("e2.mkv is a library file that hasn't been rewritten", self.finish()[1])
        self.replace(e2)
        self.assertIn("first day", self.finish(0.5)[0])  # e2's only original is in the torrent
        self.assertIn("e3.mkv", self.finish(0.5)[1])
        # Nothing to remove from the third, so it's never rewritten and has nothing to wait for.
        mark = Fingerprint.of(e3)
        Store(self.state).save(TitleRecord("movies/E3.mkv", "episode", NOTHING, "v", mark, mark))
        self.assertIn("is removed", self.finish(0)[0])
        self.assertEqual(len(self.fake.deleted), 1)
        self.assertEqual(sha(e3), sha(clip("stereo.mkv").path))  # its library name keeps the storage
        self.assertComplete(clip("stereo.mkv").path, e1)
        self.assertEqual(self.replacer(self.qb).pending(), [])

    def test_a_season_pack_with_an_episode_the_library_never_had(self):
        episodes = self.season()
        for e in episodes[:2]:
            self.replace(e)
        episodes[2].unlink()
        self.assertIn("only copy", self.finish()[-1])
        self.assertEqual(self.fake.deleted, [])

    def pack(self, *extra: str) -> tuple[Path, Path]:
        """Two episodes, both rewritten and checked, in a torrent that has just stopped."""
        e1, e2 = (self.download("stereo.mkv", f"Season/e{n}.mkv", f"E{n}.mkv") for n in (1, 2))
        self.fake.add(B, ["Season/e1.mkv", "Season/e2.mkv", *extra], "uploading")
        self.replace(e1)
        self.replace(e2)
        self.finish()
        self.fake.torrents[B]["state"] = "stoppedUP"
        return e1, e2

    def stays(self, words: str) -> None:
        self.assertIn(words, " ".join(self.finish()))
        self.assertEqual(self.fake.deleted, [])

    def test_a_season_pack_with_an_episode_that_went_missing_or_bad(self):
        e1, e2 = self.pack()
        aside = e1.rename(self.root / "aside.mkv")
        self.stays("E1.mkv isn't in the library any more")
        (self.lib / "junk").write_bytes(b"junk")
        os.replace(self.lib / "junk", e1)
        self.stays("another file has replaced E1.mkv, but it can't be read")
        data = clip("5.1.mkv").path.read_bytes()
        (self.lib / "part").write_bytes(data[:len(data) // 2])
        os.replace(self.lib / "part", e1)
        self.stays("another file has replaced E1.mkv")
        os.replace(shutil.copy(clip("5.1.mkv").path, self.lib / "u"), e1)  # a good upgrade is no reason to keep it
        self.assertIn("is removed", " ".join(self.finish()))
        self.assertTrue(aside.exists() and e2.exists())

    def test_an_episode_named_sample_is_no_sample(self):
        for name in ("S01E02 The Free Sample.mkv", "S01E02.The.Free.Sample.mkv", "Sample.mkv"):
            with self.subTest(name):
                film = self.download("stereo.mkv", "Season/e1.mkv", "E1.mkv")
                other = self.down / "Season" / name
                shutil.copyfile(clip("5.1.mkv").path, other)
                self.fake.add(B, ["Season/e1.mkv", f"Season/{name}"])
                self.replace(film)
                self.stays("only copy")
                film.unlink()
                shutil.rmtree(self.state)

    def test_what_a_sample_is(self):
        for path, size, sample in (("F/film-sample.mkv", 50, True), ("F/Sample/abc.mkv", 50, True), ("F/sample.mkv", 50, True),
                                   ("F/film-sample.mkv", 500, False), ("F/Sample/abc.mkv", 500, False),
                                   ("F/The Free Sample.mkv", 50, False), ("Sample Season/e2.mkv", 50, False),
                                   ("F/Resampled.mkv", 50, False)):
            self.assertEqual(_is_sample(Path(path), size, 1000), sample, path)

    def test_a_torrent_whose_files_cannot_all_be_listed(self):
        self.pack()
        whole = self.fake.torrents[B]["files"]
        self.fake.torrents[B]["files"] = [*whole, {"name": "../other/e3.mkv", "size": 5}]
        self.stays("outside its own folder")
        self.fake.torrents[B]["files"] = [*whole, {"name": "Season/e3.mkv", "size": 5}]
        self.stays("isn't there")
        self.fake.torrents[B]["files"] = []
        self.stays("lists no files")
        self.fake.torrents[B]["files"] = whole[:1]
        self.stays("isn't among its files")
        self.fake.torrents[B]["files"] = [*whole, {"name": "Season/e3.mkv", "size": 5, "priority": 0}]  # deselected
        self.assertIn("is removed", " ".join(self.finish()))

    def test_a_rewrite_that_changed_since_its_check(self):
        film = self.download("stereo.mkv", "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"], "uploading")
        self.replace(film)
        self.finish()
        self.fake.torrents[A]["state"] = "stoppedUP"
        with open(film, "r+b") as fh:
            fh.write(b"\0" * 64)
        self.assertIn("has changed", self.finish()[0])
        self.assertEqual(self.fake.deleted, [])


if __name__ == "__main__":
    unittest.main()
