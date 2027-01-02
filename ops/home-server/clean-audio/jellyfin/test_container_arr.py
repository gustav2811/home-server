"""The pinned Sonarr and Radarr, importing a real file through the import script into the pinned Jellyfin's library.

Nothing goes to the internet: the series and the film are written straight into each app's database, and the
import is started the way the app's own Manual Import screen starts it.
"""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any

from .testkit import ARR_SCRIPT, Container, Server, docker, need_docker, pinned_image, video, wait

SHOW, FILM = "series/Library/Garden Tales", "movies/Library/Turnip (2001)"
IMAGES = "media-arr/compose.yaml"
QUALITY = {"quality": {"id": 4, "name": "HDTV-720p"}, "revision": {"version": 1, "real": 0, "isRepack": False}}


class App:
    """Sonarr or Radarr, with one title in it."""

    def __init__(self, name: str, library: Path, shared: Path):
        self.name, self.library, self.key = name, library, None
        self.config = Path(tempfile.mkdtemp(prefix="clean-audio-arr-"))
        owner = os.getuid() or 1000  # these images won't run as root
        self.container = Container(pinned_image(IMAGES, name), {"sonarr": 8989, "radarr": 7878}[name],
                                   "-e", f"PUID={owner}", "-e", f"PGID={owner}", "-e", "UMASK=000",
                                   "-v", f"{self.config}:/config", "-v", f"{library}:/media", "-v", f"{shared}:/clean-audio")
        try:
            wait(f"{name} to start", self._up, 90)
            self.container.stop()
            self._add_title()
            self.container.start()
            wait(f"{name} to start again", self._up, 90)
            media = self.call("GET", "config/mediamanagement")
            self.call("PUT", "config/mediamanagement", {**media, "useScriptImport": True, "copyUsingHardlinks": True,
                                                        "scriptImportPath": f"/clean-audio/{ARR_SCRIPT.name}"})
            self.call("PUT", "config/host", {**self.call("GET", "config/host"), "logLevel": "debug"})
        except BaseException:
            print(self.container.logs()[-3000:])
            self.close()
            raise

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if not self.key:  # read once: the app empties this file for a moment when it writes it again
            self.key = re.search("<ApiKey>(.+?)</ApiKey>", (self.config / "config.xml").read_text(encoding="utf-8"))[1]
        request = urllib.request.Request(f"{self.container.url}/api/v3/{path}", method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Api-Key": self.key, "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30) as answer:
            return json.load(answer)

    def _up(self) -> bool:
        try:
            return bool(self.call("GET", "system/status").get("version"))
        except (OSError, TypeError, ValueError):
            return False

    def _add_title(self) -> None:
        with closing(sqlite3.connect(self.config / f"{self.name}.db")) as db, db:
            def insert(table: str, **row: Any) -> None:
                db.execute(f"insert into {table} ({','.join(row)}) values ({','.join('?' * len(row))})", list(row.values()))

            now = "2026-01-01 00:00:00Z"
            if self.name == "sonarr":
                insert("RootFolders", Path="/media/series/Library")
                insert("Series", Id=1, TvdbId=999999902, TvRageId=0, Title="Garden Tales", TitleSlug="garden-tales",
                       CleanTitle="gardentales", Status=1, Overview="", Images="[]", Path=f"/media/{SHOW}", Monitored=1,
                       SeasonFolder=1, Runtime=1, SeriesType=0, UseSceneNumbering=0, Year=2001, SortTitle="garden tales",
                       Seasons='[{"seasonNumber": 1, "monitored": true, "images": []}]', Actors="[]", Genres="[]",
                       Ratings='{"votes": 0, "value": 0}', QualityProfileId=1, Tags="[]", Added=now, LastInfoSync=now,
                       TvMazeId=0, OriginalLanguage=1)
                for n in range(1, 6):
                    insert("Episodes", Id=n, SeriesId=1, SeasonNumber=1, EpisodeNumber=n, Title=f"Part {n}", EpisodeFileId=0,
                           Monitored=1, AirDate="2001-01-01", AirDateUtc=now, Images="[]", UnverifiedSceneNumbering=0,
                           Ratings='{"votes": 0, "value": 0}', Runtime=1)
            else:
                insert("RootFolders", Path="/media/movies/Library")
                insert("MovieMetadata", Id=1, TmdbId=999999901, Images="[]", Genres="[]", Title="Turnip", SortTitle="turnip",
                       CleanTitle="turnip", OriginalTitle="Turnip", CleanOriginalTitle="turnip", OriginalLanguage=1, Status=3,
                       LastInfoSync=now, Runtime=1, Year=2001, Ratings="{}", Recommendations="[]", Keywords="[]")
                insert("Movies", Id=1, Path=f"/media/{FILM}", Monitored=1, QualityProfileId=1, Added=now, Tags="[]",
                       MovieFileId=0, MinimumAvailability=1, MovieMetadataId=1)

    def import_file(self, name: str, episode: int | None = None, mode: str = "move") -> dict:
        """Manual Import, as the app's own screen does it. Returns the finished command."""
        source = f"downloads/{name}"
        video(self.library / source, None)
        (self.library / source).chmod(0o666)
        which = {"seriesId": 1, "episodeIds": [episode]} if episode else {"movieId": 1}
        command = self.call("POST", "command", {"name": "ManualImport", "importMode": mode, "files": [
            {"path": f"/media/{source}", "quality": QUALITY, "languages": [{"id": 1, "name": "English"}], **which}]})

        def finished() -> dict | None:
            now = self.call("GET", f"command/{command['id']}")
            return now if now["status"] in ("completed", "failed") else None
        return wait("the import", finished, 90)

    def imported(self, episode: int | None = None) -> str | None:
        """Where the app now thinks the file is, relative to the library."""
        if episode:
            files = {f["id"]: f for f in self.call("GET", "episodefile?seriesId=1")}
            row = files.get(self.call("GET", f"episode/{episode}")["episodeFileId"])
        else:
            row = next(iter(self.call("GET", "moviefile?movieId=1")), None)
        return row and row["path"].removeprefix("/media/")

    def close(self) -> None:
        self.container.remove()
        shutil.rmtree(self.config, ignore_errors=True)


