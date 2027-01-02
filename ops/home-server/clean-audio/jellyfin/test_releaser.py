"""Readiness and the reconciler against a fake Jellyfin: every way to fail must hide, never show."""
import json
import os
import re
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from contract.config import load_config
from contract.job import finish_conversions
from contract.record import HELD, NOTHING, READY, RELEASED, Fingerprint, Store, TitleRecord, WordRecord

from . import library, web
from .__main__ import main
from .api import Jellyfin, JellyfinError, key
from .history import parse_time
from .library import PathMap, Readiness
from .releaser import Releaser

SHOW = "series/Library/Garden Tales"
FILM = "movies/Library/Turnip (2001)/Turnip (2001).mkv"
R, B = "clean-ready", "clean-pending"


def episode(n: int, kind: str = "mkv") -> str:
    return f"{SHOW}/Season 01/Garden Tales - S01E{n:02}.{kind}"


class FakeJellyfin(Jellyfin):
    """Answers like the real one for the calls we make, including copying a series' tag changes to its children."""

    def __init__(self) -> None:
        super().__init__("http://fake", "token")
        self.rows: dict[str, dict] = {}
        self.count = 0
        self.people = {"a" * 32: self._person("viewer"), "b" * 32: self._person("other")}
        self.data: dict[tuple, dict] = {}
        self.sessions: list[dict] = []
        self.fail: list[tuple] = []        # (method, part of the path, status)
        self.log: list[tuple] = []
        self.before_edit = lambda item_id: None
        self.scan: dict = {"Key": "RefreshLibrary", "State": "Idle"}
        self.plugins: dict[str, dict] = {}
        self.lines: dict[str, list] = {}   # item id -> its subtitle lines

    def scanned(self, began: float | None = None, status: str = "Completed") -> None:
        """A scan of the whole library that began now (or then) has ended."""
        when = datetime.fromtimestamp(began or time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0Z")
        self.scan["LastExecutionResult"] = {"StartTimeUtc": when, "Status": status}

    @staticmethod
    def _person(name: str) -> dict:
        return {"Id": {"viewer": "a", "other": "b"}[name] * 32, "Name": name,
                "Policy": {"AllowedTags": [], "BlockedTags": ["spiders"], "IsDisabled": False},
                "Configuration": {"AudioLanguagePreference": "afr", "SubtitleLanguagePreference": "", "SubtitleMode": "Smart",
                                  "PlayDefaultAudioTrack": True, "RememberAudioSelections": True,
                                  "RememberSubtitleSelections": True, "HidePlayedInLatest": True}}

    def add(self, kind: str, title: str | None, *, series: str | None = None, versions: tuple = (), **extra) -> str:
        self.count += 1
        item_id = f"{self.count:032x}"
        path = f"/media/{title}" if title else None
        row = {"Id": item_id, "Type": kind, "Name": Path(title or "x").stem, "Path": path, "Tags": [], "LockedFields": [],
               "Overview": None, "LocationType": "FileSystem", **extra}
        if kind in ("Movie", "Episode"):
            row["MediaSources"] = [{"Id": item_id, "Path": path}, *versions]
        if series:
            row["SeriesId"] = series
        self.rows[item_id] = row
        return item_id

    def call(self, method, path, params=None, body=None):
        params = params or {}
        self.log.append((method, path, body))
        for m, part, status in self.fail:
            if m == method and part in path:
                raise JellyfinError(f"{method} {path}", status)
        first, _, rest = path.partition("/")
        if path == "Items":
            rows = list(self.rows.values())
            if "Ids" in params:
                rows = [r for r in rows if key(r["Id"]) in map(key, params["Ids"].split(","))]
            if "IncludeItemTypes" in params:
                rows = [r for r in rows if r["Type"] in params["IncludeItemTypes"].split(",")]
            if "Tags" in params:
                rows = [r for r in rows if params["Tags"] in r["Tags"]]
            if "ParentId" in params:
                box = self.rows.get(params["ParentId"], {})
                rows = [r for r in rows if r.get("SeriesId") == params["ParentId"] or r["Id"] in box.get("_children", [])]
            return {"Items": json.loads(json.dumps(rows)), "TotalRecordCount": len(rows)}
        if method == "POST" and first == "Items":
            self.before_edit(rest)
            row, old = self.rows[rest], set(self.rows[rest]["Tags"])
            row.update({k: body.get(k) for k in ("Name", "Overview")}, **{k: v for k, v in body.items()})
            if row["Type"] == "Series":
                for child in self.rows.values():
                    if child.get("SeriesId") == rest and "Tags" not in child["LockedFields"]:
                        child["Tags"] = [t for t in child["Tags"] if t not in old - set(body["Tags"])] + \
                            [t for t in body["Tags"] if t not in old and t not in child["Tags"]]
            return None
        if path == "Users":
            return json.loads(json.dumps(list(self.people.values())))
        if path.endswith("/Policy"):
            self.people[key(rest.split("/")[0])]["Policy"] = body
            return None
        if path == "Users/Configuration":
            self.people[key(params["userId"])]["Configuration"] = body
            return None
        if path == "Library/MediaFolders":
            return {"Items": []}
        if path in ("Library/Media/Updated", "Library/Refresh"):
            return None
        if path == "ScheduledTasks":
            return [{"Key": "Other"}, self.scan]
        if path == "System/Configuration":
            return {"LibraryMonitorDelay": 60}
        if path == "Sessions":
            return self.sessions
        if path == "Plugins":
            return [{"Id": p, "Status": "Active"} for p in self.plugins]
        if first == "Plugins":
            if method == "POST":
                self.plugins[rest.split("/")[0]] = body
                return None
            return json.loads(json.dumps(self.plugins[rest.split("/")[0]]))
        if first == "Videos":
            return {"TrackEvents": self.lines[rest.split("/")[0]]}
        if first == "UserItems":
            where = (key(params["userId"]), rest.split("/")[0])
            if method == "POST":
                self.data[where] = {**self.data.get(where, {}), **body}
            return self.data.get(where, {"PlayCount": 0, "Played": False, "PlaybackPositionTicks": 0, "IsFavorite": False})
        raise AssertionError((method, path))

    def asked(self, path: str) -> int:
        return sum(p == path for _, p, _ in self.log)

    def shows(self, item_id: str, person: str = "a") -> bool:
        """What the real server's tag rules make of it."""
        row = self.rows[item_id]
        tags = set(row["Tags"]) | set(self.rows.get(row.get("SeriesId") or "", {}).get("Tags", []))
        policy = self.people[person * 32]["Policy"]
        return (not policy["AllowedTags"] or bool(tags & set(policy["AllowedTags"]))) and not tags & set(policy["BlockedTags"])


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "library"
        for folder in ("movies", "series"):
            (self.root / folder).mkdir(parents=True)
        self.config = load_config(library_root=str(self.root), state_dir=str(self.tmp / "state"), jellyfin={
            "path_map": {"/media/movies": "movies", "/media/series": "series"}, "viewers": {"a" * 32: "launch"}})
        self.jf = FakeJellyfin()
        self.languages: dict[str, set[str]] = {}
        self.probes = 0

    def write(self, title: str, status: str | None = READY, languages: tuple = ("eng", "mis"), **extra) -> Path:
        path = self.root / title
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(4096))
        self.languages[title] = set(languages)
        if status:
            Store(self.config["state_dir"]).save(TitleRecord(
                title=title, kind="film" if title == FILM else "episode", status=status, version="v", duration=60,
                source=Fingerprint.of(path), output=Fingerprint.of(path), clean_codes=["mis"] if status == READY else [], **extra))
        return path

    def probe(self, path: Path) -> set[str]:
        self.probes += 1
        return self.languages[str(path.relative_to(self.root))]

    def releaser(self) -> Releaser:
        return Releaser(self.config, self.jf, self.probe)

    def reconcile(self, ok: bool = True) -> Releaser:
        releaser = self.releaser()
        self.changes = releaser.reconcile(dry_run=False)
        self.assertEqual(not releaser.last_problems, ok, releaser.last_problems)
        return releaser

    def releaser_problems(self) -> list[str]:
        return json.loads((self.tmp / "state/jellyfin/heartbeat.json").read_text())["problems"]

    def series(self, ready: tuple = (1, 2), unready: tuple = ()) -> str:
        self.show = self.jf.add("Series", SHOW)
        self.season = self.jf.add("Season", f"{SHOW}/Season 01", series=self.show)
        self.ep = {}
        for n in sorted((*ready, *unready)):
            self.write(episode(n), READY if n in ready else None)
            self.ep[n] = self.jf.add("Episode", episode(n), series=self.show, SeasonId=self.season)
        return self.show

    def marker(self, folder: str, destination: str, age: float = 0) -> Path:
        path = self.tmp / "state/imports" / f"{time.time_ns()}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"folder": f"/media/{folder}", "destination": f"/media/{destination}"}))
        os.utime(path, (time.time() - age,) * 2)
        return path


