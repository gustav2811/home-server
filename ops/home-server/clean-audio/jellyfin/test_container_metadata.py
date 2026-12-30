"""Against the pinned Jellyfin: metadata refreshes, edits that must not lose anything, collections, versions,
per-person settings, watch history and what someone is playing."""
import shutil
import time
import unittest
import urllib.error
import urllib.request

from contract import media
from contract.record import WordRecord

from .api import JellyfinError, key
from .history import last_watched
from .testkit import Server, docker, need_docker, pinned_image, video, wait

SHOW = "series/Library/Garden Tales"
FILM = "movies/Library/Turnip (2001)/Turnip (2001).mkv"
SWEARY = [WordRecord(f"w{i}", i, i + 0.5, "strong", "both", "banana", "remove", "test", cut_start=i, cut_end=i + 0.5)
          for i in range(3)]
LINE = "Clean version: heavily edited, about 3 gaps a minute."
EVERYTHING = ("Path,Tags,Settings,Overview,OriginalTitle,CustomRating,SpecialEpisodeNumbers,ProviderIds,People,Genres,Studios,"
              "Taglines,DateCreated,SortName,ProductionLocations,RemoteTrailers,ExternalUrls,Chapters,ParentId")
MOVIE_NFO = """<?xml version="1.0" encoding="utf-8"?><movie><title>{title}</title><originaltitle>Raap</originaltitle>
<sorttitle>Turnip, The</sorttitle><plot>A quiet film about a turnip.</plot><tagline>It grows.</tagline><year>2001</year>
<premiered>2001-02-03</premiered><rating>7.5</rating><criticrating>81</criticrating><mpaa>PG</mpaa><customrating>G</customrating>
<genre>Drama</genre><genre>Garden</genre><studio>Shed</studio><tag>vegetable</tag><country>Wales</country>
<tmdbid>999999901</tmdbid><imdbid>tt9999999</imdbid><lockdata>false</lockdata>
<actor><name>A. Gardener</name><role>Digger</role><type>Actor</type></actor><director>B. Spade</director></movie>"""
SHOW_NFO = """<?xml version="1.0" encoding="utf-8"?><tvshow><title>{title}</title><plot>Tales from a garden.</plot>
<tag>vegetable</tag><genre>Drama</genre><status>Ended</status><premiered>2001-02-03</premiered><enddate>2003-01-01</enddate>
<tvdbid>999999902</tvdbid><displayorder>dvd</displayorder></tvshow>"""
EPISODE_NFO = """<?xml version="1.0" encoding="utf-8"?><episodedetails><title>{title}</title><season>1</season>
<episode>{n}</episode><plot>Episode {n}.</plot><aired>2001-02-03</aired><tag>vegetable</tag>
<airsbefore_season>2</airsbefore_season><airsbefore_episode>1</airsbefore_episode>
<director>B. Spade</director></episodedetails>"""


def episode(n: int) -> str:
    return f"{SHOW}/Season 01/Garden Tales - S01E{n:02}.mkv"