class Arr(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        for app in ("sonarr", "radarr"):
            need_docker(pinned_image(IMAGES, app))
        cls.server = s = Server(monitor_delay=1)
        cls.addClassCleanup(s.close)
        (s.library / "downloads").mkdir()
        cls.shared = s.tmp / "shared"
        (s.tmp / "state/imports").mkdir(parents=True)
        cls.shared.mkdir()
        shutil.copy(ARR_SCRIPT, cls.shared)
        shutil.copy(s.tmp / "api-key", cls.shared / "jellyfin-api-key")
        (cls.shared / "imports").mkdir()
        for path in (s.library, *(p for p in s.library.rglob("*")), cls.shared, cls.shared / "imports"):
            path.chmod(0o777)
        cls.settings(f"http://{cls.address()}:8096")

    @classmethod
    def address(cls) -> str:
        return docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                      cls.server.container.name).stdout.strip()

    @classmethod
    def settings(cls, url: str) -> None:
        (cls.shared / "clean-audio-import.conf").write_text(
            f"JELLYFIN_URL={url}\nAPI_KEY_FILE=/clean-audio/jellyfin-api-key\n", encoding="utf-8")

    def markers(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.shared / "imports").glob("*.json"))]

    def hand_over_markers(self) -> None:
        """In real life the two folders are one mount."""
        for path in (self.shared / "imports").glob("*.json"):
            shutil.move(path, self.server.tmp / "state/imports" / path.name)

    def run_app(self, name: str, folder: str, episode: int | None) -> None:
        s = self.server
        app = App(name, s.library, self.shared)
        self.addCleanup(app.close)
        first = "Garden.Tales.S01E01.720p.HDTV.x264-TEST.mkv" if episode else "Turnip.2001.720p.HDTV.x264-TEST.mkv"

        with self.subTest("DeferMove: the script runs and the app moves the file itself"):
            app.import_file(first, episode)
            title = app.imported(episode)
            self.assertIsNotNone(title, app.container.logs()[-2500:])
            self.assertTrue(title.startswith(folder + "/"), title)
            self.assertTrue((s.library / title).is_file())
            self.assertFalse((s.library / "downloads" / first).exists())   # moved, so the app did the move
            [marker] = self.markers()
            self.assertEqual((marker["app"], marker["folder"], marker["destination"]),
                             (name, f"/media/{folder}", f"/media/{title}"))
            log = (app.config / "logs" / f"{name}.debug.txt").read_text(encoding="utf-8", errors="replace")
            self.assertIn("[MoveStatus] DeferMove", log)

        # The job finishes it, and it's shown.
        self.hand_over_markers()
        s.scan()
        s.finish(title)
        (s.library / title).chmod(0o666)
        s.reconcile()
        self.assertIn("all items", s.seen(s.by_path()[title]))

        with self.subTest("a same-name upgrade is never visible"), s.watched() as sightings:
            inode = (s.library / title).stat().st_ino
            app.import_file(first, episode, mode="copy")
            self.assertEqual(app.imported(episode), title)
            self.assertNotEqual((s.library / title).stat().st_ino, inode)
            self.assertTrue((s.library / "downloads" / first).exists())
            s.scan()
            self.assertEqual(s.seen(s.by_path()[title]), set())
            self.hand_over_markers()
            s.reconcile()
            self.assertEqual(s.seen(s.by_path()[title]), set())
        self.assertEqual(sightings, [])
        (s.library / "downloads" / first).unlink()

        with self.subTest("Jellyfin can't be reached: the import still works, and leaves a marker"):
            self.settings("http://192.0.2.1:8096")  # an address that never answers
            app.import_file(first, episode)
            self.assertFalse((s.library / "downloads" / first).exists())
            self.assertEqual(len(self.markers()), 1)
            self.hand_over_markers()
            self.settings(f"http://{self.address()}:8096")

        with self.subTest("without the script file, the app refuses every import"):
            script = self.shared / ARR_SCRIPT.name
            script.rename(script.with_suffix(".away"))
            try:
                app.import_file(first, episode)
                self.assertTrue((s.library / "downloads" / first).exists())  # not imported: why it must stay in place
            finally:
                script.with_suffix(".away").rename(script)

    def test_sonarr(self) -> None:
        self.run_app("sonarr", SHOW, 1)

    def test_radarr(self) -> None:
        self.run_app("radarr", FILM, None)


if __name__ == "__main__":
    unittest.main()