class ReadinessTest(Case):
    def ready(self, title: str) -> bool:
        readiness = Readiness(self.config, {"mis"}, self.probe)
        try:
            return readiness(title)
        finally:
            readiness.save()

    def test_status(self) -> None:
        for status, expected in ((READY, True), (NOTHING, True), (RELEASED, True), (HELD, False), ("processing", False),
                                 ("failed", False)):
            with self.subTest(status):
                self.write(FILM, status)
                self.assertIs(self.ready(FILM), expected)
        self.assertFalse(self.ready("movies/nowhere.mkv"))
        self.assertFalse(self.ready("../outside.mkv"))
        self.assertFalse(self.ready("/etc/passwd"))

    def test_the_clean_track_must_be_in_the_file(self) -> None:
        self.write(FILM, languages=("eng",))
        self.assertFalse(self.ready(FILM))
        self.write(FILM, NOTHING, languages=("eng",))
        self.assertTrue(self.ready(FILM))

    def test_every_level_in_use_must_be_there(self) -> None:
        self.write(FILM)
        self.assertFalse(Readiness(self.config, {"mis", "qaa"}, self.probe)(FILM))

    def test_cache(self) -> None:
        path = self.write(FILM)
        with mock.patch.object(Fingerprint, "of", wraps=Fingerprint.of) as read:
            for _ in range(3):
                self.assertTrue(self.ready(FILM))
            self.assertEqual((read.call_count, self.probes), (1, 1))
            # Same size and the same mtime, other contents: only ctime gives it away.
            before = os.stat(path)
            time.sleep(0.02)
            with open(path, "r+b") as fh:
                fh.write(os.urandom(4096))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = os.stat(path)
            self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns), (after.st_ino, after.st_size, after.st_mtime_ns))
            self.assertFalse(self.ready(FILM))

    def test_a_new_record_is_not_answered_from_the_cache(self) -> None:
        self.write(FILM)
        self.assertTrue(self.ready(FILM))
        store = Store(self.config["state_dir"])
        record = store.load(FILM)
        record.status, record.hold_reason = HELD, "x"
        store.save(record)
        self.assertFalse(self.ready(FILM))

    def test_damage_hides(self) -> None:
        self.write(FILM)
        self.assertTrue(self.ready(FILM))
        cache = self.tmp / "state/jellyfin/ready-cache.json"
        for text in ("", "[]", "{", '{"' + FILM + '": 1}'):
            cache.write_text(text)
            self.assertTrue(self.ready(FILM), text)        # looked at again
        next((self.tmp / "state/records").glob("*.json")).write_text('{"title":')
        self.assertFalse(self.ready(FILM))
        self.write(FILM)
        with mock.patch.object(self, "probe", side_effect=OSError):
            self.assertFalse(Readiness(self.config, {"mis"}, self.probe)(FILM))

    def test_path_map(self) -> None:
        paths = PathMap({"/media/movies": "movies", "/media": "all", "/other": ""})
        self.assertEqual(paths.title("/media/movies/a/b.mkv"), "movies/a/b.mkv")
        self.assertEqual(paths.title("/media/x.mkv"), "all/x.mkv")
        self.assertEqual(paths.title("/other/x.mkv"), "x.mkv")
        self.assertIsNone(paths.title("/media/movies/../../etc/x"))
        self.assertIsNone(paths.title("/mediafake/x"))
        self.assertIsNone(paths.title(None))
        self.assertEqual(paths.path("movies/a.mkv"), "/media/movies/a.mkv")