class Metadata(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        need_docker(pinned_image("media-arr/compose.yaml", "sonarr"))
        cls.server = s = Server(monitor_delay=600)  # nothing but our own requests
        cls.addClassCleanup(s.close)
        for n in (1, 2):
            s.finish(episode(n))
        s.finish(FILM, very_sweary=True, words=SWEARY)
        video(s.library / episode(3), None)
        cls.nfo("Garden")
        s.scan()
        s.reconcile()

    @classmethod
    def nfo(cls, title: str) -> None:
        library = cls.server.library
        (library / FILM).with_suffix(".nfo").write_text(MOVIE_NFO.format(title=title), encoding="utf-8")
        (library / SHOW / "tvshow.nfo").write_text(SHOW_NFO.format(title=title), encoding="utf-8")
        for n in (1, 2, 3):
            (library / episode(n)).with_suffix(".nfo").write_text(EPISODE_NFO.format(title=f"{title} {n}", n=n), encoding="utf-8")

    def whole(self, item_id: str) -> dict:
        admin = self.server.jf
        row = admin.items(Ids=item_id, Fields=EVERYTHING)[0]
        return {k: v for k, v in row.items() if k not in ("Etag",)}

    def refresh_everything(self, title: str) -> None:
        """The dashboard's "Replace all metadata", on the series and the film, with new metadata to find."""
        s = self.server
        self.nfo(title)
        items = s.by_path()
        for path in (SHOW, FILM):
            s.jf.call("POST", f"Items/{items[path]['Id']}/Refresh", {
                "Recursive": True, "MetadataRefreshMode": "FullRefresh", "ImageRefreshMode": "FullRefresh",
                "ReplaceAllMetadata": True, "ReplaceAllImages": True})
        wait("the refresh", lambda: all(s.by_path()[p]["Name"].startswith(title) for p in (SHOW, FILM, *map(episode, (1, 2, 3)))), 60)

    def test_1_replace_all_metadata(self) -> None:
        s = self.server
        self.assertEqual(s.by_path()[FILM]["Overview"], f"{LINE}\n\nA quiet film about a turnip.")
        with s.watched() as sightings:
            self.refresh_everything("Renamed")
            items = s.by_path()
            self.assertNotIn("clean-ready", items[FILM]["Tags"])             # as the spec says
            self.assertIn("clean-pending", items[episode(3)]["Tags"])        # kept, because its tags are locked
            self.assertIn("clean-ready", items[episode(1)]["Tags"])
            self.assertEqual(items[FILM]["Overview"], "A quiet film about a turnip.")
            self.assertEqual(s.seen(items[episode(3)]), set())
            self.assertEqual(s.seen(items[FILM]), set())
            s.reconcile()
            items = s.by_path()
            self.assertEqual(s.seen(items[episode(3)]), set())
            self.assertIn("all items", s.seen(items[FILM]))
            self.assertIn("all items", s.seen(items[SHOW]))
            self.assertEqual(items[FILM]["Overview"], f"{LINE}\n\nA quiet film about a turnip.")
            self.assertEqual(s.reconcile(), [])                              # and the next pass has nothing to do
        self.assertEqual(sightings, [])

    def test_2_an_edit_changes_nothing_else(self) -> None:
        s = self.server
        for title in (FILM, SHOW, episode(1)):
            item_id = s.by_path()[title]["Id"]
            before = self.whole(item_id)
            self.assertIn("vegetable", before["Tags"] or ["vegetable"])
            s.jf.edit(item_id, Tags=lambda item: [*item["Tags"], "extra"])
            self.assertEqual(self.whole(item_id), {**before, "Tags": [*before["Tags"], "extra"]}, title)
            s.jf.edit(item_id, Tags=before["Tags"])
            self.assertEqual(self.whole(item_id), before, title)
        # The import script does the same edit with jq.
        before = {t: self.whole(s.by_path()[t]["Id"]) for t in (FILM, SHOW, episode(1), episode(2))}
        s.script(FILM)
        s.script(episode(1))
        for title, was in before.items():
            tags = [t for t in was["Tags"] if t != "clean-ready"] if title != episode(2) else was["Tags"]
            self.assertEqual(self.whole(s.by_path()[title]["Id"]), {**was, "Tags": tags}, title)
        s.reconcile()
        for title, was in before.items():
            now = self.whole(s.by_path()[title]["Id"])
            self.assertEqual({**now, "Tags": sorted(now["Tags"])}, {**was, "Tags": sorted(was["Tags"])}, title)

    def test_3_collections(self) -> None:
        s = self.server
        plain = "movies/Library/Cucumber (2003)/Cucumber (2003).mkv"
        video(s.library / plain, None)
        s.scan()
        items = s.by_path()
        shelf = s.jf.call("POST", "Collections", {"Name": "Shelf", "IsLocked": True, "Ids": f"{items[FILM]['Id']},{items[plain]['Id']}"})["Id"]
        sad = s.jf.call("POST", "Collections", {"Name": "Sad shelf", "IsLocked": True, "Ids": items[plain]["Id"]})["Id"]
        s.reconcile()
        self.assertEqual(s.seen(s.jf.item(shelf)), set())       # nobody tagged it: that is for Kino to do
        # Jellyfin goes on working on a new collection for a moment, and once on GitHub the tag was gone after that. So
        # try again, as Kino does at its next run. If we took it off for good, this never succeeds.
        tries: list = []
        while "all items" not in s.seen(s.jf.item(shelf)):
            self.assertLess(len(tries), 5, tries)
            time.sleep(len(tries))
            for box in (shelf, sad):
                s.jf.edit(box, Tags=["clean-ready"])
            tries.append((s.reconcile(), s.jf.item(shelf)["Tags"]))
        inside = s.viewer.get("Items", ParentId=shelf, UserId=s.viewer_id)["Items"]
        self.assertEqual([key(i["Id"]) for i in inside], [key(items[FILM]["Id"])])
        self.assertEqual(s.seen(items[plain]), set())           # the shelf's tag doesn't reach what is on it
        self.assertEqual(s.jf.item(sad)["Tags"], [])
        self.assertTrue(s.jf.item(shelf)["LockData"])

    def test_4_two_versions_of_a_film(self) -> None:
        s = self.server
        one, two = (f"movies/Library/Pumpkin (2002)/Pumpkin (2002) - {v}.mkv" for v in ("720p", "1080p"))
        s.finish(one)
        video(s.library / two, None)
        s.scan()
        with s.watched() as sightings:
            s.reconcile()
            row = next(r for r in s.jf.items(IncludeItemTypes="Movie", Fields="Path,MediaSources") if "Pumpkin" in r["Path"])
            self.assertEqual(len(row["MediaSources"]), 2)
            for source in row["MediaSources"]:
                self.assertEqual(s.seen({**row, "Id": source["Id"]}), set())
            s.finish(two)
            s.reconcile()
            self.assertIn("all items", s.seen(row))
        self.assertEqual(sightings, [])

    def test_5_settings_for_a_person(self) -> None:
        s = self.server
        s.jf.call("POST", "Users/New", body={"Name": "someone", "Password": "x"})
        releaser = s.releaser()
        user = releaser.viewers.find("SomeOne")
        user["Policy"].update(BlockedTags=["spiders"], AllowedTags=["quiet"], MaxActiveSessions=3)
        s.jf.call("POST", f"Users/{user['Id']}/Policy", body=user["Policy"])
        user["Configuration"].update(SubtitleMode="Smart", AudioLanguagePreference="afr", RememberAudioSelections=False)
        s.jf.call("POST", "Users/Configuration", {"userId": user["Id"]}, user["Configuration"])
        before = releaser.viewers.find("someone")
        releaser.viewers.set("someone", "launch")               # a dry run
        self.assertEqual(self.settings(releaser), self.only(before))
        releaser.viewers.set("someone", "launch", dry_run=False)
        now = releaser.viewers.find("someone")
        self.assertIn("clean-ready", now["Policy"]["BlockedTags"])     # closed until the first good pass
        s.reconcile()
        now = releaser.viewers.find("someone")
        self.assertEqual((now["Policy"]["AllowedTags"], sorted(now["Policy"]["BlockedTags"])),
                         (["clean-ready"], ["clean-pending", "spiders"]))
        self.assertEqual(now["Policy"]["MaxActiveSessions"], 3)
        self.assertEqual({k: now["Configuration"][k] for k in ("AudioLanguagePreference", "SubtitleLanguagePreference",
                          "SubtitleMode", "PlayDefaultAudioTrack", "RememberAudioSelections", "RememberSubtitleSelections")},
                         {"AudioLanguagePreference": "mis", "SubtitleLanguagePreference": "mis", "SubtitleMode": "Always",
                          "PlayDefaultAudioTrack": False, "RememberAudioSelections": False, "RememberSubtitleSelections": False})
        # Someone saves other settings; the next pass puts ours back, for people switched on by the command too.
        now["Configuration"]["AudioLanguagePreference"] = ""
        s.jf.call("POST", "Users/Configuration", {"userId": now["Id"]}, now["Configuration"])
        s.reconcile()
        self.assertEqual(releaser.viewers.find("someone")["Configuration"]["AudioLanguagePreference"], "mis")
        releaser.viewers.remove("someone", dry_run=False)
        self.assertEqual(self.settings(releaser), self.only(before))
        s.reconcile()
        self.assertEqual(self.settings(releaser), self.only(before))

    def settings(self, releaser) -> tuple:
        return self.only(releaser.viewers.find("someone"))

    @staticmethod
    def only(user: dict) -> tuple:
        policy = {k: v for k, v in user["Policy"].items()}
        return policy, user["Configuration"]

    def test_6_playing_and_last_watched(self) -> None:
        s = self.server
        long = "movies/Library/Marrow (2004)/Marrow (2004).mkv"
        video(s.library / long, seconds=900)
        s.record(long, status="nothing-to-remove")
        s.truth[long] = (s.library / long).stat().st_ino
        s.scan()
        s.reconcile()
        releaser, item = s.releaser(), s.by_path()[long]
        self.assertFalse(releaser.playing(long))
        body = {"ItemId": item["Id"], "MediaSourceId": item["Id"], "PositionTicks": 0, "PlaySessionId": "p1", "CanSeek": True}
        s.viewer.call("POST", "Sessions/Playing", body=body)
        s.viewer.call("POST", "Sessions/Playing/Progress", body={**body, "PositionTicks": 300 * 10**7})
        self.assertTrue(wait("the session", lambda: releaser.playing(long), 10))
        self.assertFalse(releaser.playing(FILM))
        user = releaser.viewers.find("viewer")
        [row] = last_watched(s.jf, user, 30, releaser.paths.title)
        self.assertEqual((row["title"], row["playing"]), (long, True))
        self.assertAlmostEqual(row["position"], 300, delta=5)
        s.viewer.call("POST", "Sessions/Playing/Stopped", body={**body, "PositionTicks": 420 * 10**7})
        wait("the session to end", lambda: not releaser.playing(long), 10)
        [row] = last_watched(s.jf, user, 30, releaser.paths.title)
        self.assertEqual((row["title"], row["playing"], row["position"]), (long, False, 420.0))
        self.assertIn("resume", s.seen(item))
        self.assertEqual(last_watched(s.jf, user, 0, releaser.paths.title), [])
        docker("pause", s.container.name)
        releaser.jf.timeout = 1
        try:
            with self.assertRaises(JellyfinError):
                releaser.playing(long)
        finally:
            docker("unpause", s.container.name)

    def test_7_history_follows_an_avi(self) -> None:
        s = self.server
        avi, mkv = (f"series/Library/Garden Tales/Season 01/Garden Tales - S01E04.{e}" for e in ("avi", "mkv"))
        media.make_clip(s.library / avi, ["Nothing at all."])
        s.record(avi, status="nothing-to-remove")
        s.truth[avi] = (s.library / avi).stat().st_ino
        s.scan()
        s.reconcile()
        admin = next(u for u in s.jf.users() if u["Name"] == "admin")
        old = s.by_path()[avi]["Id"]
        data = {"Played": True, "PlayCount": 3, "IsFavorite": True, "LastPlayedDate": "2026-01-02T03:04:05.0000000Z",
                "PlaybackPositionTicks": 0}
        for uid in (admin["Id"], s.viewer_id):
            s.jf.call("POST", f"UserItems/{old}/UserData", {"userId": uid}, data)
        # The swap: the job copies the history before Jellyfin has seen the new file.
        s.finish(mkv)
        (s.library / avi).unlink()
        with self.assertRaises(JellyfinError):                   # the job asks again until it's done
            s.releaser().copy_history(avi, mkv, dry_run=False)
        s.scan()
        new = s.by_path()[mkv]["Id"]
        self.assertNotEqual(old, new)
        s.reconcile()
        s.reconcile()                                            # the viewer can see it only after the first
        for uid in (admin["Id"], s.viewer_id):
            now = s.jf.get(f"UserItems/{new}/UserData", userId=uid)
            self.assertEqual({k: now[k] for k in ("Played", "PlayCount", "IsFavorite")},
                             {"Played": True, "PlayCount": 3, "IsFavorite": True}, uid)
            self.assertTrue(now["LastPlayedDate"].startswith("2026-01-02T03:04:05"))
        s.releaser().copy_history(avi, mkv, dry_run=False)
        self.assertEqual(list((s.tmp / "state/jellyfin/history").glob("*")), [])

    def test_8_tags_are_copied_to_unlocked_episodes(self) -> None:
        """Why the reconciler locks the Tags field of episodes: without it, taking the tag off a series takes it
        off every finished episode too, and giving it back puts it on the unready ones."""
        s, show = self.server, "series/Library/Shed Tales"
        title = f"{show}/Season 01/Shed Tales - S01E01.mkv"
        video(s.library / title, None)
        s.scan()
        items = s.by_path()
        s.jf.edit(items[show]["Id"], Tags=["clean-ready"])
        self.assertEqual(s.by_path()[title]["Tags"], ["clean-ready"])
        s.jf.edit(items[show]["Id"], Tags=[])
        self.assertEqual(s.by_path()[title]["Tags"], [])
        s.jf.edit(items[title]["Id"], Tags=["clean-pending"], LockedFields=["Tags"])
        s.jf.edit(items[show]["Id"], Tags=["clean-ready"])
        self.assertEqual(s.by_path()[title]["Tags"], ["clean-pending"])
        s.reconcile()

    def test_8b_a_season_shows_once_an_episode_in_it_is_ready(self) -> None:
        s, season = self.server, f"{SHOW}/Season 02"
        title = f"{season}/Garden Tales - S02E01.mkv"
        video(s.library / title, None)
        s.scan()
        s.reconcile()
        with s.watched() as sightings:
            items = s.by_path()
            self.assertIn("all items", s.seen(items[SHOW]))
            self.assertEqual(s.seen(items[season]) | s.seen(items[title]), set())
            self.assertIn("series seasons", s.seen(items[f"{SHOW}/Season 01"]))
            s.finish(title)
            s.scan()
            s.reconcile()
            items = s.by_path()
            self.assertIn("series seasons", s.seen(items[season]))
            self.assertIn("series episodes", s.seen(items[title]))
            self.assertEqual(s.reconcile(), [])
        self.assertEqual(sightings, [])
        shutil.rmtree(s.library / season)
        s.scan()
        s.reconcile()

    def test_8c_subtitles_are_there_before_the_first_play(self) -> None:
        s = self.server
        done, problems = s.releaser().prepare_subtitles(dry_run=False)
        self.assertEqual(problems, [])
        titles = {line.split(":")[0] for line in done}
        self.assertLessEqual({FILM, episode(1), episode(2)}, titles)
        self.assertNotIn(episode(3), titles)                                    # not ready
        self.assertGreaterEqual(len(list((s.tmp / "config/data/subtitles").rglob("*.srt"))), 3)

    def test_9_known_limits(self) -> None:
        """What a tag stops and what it doesn't. If one of these fails, Jellyfin changed: update the README."""
        s = self.server
        hidden = s.by_path()[episode(3)]
        self.assertEqual(s.seen(hidden), set())
        plain = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for path in ("Download", "File"):
            with self.assertRaises(urllib.error.HTTPError):
                plain.open(f"{s.jf.url}/Items/{hidden['Id']}/{path}?api_key={s.viewer.token}")
        # Extras aren't in any list the reconciler could check. They don't inherit the tag either, so they stay hidden.
        video(s.library / SHOW / "extras" / "Making of.mkv", None)
        s.scan()
        s.reconcile()
        with self.assertRaises(JellyfinError):                  # the series is hidden until we know what it is
            s.viewer.get(f"Items/{s.by_path()[SHOW]['Id']}/SpecialFeatures", userId=s.viewer_id)
        s.scan()                                                # a scan that began after we first saw it settles it
        s.reconcile()
        extras = s.viewer.get(f"Items/{s.by_path()[SHOW]['Id']}/SpecialFeatures", userId=s.viewer_id)
        self.assertEqual(extras, [])
        admin = next(u["Id"] for u in s.jf.users() if key(u["Id"]) != key(s.viewer_id))
        [extra] = s.jf.get(f"Items/{s.by_path()[SHOW]['Id']}/SpecialFeatures", userId=admin)
        with self.assertRaises(JellyfinError):
            s.viewer.get(f"Items/{extra['Id']}", userId=s.viewer_id)

    def test_z_uninstall(self) -> None:
        """Last, because it takes back what the others rely on."""
        s, mine = self.server, episode(7)
        video(s.library / mine, None)
        s.scan()
        s.jf.edit(s.by_path()[mine]["Id"], LockedFields=["Tags"])       # the owner's own lock
        by_hand = {mine, "series/Library/Shed Tales/Season 01/Shed Tales - S01E01.mkv"}     # the second in test_8
        s.reconcile()
        rows = s.by_path()
        self.assertEqual((rows[episode(1)]["LockedFields"], rows[mine]["Tags"]), (["Tags"], ["clean-pending"]))
        self.assertTrue(rows[FILM]["Overview"].startswith(LINE))
        with self.assertRaisesRegex(ValueError, "still on for viewer"):
            s.releaser().uninstall(dry_run=False)
        s.releaser().viewers.remove("viewer", dry_run=False)
        self.assertTrue(s.releaser().uninstall())                       # a dry run
        self.assertEqual(s.by_path(), rows)
        releaser = s.releaser()
        releaser.uninstall(dry_run=False)
        self.assertEqual(releaser.last_problems, [])
        for path, row in s.by_path().items():
            self.assertEqual({"clean-ready", "clean-pending"} & set(row["Tags"]), set(), path)
            self.assertEqual(row["LockedFields"], ["Tags"] if path in by_hand else [], path)
            self.assertFalse((row.get("Overview") or "").startswith("Clean version"), path)
        self.assertEqual([r for t in ("clean-ready", "clean-pending") for r in s.jf.items(Tags=t)], [])
        # The locks are really gone: a change to the series reaches its episodes again, except the owner's.
        s.jf.edit(rows[SHOW]["Id"], Tags=lambda item: [*item["Tags"], "seen"])
        now = s.by_path()
        self.assertEqual(("seen" in now[episode(1)]["Tags"], "seen" in now[mine]["Tags"]), (True, False))


if __name__ == "__main__":
    unittest.main()