class ReconcileTest(Case):
    def test_tags(self) -> None:
        self.series(ready=(1, 2), unready=(3,))
        self.write(FILM)
        film = self.jf.add("Movie", FILM, Tags=["vegetable"])
        other = self.jf.add("Movie", "movies/Library/No (2002)/No (2002).mkv", Tags=[R])
        self.reconcile()
        rows = self.jf.rows
        self.assertEqual([rows[self.ep[n]]["Tags"] for n in (1, 2, 3)], [[R], [R], [B]])
        self.assertEqual({tuple(rows[i]["LockedFields"]) for i in (*self.ep.values(), self.season)}, {("Tags",)})
        self.assertEqual((rows[self.show]["Tags"], rows[self.show]["LockedFields"]), ([R], []))
        self.assertEqual(rows[self.season]["Tags"], [])
        self.assertEqual((rows[film]["Tags"], rows[film]["LockedFields"]), (["vegetable", R], []))
        self.assertEqual(rows[other]["Tags"], [])
        self.assertEqual([self.jf.shows(self.ep[n]) for n in (1, 2, 3)], [True, True, False])
        self.reconcile()
        self.assertEqual(self.changes, [])                  # settled

    def test_a_season_without_a_ready_episode_is_hidden(self) -> None:
        self.series(ready=(1,))
        title = f"{SHOW}/Season 02/Garden Tales - S02E01.mkv"
        self.write(title, None)
        second = self.jf.add("Season", f"{SHOW}/Season 02", series=self.show)
        self.jf.add("Episode", title, series=self.show, SeasonId=second)
        self.reconcile()
        self.assertEqual([self.jf.shows(s) for s in (self.show, self.season, second)], [True, True, False])
        self.reconcile()
        self.assertEqual(self.changes, [])
        self.write(title)                                   # now it's finished
        self.reconcile()
        self.assertTrue(self.jf.shows(second))
        self.assertEqual(self.jf.rows[second]["Tags"], [])
        self.write(title, None)                             # replaced by another file
        self.reconcile()
        self.assertFalse(self.jf.shows(second))

    def test_uninstall(self) -> None:
        """Everything is as it was, and a lock that the owner made is still there."""
        self.series(ready=(1, 2), unready=(3,))
        words = [WordRecord("w1", 1, 2, "strong", "both", "banana", "remove", "x", cut_start=1, cut_end=2)]
        self.write(FILM, very_sweary=True, words=words)
        film = self.jf.add("Movie", FILM, Tags=["vegetable"], Overview="A quiet film.")
        shelf = self.jf.add("BoxSet", None, _children=[film])
        music = self.jf.add("MusicAlbum", None, Path="/media/music/x", Tags=[R])
        self.jf.rows[self.ep[1]].update(LockedFields=["Name", "Tags"], Tags=["mine"])
        self.jf.rows[self.ep[2]]["LockedFields"] = ["Name"]
        before = json.loads(json.dumps(self.jf.rows))
        self.reconcile()
        self.jf.rows[shelf]["Tags"] = [R]                   # as Kino does
        self.reconcile()
        with self.assertRaisesRegex(ValueError, "still on for viewer"):
            self.releaser().uninstall(dry_run=False)
        self.releaser().viewers.remove("viewer", dry_run=False)
        during = json.loads(json.dumps(self.jf.rows))
        self.assertGreater(len(self.releaser().uninstall()), 5)
        self.assertEqual(self.jf.rows, during)              # a dry run
        releaser = self.releaser()
        lines = releaser.uninstall(dry_run=False)
        self.assertEqual((self.jf.rows, releaser.last_problems), (before, []))
        self.assertIn("/media/music/x keeps its tag", " ".join(lines))
        self.assertIn("reconcile last ran", lines[-1])
        self.assertEqual(json.loads((self.tmp / "state/jellyfin/locks.json").read_text()), [])
        self.reconcile()                                    # and it can be switched on again
        self.assertEqual(self.jf.rows[self.ep[3]]["Tags"], [B])

    def test_uninstall_after_an_edit_failed(self) -> None:
        self.series()
        before = json.loads(json.dumps(self.jf.rows))
        self.reconcile()
        self.releaser().viewers.remove("viewer", dry_run=False)
        self.jf.fail = [("POST", f"Items/{self.ep[1]}", 500)]
        releaser = self.releaser()
        releaser.uninstall(dry_run=False)
        self.assertIn("Items/", releaser.last_problems[0])
        self.assertEqual(json.loads((self.tmp / "state/jellyfin/locks.json").read_text()), [self.ep[1]])
        self.jf.fail = []
        self.releaser().uninstall(dry_run=False)
        self.assertEqual(self.jf.rows, before)

    def test_the_list_of_locks_is_damaged(self) -> None:
        """That hides nothing. The locks made until then stay, because they could be the owner's."""
        self.series(ready=(1,))
        self.reconcile()
        path = self.tmp / "state/jellyfin/locks.json"
        path.write_text("[")
        self.write(episode(2))
        self.ep[2] = self.jf.add("Episode", episode(2), series=self.show)
        releaser = self.reconcile(ok=False)
        self.assertIn("can't be read", releaser.last_problems[0])
        self.assertTrue(self.jf.shows(self.ep[1]))
        self.reconcile()
        self.releaser().viewers.remove("viewer", dry_run=False)
        self.releaser().uninstall(dry_run=False)
        self.assertEqual([(self.jf.rows[self.ep[n]]["Tags"], self.jf.rows[self.ep[n]]["LockedFields"]) for n in (1, 2)],
                         [([], ["Tags"]), ([], [])])

    def test_dry_run_changes_nothing(self) -> None:
        self.series(unready=(3,))
        marker = self.marker(SHOW, episode(9), age=99999)
        before = json.dumps([self.jf.rows, self.jf.people])
        lines = self.releaser().reconcile()
        self.assertGreater(len(lines), 3)
        self.assertEqual(json.dumps([self.jf.rows, self.jf.people]), before)
        self.assertEqual([c for c in self.jf.log if c[0] != "GET"], [])
        self.assertTrue(marker.exists())
        self.assertFalse((self.tmp / "state/jellyfin/heartbeat.json").exists())

    def test_hiding_comes_first(self) -> None:
        self.series(ready=(1,), unready=(2,))
        self.reconcile()
        edits = [p.split("/")[1] for m, p, _ in self.jf.log if m == "POST" and p.startswith("Items/")]
        self.assertLess(edits.index(self.ep[2]), edits.index(self.ep[1]))
        self.assertEqual(edits[-1], self.show)

    def test_a_file_changed_between_passes(self) -> None:
        self.series()
        self.reconcile()
        self.write(episode(2), None)                        # a same-name upgrade; the old record stays behind
        self.reconcile()
        self.assertEqual([self.jf.shows(self.ep[n]) for n in (1, 2)], [True, False])

    def test_a_file_changed_during_the_pass(self) -> None:
        self.write(FILM)
        film = self.jf.add("Movie", FILM)
        self.jf.before_edit = lambda item: self.write(FILM, None) if item == film and R not in self.jf.rows[film]["Tags"] else None
        self.reconcile()
        self.assertFalse(self.jf.shows(film))

    def test_a_series_without_a_ready_episode_stays_hidden(self) -> None:
        self.series(ready=(), unready=(1,))
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [])

    def test_unscanned_file_hides_its_series_until_scanned(self) -> None:
        self.series()
        self.reconcile()
        self.write(episode(3), None)
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [])
        self.assertTrue(self.jf.shows(self.ep[1]))          # its own tag
        asked = [b for m, p, b in self.jf.log if p == "Library/Media/Updated"]
        self.assertEqual(asked, [{"Updates": [{"Path": f"/media/{episode(3)}", "UpdateType": "Created"}]}])
        self.reconcile()
        self.assertEqual(self.jf.asked("Library/Media/Updated"), 1)     # not on every pass: that restarts its delay
        self.ep[3] = self.jf.add("Episode", episode(3), series=self.show)
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [R])
        self.assertFalse(self.jf.shows(self.ep[3]))

    def later(self, minutes: float):
        return mock.patch("jellyfin.releaser.time.time", return_value=time.time() + minutes * 60)

    def test_a_lost_notification(self) -> None:
        """The series stays hidden for as long as it takes, and Jellyfin is asked again."""
        self.series()
        self.write(episode(3), None)
        for minutes, updates, scans in ((0, 1, 0), (1, 1, 0), (2, 2, 0), (3, 2, 0), (4.1, 3, 0), (31, 4, 1), (32, 4, 1),
                                        (600, 5, 2)):
            with self.subTest(minutes), self.later(minutes):
                self.reconcile(ok=scans < 2)
                self.assertEqual(self.jf.rows[self.show]["Tags"], [])
                self.assertEqual((self.jf.asked("Library/Media/Updated"), self.jf.asked("Library/Refresh")), (updates, scans))
        self.ep[3] = self.jf.add("Episode", episode(3), series=self.show)   # a scan at last
        self.assertFalse(self.jf.shows(self.ep[3]))
        with self.later(601):
            self.reconcile()
        self.assertEqual((self.jf.rows[self.show]["Tags"], self.jf.shows(self.ep[3])), ([R], False))

    def test_scans_that_never_complete_are_reported(self) -> None:
        self.series()
        self.write(episode(3), None)
        for minutes, ok, scans in ((0, True, 0), (31, True, 1), (40, True, 1), (62, False, 2), (63, False, 2), (93, False, 3)):
            with self.subTest(minutes), self.later(minutes):
                self.jf.scanned(time.time(), "Failed")
                self.reconcile(ok)
                self.assertEqual(self.jf.asked("Library/Refresh"), scans)
        self.assertIn("don't complete", self.releaser_problems()[0])
        self.jf.scan["State"] = "Running"                   # or one that hangs: no use asking for another
        with self.later(124):
            self.reconcile(ok=False)
        self.assertEqual(self.jf.asked("Library/Refresh"), 3)
        self.jf.scanned(time.time() + 125 * 60)
        with self.later(126):
            self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [R])

    def test_a_file_jellyfin_never_lists(self) -> None:
        """A sample or an extra counts until a complete scan, begun after we first saw it, has passed over it."""
        self.series()
        self.write(f"{SHOW}/Season 01/sample.mkv", None)
        self.jf.scanned(time.time() - 60)
        self.reconcile()
        self.jf.scanned(status="Cancelled")
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [])
        self.jf.scanned()
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [R])
        self.jf.scanned(status="Aborted")                   # doesn't undo that
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [R])

    def test_an_unscanned_file_that_is_ready_holds_nothing_back(self) -> None:
        self.series()
        self.write(episode(3))
        self.reconcile()
        self.assertEqual((self.jf.rows[self.show]["Tags"], self.jf.asked("Library/Media/Updated")), ([R], 1))

    def test_second_version_of_a_film(self) -> None:
        self.write(FILM)
        second = FILM.replace(").mkv", ") - 4K.mkv")
        film = self.jf.add("Movie", FILM)
        self.reconcile()
        self.assertTrue(self.jf.shows(film))
        self.write(second, None)
        self.reconcile()                                    # on disk, not scanned
        self.assertFalse(self.jf.shows(film))
        self.jf.rows[film]["MediaSources"].append({"Id": "f" * 32, "Path": f"/media/{second}"})
        self.reconcile()                                    # scanned, not ready
        self.assertFalse(self.jf.shows(film))
        self.write(second)
        self.reconcile()
        self.assertTrue(self.jf.shows(film))

    def test_a_film_in_parts_stays_hidden(self) -> None:
        self.write(FILM)                                    # the other part isn't in the record
        film = self.jf.add("Movie", FILM, PartCount=2)
        self.reconcile()
        self.assertFalse(self.jf.shows(film))

    def test_unmapped_paths_and_stray_tags(self) -> None:
        film = self.jf.add("Movie", None, Path="/elsewhere/x.mkv", Tags=[R])
        folder = self.jf.add("Folder", "movies/Library", Tags=[R])
        music = self.jf.add("MusicAlbum", None, Path="/media/music/x", Tags=[R])
        self.reconcile()
        self.assertEqual([self.jf.rows[i]["Tags"] for i in (film, folder, music)], [[], [], [R]])

    def test_collections(self) -> None:
        self.write(FILM)
        film, unready = self.jf.add("Movie", FILM), self.jf.add("Movie", "movies/Library/No/No.mkv")
        good = self.jf.add("BoxSet", None, Tags=[R], _children=[film, unready])
        bad = self.jf.add("BoxSet", None, Tags=[R], _children=[unready])
        plain = self.jf.add("BoxSet", None, _children=[film])
        self.reconcile()
        self.assertEqual([self.jf.rows[i]["Tags"] for i in (good, bad, plain)], [[R], [], []])

    # ---------- imports ----------

    def test_an_import_under_way_is_left_alone(self) -> None:
        self.series()
        self.reconcile()
        marker = self.marker(SHOW, episode(3))
        for _ in range(2):
            self.reconcile()
            self.assertEqual(self.jf.rows[self.show]["Tags"], [])
            self.assertTrue(marker.exists() and self.jf.shows(self.ep[1]))
        self.write(episode(3), None)                        # it lands, and Jellyfin scans it
        self.reconcile()
        self.assertTrue(marker.exists())
        self.ep[3] = self.jf.add("Episode", episode(3), series=self.show)
        self.reconcile()
        self.assertFalse(marker.exists())
        self.assertEqual((self.jf.rows[self.show]["Tags"], self.jf.shows(self.ep[3])), ([R], False))

    def test_the_series_in_a_marker_is_hidden_before_anything_else(self) -> None:
        self.series()
        self.reconcile()
        self.marker(SHOW, episode(1))
        self.write(episode(1), None)
        self.jf.log.clear()
        self.reconcile()
        posts = [(p, b) for m, p, b in self.jf.log if m == "POST"]
        self.assertEqual({posts[0][0], posts[1][0]}, {f"Items/{self.show}", f"Items/{self.ep[1]}"})
        self.assertFalse(self.jf.shows(self.ep[1]))

    def test_stale_and_damaged_markers(self) -> None:
        self.series()
        stale = self.marker(SHOW, episode(3), age=31 * 60)
        future = self.marker(SHOW, episode(4), age=-3600)
        bad = self.marker(SHOW, episode(5), age=31 * 60)
        bad.write_text("{")
        os.utime(bad, (time.time() - 31 * 60,) * 2)
        fresh_bad = self.marker(SHOW, episode(5))
        fresh_bad.write_text('["x"]')
        self.reconcile(ok=False)
        self.assertEqual([p.exists() for p in (stale, future, bad, fresh_bad)], [False, False, False, True])
        self.assertEqual(self.jf.rows[self.show]["Tags"], [])       # it could be about any series
        self.assertTrue(self.jf.shows(self.ep[1]))
        os.utime(fresh_bad, (time.time() - 31 * 60,) * 2)
        self.reconcile(ok=False)
        self.assertFalse(fresh_bad.exists())
        self.assertEqual(self.jf.rows[self.show]["Tags"], [R])

    def test_an_unreadable_marker_hides_a_series_that_is_on_show(self) -> None:
        self.series()
        self.reconcile()
        self.marker(SHOW, episode(3)).write_text("{")
        self.reconcile(ok=False)
        self.assertEqual((self.jf.rows[self.show]["Tags"], self.jf.shows(self.ep[1])), ([], True))
        self.assertEqual(len(self.releaser_problems()), 1)

    def test_an_import_that_starts_while_the_series_gets_its_tag(self) -> None:
        self.series()
        self.jf.before_edit = lambda item: item == self.show and not list((self.tmp / "state").glob("imports/*")) \
            and self.marker(SHOW, episode(3))
        self.reconcile()
        self.assertEqual(self.jf.rows[self.show]["Tags"], [])

    # ---------- failing closed ----------

    def test_one_that_cannot_be_hidden_hides_everything(self) -> None:
        self.series()
        self.reconcile()
        self.write(episode(2), None)
        self.jf.fail = [("POST", f"Items/{self.ep[2]}", 500)]
        self.reconcile(ok=False)
        self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [False, False])
        self.jf.fail = []
        self.reconcile()
        self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [True, False])
        self.assertEqual(self.jf.people["a" * 32]["Policy"]["BlockedTags"], ["spiders", B])

    def test_hiding_everything_also_closes_an_open_account(self) -> None:
        """An empty AllowedTags shows everything that isn't blocked, so blocking the ready tag alone isn't enough."""
        self.series(unready=(3,))
        film = self.jf.add("Movie", FILM)                   # unready, and without any tag
        self.jf.people["a" * 32]["Policy"]["AllowedTags"] = ["pets"]
        self.jf.fail = [("POST", f"Items/{self.ep[3]}", 500)]
        for _ in range(2):                                  # a viewer from the config, who never had a good pass
            self.reconcile(ok=False)
            self.assertEqual([self.jf.shows(i) for i in self.jf.rows], [False] * len(self.jf.rows))
        self.jf.people["a" * 32]["Policy"]["AllowedTags"] = []      # cleared in the dashboard
        self.assertTrue(self.jf.shows(film))
        self.reconcile(ok=False)
        self.assertFalse(self.jf.shows(film))
        self.releaser().viewers.remove("viewer", dry_run=False)     # and what they had was saved first
        policy = self.jf.people["a" * 32]["Policy"]
        self.assertEqual((policy["AllowedTags"], policy["BlockedTags"]), (["pets"], ["spiders"]))

    def test_our_tags_are_never_given_back(self) -> None:
        """Neither saved while everything is hidden, nor restored from a file that already has them."""
        person = self.jf.people["b" * 32]["Policy"]
        person.update(AllowedTags=[R, "pets"], BlockedTags=[R, B, "spiders"])
        viewers = self.releaser().viewers
        viewers.set("other", "launch", dry_run=False)
        path = self.tmp / "state/jellyfin/viewers" / f"{'b' * 32}.json"
        saved = json.loads(path.read_text())
        self.assertEqual((saved["before"]["AllowedTags"], saved["before"]["BlockedTags"]), (["pets"], ["spiders"]))
        saved["before"].update(AllowedTags=[R], BlockedTags=[R, "spiders"])
        path.write_text(json.dumps(saved))
        viewers.remove("other", dry_run=False)
        policy = self.jf.people["b" * 32]["Policy"]
        self.assertEqual((policy["AllowedTags"], policy["BlockedTags"]), ([], ["spiders"]))

    def test_one_person_who_cannot_be_changed_does_not_spare_the_rest(self) -> None:
        self.config["jellyfin"]["viewers"]["b" * 32] = "launch"
        self.series()
        self.reconcile()
        self.write(episode(2), None)
        self.jf.fail = [("POST", f"Items/{self.ep[2]}", 500), ("POST", "a" * 32 + "/Policy", 500)]
        self.reconcile(ok=False)
        self.assertEqual([self.jf.shows(self.ep[2], p) for p in "ab"], [True, False])
        self.assertTrue(any("viewer" in p for p in self.releaser_problems()))

    def test_any_stopped_pass_hides_everything(self) -> None:
        self.series()
        self.reconcile()
        real = self.jf.call
        for error in (JellyfinError("GET Items: timed out"), JellyfinError("GET Items: HTTP 500", 500), AttributeError("x")):
            with self.subTest(repr(error)):
                self.write(episode(2), None)

                def call(method, path, params=None, body=None):
                    if path == "Items" and "BoxSet" in (params or {}).get("IncludeItemTypes", ""):
                        raise error
                    return real(method, path, params, body)
                with mock.patch.object(self.jf, "call", call):
                    self.reconcile(ok=False)
                self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [False, False])
                self.write(episode(2))
                self.reconcile()
                self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [True, True])

    def test_the_first_edit_without_an_answer_ends_the_pass(self) -> None:
        self.series(ready=(1, 2, 3, 4))
        self.reconcile()
        for n in (2, 3, 4):
            self.write(episode(n), None)
        for method, status, tries in (("POST", None, 1), ("POST", 500, 4)):   # three episodes and the series
            with self.subTest(status):
                self.jf.fail = [(method, "Items/", status)]
                self.jf.log.clear()
                self.reconcile(ok=False)
                self.assertEqual(sum(m == "POST" and p.startswith("Items/") for m, p, _ in self.jf.log), tries)
                self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [False] * 4)
        self.assertIn("S01E", " ".join(self.releaser_problems()))

    def test_waiting_for_the_lock_ends(self) -> None:
        self.write(FILM)
        with self.releaser().alone(), mock.patch("jellyfin.releaser.LOCK_SECONDS", 0.2):
            with self.assertRaises(TimeoutError):
                self.releaser().reconcile(dry_run=False)
            with self.assertRaises(TimeoutError):
                self.releaser().copy_history("a.avi", "a.mkv", dry_run=False)
        self.reconcile()

    def test_housekeeping_troubles_hide_nothing(self) -> None:
        self.series()
        self.reconcile()
        history = self.tmp / "state/jellyfin/history"
        history.mkdir()
        (history / "x.json").write_text("{")
        for _ in range(2):
            self.reconcile(ok=False)                        # reported every time, until someone looks
            self.assertTrue(self.jf.shows(self.ep[1]))
        (history / "x.json").write_text('{"old": 1}')
        self.reconcile(ok=False)
        self.assertTrue(self.jf.shows(self.ep[1]))
        (history / "x.json").unlink()
        marker = self.marker(SHOW, episode(3), age=31 * 60)
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            self.reconcile(ok=False)
        self.assertTrue(marker.exists() and self.jf.shows(self.ep[1]))
        self.reconcile()
        self.write(episode(4), None)                        # Jellyfin can't be told about this one
        self.jf.fail = [("POST", "Library/Media/Updated", 500)]
        self.reconcile(ok=False)
        self.assertEqual((self.jf.rows[self.show]["Tags"], self.jf.shows(self.ep[1])), ([], True))

    # ---------- a planned stop ----------

    def test_hide(self) -> None:
        self.series()
        self.reconcile()
        viewers = self.releaser().viewers
        viewers.hide(5)                                     # a dry run
        self.assertTrue(self.jf.shows(self.ep[1]))
        self.assertEqual(viewers.hide(5, dry_run=False)[1], [])
        self.assertFalse(self.jf.shows(self.ep[1]))
        self.write(episode(2), None)
        self.reconcile()                                    # the timer's pass before the stop leaves it closed
        self.assertFalse(self.jf.shows(self.ep[1]))
        with mock.patch("jellyfin.viewers.time.time", return_value=time.time() + 301):
            self.jf.fail = [("POST", f"Items/{self.ep[1]}", 500), ("GET", "Items", None)]
            self.reconcile(ok=False)
            self.assertFalse(self.jf.shows(self.ep[1]))     # only a good pass opens it
            self.jf.fail = []
            self.reconcile()
        self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [True, False])

    def test_hide_says_so_when_it_fails(self) -> None:
        self.jf.fail = [("POST", "Policy", 500)]
        self.assertTrue(self.releaser().viewers.hide(5, dry_run=False)[1])

    def test_an_unreadable_library_hides_everything(self) -> None:
        self.series()
        self.reconcile()
        (self.root / "series").rename(self.root / "gone")   # the drive dropped off
        self.reconcile(ok=False)
        self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [False, False])

    def test_jellyfin_down(self) -> None:
        self.reconcile()
        beat = self.tmp / "state/jellyfin/heartbeat.json"
        good = json.loads(beat.read_text())
        self.assertEqual(good["problems"], [])
        self.jf.fail = [("GET", "", None), ("POST", "", None)]
        beat.write_text(json.dumps({**good, "last_ok": "2026-01-01T00:00:00+00:00"}))
        self.reconcile(ok=False)
        now = json.loads(beat.read_text())
        self.assertEqual(now["last_ok"], "2026-01-01T00:00:00+00:00")
        self.assertTrue(now["problems"])

    # ---------- the warning line ----------

    def test_warning_line(self) -> None:
        words = [WordRecord(f"w{i}", i, i + 1, "strong", "both", "banana", "remove", "x", cut_start=i, cut_end=i + 1)
                 for i in range(3)]
        self.write(FILM, very_sweary=True, words=words)
        film = self.jf.add("Movie", FILM, Overview="A quiet film.\n\nTwo parts.")
        line = "Clean version: heavily edited, about 3 gaps a minute."
        for _ in range(2):
            self.reconcile()
            self.assertEqual(self.jf.rows[film]["Overview"], f"{line}\n\nA quiet film.\n\nTwo parts.")
        self.jf.rows[film]["Overview"] = None               # a refresh found no description
        self.reconcile()
        self.assertEqual(self.jf.rows[film]["Overview"], line)
        self.jf.rows[film]["Overview"] = "Clean version: heavily edited, about 9 gaps a minute.\n\nA quiet film."
        self.write(FILM)                                    # redone, and no longer very sweary
        self.reconcile()
        self.assertEqual(self.jf.rows[film]["Overview"], "A quiet film.")

    # ---------- viewers ----------

    def test_viewers_from_the_config(self) -> None:
        old = json.loads(json.dumps(self.jf.people["a" * 32]))
        releaser = self.reconcile()
        now = self.jf.people["a" * 32]
        self.assertEqual(now["Policy"], {"AllowedTags": [R], "BlockedTags": ["spiders", B], "IsDisabled": False})
        self.assertEqual(now["Configuration"]["AudioLanguagePreference"], "mis")
        self.assertEqual(self.jf.people["b" * 32]["Policy"]["AllowedTags"], [])
        releaser.viewers.remove("viewer", dry_run=False)
        self.assertEqual(self.jf.people["a" * 32], old)
        self.reconcile()                                    # stays off, although the config still names them
        self.assertEqual(self.jf.people["a" * 32], old)
        self.assertEqual(self.releaser().viewers.levels(), {})

    def test_changing_a_level_keeps_the_first_settings(self) -> None:
        self.config["levels"]["more"] = {"code": "qaa", "groups": ["strong"]}
        old = json.loads(json.dumps(self.jf.people["b" * 32]))
        viewers = self.releaser().viewers
        viewers.set("other", "launch", dry_run=False)
        viewers.set("other", "more", dry_run=False)
        viewers.set("other", "more", dry_run=False)
        self.assertEqual(self.jf.people["b" * 32]["Configuration"]["AudioLanguagePreference"], "qaa")
        self.assertEqual(self.releaser().ready.codes, ["mis", "qaa"])
        viewers.remove("other", dry_run=False)
        self.assertEqual(self.jf.people["b" * 32], old)
        with self.assertRaises(ValueError):
            viewers.set("other", "nonsense")
        with self.assertRaises(JellyfinError):
            viewers.set("nobody", "launch")

    def test_a_new_level_hides_everything_until_a_pass(self) -> None:
        self.config["levels"]["more"] = {"code": "qaa", "groups": ["strong"]}
        self.write(FILM)
        film = self.jf.add("Movie", FILM)
        releaser = self.reconcile()                         # the film has only the first level's track
        waited = self.releaser()                            # a pass that was about to start
        releaser.viewers.set("other", "more", dry_run=False)
        self.assertEqual([self.jf.shows(film, p) for p in "ab"], [True, False])
        waited.reconcile(dry_run=False)
        self.assertEqual([self.jf.shows(film, p) for p in "ab"], [False, False])
        self.write(FILM, languages=("eng", "mis", "qaa"))
        store = Store(self.config["state_dir"])
        record = store.load(FILM)
        record.clean_codes = ["mis", "qaa"]
        store.save(record)
        self.reconcile()
        self.assertEqual([self.jf.shows(film, p) for p in "ab"], [True, True])
        releaser.viewers.set("other", "more", dry_run=False)        # nothing new: stays open
        self.assertTrue(self.jf.shows(film, "b"))

    def person(self) -> Path:
        return self.tmp / "state/jellyfin/viewers" / f"{'a' * 32}.json"

    def test_a_level_the_config_no_longer_has(self) -> None:
        """Closed for that person, reported, and the pass does the rest of its work."""
        old = json.loads(json.dumps(self.jf.people["a" * 32]))
        self.series()
        self.config["jellyfin"]["viewers"]["b" * 32] = "launch"
        launch = self.config["levels"]["launch"]
        for how in ("set by the command", "from the config"):
            with self.subTest(how):
                self.config["levels"]["gone"] = {**launch}
                if how == "from the config":
                    self.config["jellyfin"]["viewers"]["a" * 32] = "gone"
                else:
                    self.releaser().viewers.set("viewer", "gone", dry_run=False)
                self.write(episode(2))
                self.reconcile()
                self.assertEqual([self.jf.shows(self.ep[2], p) for p in "ab"], [True, True])
                del self.config["levels"]["gone"]
                self.write(episode(2), None)
                self.reconcile(ok=False)
                self.assertIn("no level 'gone'", self.releaser_problems()[0])
                self.assertEqual([[self.jf.shows(self.ep[n], p) for n in (1, 2)] for p in "ab"], [[False, False], [True, False]])
                self.assertEqual(self.releaser().viewers.hide(0, dry_run=False)[1], [])
                self.assertFalse(self.jf.shows(self.ep[1], "b"))
                self.releaser().viewers.remove("viewer", dry_run=False)
                self.assertEqual(self.jf.people["a" * 32], old)
                self.reconcile()
                self.person().unlink()

    def test_a_damaged_viewer_file(self) -> None:
        self.series()
        self.reconcile()
        for text in ("", "{", "[]", '{"level": 3}', '{"level": "launch", "before": {}}', '{"level": "launch", "before": 1}',
                     '{"last": ["launch"]}', "\0", '{"name": "viewer"}'):
            with self.subTest(text):
                self.write(episode(2), None)
                self.person().write_text(text)
                self.reconcile(ok=False)
                self.assertEqual([self.jf.shows(i) for i in self.ep.values()], [False, False])
                self.assertEqual(self.jf.rows[self.ep[2]]["Tags"], [B])         # the pass did its work
                self.assertEqual(self.person().read_text(), text)               # left for the owner to see
                self.assertEqual(self.releaser().viewers.hide(0, dry_run=False)[1], [])
                self.releaser().viewers.remove("viewer", dry_run=False)
                policy = self.jf.people["a" * 32]["Policy"]
                self.assertEqual((policy["AllowedTags"], policy["BlockedTags"]), ([], ["spiders"]))
                self.assertEqual(self.jf.people["a" * 32]["Configuration"]["AudioLanguagePreference"], "")
                self.reconcile()
                self.person().write_text(text)
                self.releaser().viewers.set("viewer", "launch", dry_run=False)  # the other way out
                self.reconcile()
                self.assertTrue(self.jf.shows(self.ep[1]))

    def test_a_viewer_taken_out_of_the_config(self) -> None:
        """Their limits stay, so their level still counts: the files they see must have their track."""
        self.config["levels"]["more"] = {"code": "qaa", "groups": ["strong"]}
        old = json.loads(json.dumps(self.jf.people["a" * 32]))
        self.write(FILM)
        film = self.jf.add("Movie", FILM)
        self.config["jellyfin"]["viewers"] = {"a" * 32: "more", "b" * 32: "launch"}
        self.reconcile()
        del self.config["jellyfin"]["viewers"]["a" * 32]
        self.reconcile(ok=False)
        self.assertIn("viewer is no longer in the config", self.releaser_problems()[0])
        self.assertEqual([self.jf.shows(film, p) for p in "ab"], [False, False])
        self.releaser().viewers.remove("viewer", dry_run=False)
        self.assertEqual(self.jf.people["a" * 32], old)
        self.reconcile()
        self.assertTrue(self.jf.shows(film, "b"))

    def test_the_config_can_still_change_a_level(self) -> None:
        self.config["levels"]["more"] = {"code": "qaa", "groups": ["strong"]}
        self.reconcile()
        self.config["jellyfin"]["viewers"]["a" * 32] = "more"
        self.reconcile()
        self.assertEqual(self.jf.people["a" * 32]["Configuration"]["AudioLanguagePreference"], "qaa")

    # ---------- for the job and the owner ----------

    def test_playing(self) -> None:
        self.write(FILM)
        film = self.jf.add("Movie", FILM)
        releaser = self.releaser()
        self.assertFalse(releaser.playing(FILM))
        self.jf.sessions = [{"UserId": "a" * 32}, {"NowPlayingItem": {"Id": film}, "PlayState": {"MediaSourceId": film}}]
        self.assertTrue(releaser.playing(FILM))
        self.assertFalse(releaser.playing(episode(1)))
        self.jf.sessions = [{"NowPlayingItem": {"Id": "e" * 32}}]
        with self.assertRaises(JellyfinError):              # something is playing, and we can't tell what
            releaser.playing(FILM)
        self.jf.fail = [("GET", "Sessions", None)]
        with self.assertRaises(JellyfinError):
            releaser.playing(FILM)

    def test_history_waits_for_the_new_item(self) -> None:
        self.series()
        old = self.jf.add("Episode", episode(5, "avi"), series=self.show)
        self.jf.data[("b" * 32, old)] = {"Played": True, "PlayCount": 2, "LastPlayedDate": "2026-01-01T00:00:00.0000000Z",
                                         "PlaybackPositionTicks": 7, "IsFavorite": True, "Key": "k"}
        releaser = self.releaser()
        releaser.copy_history(episode(5, "avi"), episode(5))        # a dry run leaves nothing behind
        self.assertFalse((self.tmp / "state/jellyfin/history").exists())
        with self.assertRaises(JellyfinError):                      # not copied yet
            releaser.copy_history(episode(5, "avi"), episode(5), dry_run=False)
        del self.jf.rows[old]                                       # Jellyfin's next scan
        with self.assertRaises(JellyfinError):                      # asking again doesn't forget what was read
            releaser.copy_history(episode(5, "avi"), episode(5), dry_run=False)
        self.write(episode(5))
        new = self.jf.add("Episode", episode(5), series=self.show)
        self.reconcile()
        self.assertEqual(self.jf.data[("b" * 32, new)], {"Played": True, "PlayCount": 2, "PlaybackPositionTicks": 7,
                                                        "LastPlayedDate": "2026-01-01T00:00:00.0000000Z", "IsFavorite": True})
        self.assertEqual(list((self.tmp / "state/jellyfin/history").iterdir()), [])
        self.releaser().copy_history(episode(5, "avi"), episode(5), dry_run=False)      # done: no longer raises
        self.assertEqual(self.jf.data[("b" * 32, new)]["PlayCount"], 2)

    def test_history_with_the_job(self) -> None:
        """The job keeps asking until the copy happened, or was given up; then it lets go of the old record."""
        self.series()
        old = self.jf.add("Episode", episode(5, "avi"), series=self.show)
        self.jf.data[("b" * 32, old)] = {"Played": True, "PlayCount": 2}
        store = Store(self.config["state_dir"])
        self.write(episode(5, "avi"))
        self.write(episode(5), previous_title=episode(5, "avi"), history_pending=True)
        finish = lambda: len(finish_conversions(self.config, store, self.releaser()))
        self.assertEqual(finish(), 1)
        del self.jf.rows[old]
        with mock.patch("jellyfin.history.time.time", return_value=time.time() + 15 * 86400):
            self.reconcile(ok=False)                                # 14 days without the new item: said once
            self.assertIn("given up", self.releaser_problems()[0])
            self.reconcile()
            self.assertTrue(store.load(episode(5)).history_pending)
            self.assertEqual(finish(), 0)
        self.assertFalse(store.load(episode(5)).history_pending)
        self.assertEqual(finish(), 0)
        [kept] = (self.tmp / "state/jellyfin/history").iterdir()    # what was read isn't thrown away
        self.assertEqual(json.loads(kept.read_text())["left"], {"b" * 32: {"Played": True, "PlayCount": 2}})

    def test_damaged_history_is_set_aside_when_the_job_asks_again(self) -> None:
        with self.assertRaises(JellyfinError):
            self.releaser().copy_history(episode(5, "avi"), episode(5), dry_run=False)
        [path] = (self.tmp / "state/jellyfin/history").iterdir()
        path.write_text("{")
        self.write(episode(5))
        self.jf.add("Episode", episode(5))
        self.releaser().copy_history(episode(5, "avi"), episode(5), dry_run=False)
        self.assertEqual([p.suffix for p in path.parent.iterdir()], [".damaged"])

    def test_history_survives_jellyfin_being_down(self) -> None:
        self.jf.fail = [("GET", "", None)]
        with self.assertRaises(JellyfinError):
            self.releaser().copy_history(episode(5, "avi"), episode(5), dry_run=False)
        self.assertEqual(len(list((self.tmp / "state/jellyfin/history").iterdir())), 1)

    def test_release(self) -> None:
        self.write(FILM, HELD, hold_reason="burned-in subtitles")
        releaser = self.releaser()
        releaser.release(FILM)
        self.assertFalse(releaser.is_ready(FILM))
        releaser.release(FILM, dry_run=False)
        self.assertTrue(releaser.is_ready(FILM))
        with self.assertRaises(ValueError):
            releaser.release(FILM)
        self.write(FILM, HELD)
        self.write(FILM, None)
        with self.assertRaises(ValueError):
            releaser.release(FILM)

    def test_subtitles_are_asked_for_before_the_first_play(self) -> None:
        def streams(n: int) -> list:
            source = {"Id": f"s{n}", "Path": f"/media/{episode(n)}", "MediaStreams": [
                {"Type": "Audio", "Index": 1, "Language": "mis"}, {"Type": "Subtitle", "Index": 2, "Language": "eng"},
                {"Type": "Subtitle", "Index": 4, "Language": "mis"}]}
            return [source]
        self.series(ready=(1, 2, 3), unready=(4,))
        for n in (1, 2, 3, 4):
            self.jf.rows[self.ep[n]]["MediaSources"] = streams(n)
        self.jf.lines = {self.ep[1]: [{"Text": "Hello"}], self.ep[2]: []}
        self.reconcile()
        self.jf.fail = [("GET", self.ep[3], 500)]
        releaser = self.releaser()
        self.jf.log.clear()
        self.assertEqual(len(releaser.prepare_subtitles()[0]), 3)
        self.assertEqual([p for _, p, _ in self.jf.log if p.startswith("Videos")], [])
        done, problems = releaser.prepare_subtitles(dry_run=False)
        self.assertEqual([p for _, p, _ in self.jf.log if p.startswith("Videos")],
                         [f"Videos/{self.ep[n]}/s{n}/Subtitles/4/0/Stream.js" for n in (1, 2, 3)])
        self.assertEqual(([d.split(",")[0] for d in done], len(problems)), ([f"{episode(1)}: 1 lines"], 2))

    def test_web_pages(self) -> None:
        theirs = {"Name": "Theirs", "Script": "x", "Src": "", "Enabled": True, "RequiresAuthentication": False, "Module": False}
        before = {web.INJECTOR: {"CustomJavaScripts": [theirs], "Other": 1},
                  web.ENHANCED: {web.PATTERNS: "^JE Arr Tag", "ApiKey": "secret"}}
        self.jf.plugins = json.loads(json.dumps(before))
        self.assertEqual(len(web.install(self.jf, R, B)), 2)
        self.assertEqual(self.jf.plugins, before)                       # a dry run
        self.assertNotIn("secret", str(web.install(self.jf, R, B, dry_run=False)))
        [first, ours] = self.jf.plugins[web.INJECTOR]["CustomJavaScripts"]
        self.assertEqual((first, ours["Name"], ours["RequiresAuthentication"]), (theirs, web.NAME, True))
        self.assertIn(json.dumps([R, B]), ours["Script"])
        self.assertNotIn("__TAGS__", ours["Script"])
        patterns = self.jf.plugins[web.ENHANCED][web.PATTERNS].splitlines()
        self.assertEqual(patterns[0], "^JE Arr Tag")
        self.assertTrue(re.search(patterns[1], R) and not re.search(patterns[1], B) and not re.search(patterns[1], "x" + R))
        self.assertEqual(web.install(self.jf, R, B, dry_run=False), [])  # settled
        web.remove(self.jf, R, dry_run=False)
        self.assertEqual(self.jf.plugins, before)
        del self.jf.plugins[web.ENHANCED]
        self.assertIn("isn't active", web.install(self.jf, R, B, dry_run=False)[1])

    def test_command_line(self) -> None:
        self.write(FILM)
        film = self.jf.add("Movie", FILM)
        path = self.tmp / "config.json"
        path.write_text(json.dumps({k: self.config[k] for k in ("library_root", "state_dir")} | {"jellyfin": {
            k: self.config["jellyfin"][k] for k in ("path_map", "viewers")}}))
        with mock.patch.object(Jellyfin, "from_config", return_value=self.jf), \
                mock.patch.object(library, "audio_languages", self.probe), \
                mock.patch.object(Readiness.__init__, "__defaults__", (self.probe,)), mock.patch("builtins.print") as out:
            self.assertEqual(main(["--config", str(path), "reconcile"]), 0)
            self.assertIn("Dry run", out.call_args_list[-1][0][0])
            self.assertEqual(self.jf.rows[film]["Tags"], [])
            self.assertEqual(main(["--config", str(path), "reconcile", "--apply"]), 0)
            self.assertEqual(self.jf.rows[film]["Tags"], [R])
            self.assertEqual(main(["--config", str(path), "ready", FILM]), 0)
            self.assertEqual(main(["--config", str(path), "ready", episode(1)]), 1)
            self.assertEqual(main(["--config", str(path), "set", "nobody", "launch"]), 1)
            self.assertEqual(main(["--config", str(path), "hide"]), 0)
            self.assertTrue(self.jf.shows(film))
            self.assertEqual(main(["--config", str(path), "hide", "--minutes", "1", "--apply"]), 0)
            self.assertFalse(self.jf.shows(film))

    def test_times(self) -> None:
        self.assertEqual(parse_time("2026-12-30T08:03:10.1322561Z").microsecond, 132256)
        self.assertEqual(parse_time("2026-12-30T08:03:10Z").second, 10)
        self.assertIsNone(parse_time(None))


if __name__ == "__main__":
    unittest.main()
