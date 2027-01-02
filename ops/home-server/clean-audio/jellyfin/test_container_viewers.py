"""Against the pinned Jellyfin: what a viewer sees when a pass fails, when their level changes, and when Jellyfin
isn't told about a new file."""
import time
import unittest
from unittest import mock

from .api import JellyfinError, key
from .releaser import Releaser
from .testkit import PASSWORD, Server, need_docker, pinned_image, video, wait

SHOW = "series/Library/Garden Tales"
FILM = "movies/Library/Turnip (2001)/Turnip (2001).mkv"
UNREADY = "movies/Library/Leek (2002)/Leek (2002).mkv"
DELAY = 6


def episode(n: int) -> str:
    return f"{SHOW}/Season 01/Garden Tales - S01E{n:02}.mkv"


class Viewers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        cls.server = s = Server(monitor_delay=DELAY)
        cls.addClassCleanup(s.close)
        for title in (episode(1), episode(2), FILM):
            s.finish(title)
        for title in (episode(3), UNREADY):
            video(s.library / title, None)
        s.scan()

    def visible(self, *titles: str) -> list[bool]:
        items = self.server.by_path()
        return [bool(self.server.seen(items[t])) for t in titles]

    def policy(self) -> tuple:
        policy = self.server.jf.get(f"Users/{self.server.viewer_id}")["Policy"]
        return policy["AllowedTags"], policy["BlockedTags"]

    def test_1_a_viewer_from_the_config_whose_first_pass_fails(self) -> None:
        s, everything = self.server, (episode(1), episode(3), FILM, UNREADY)
        self.assertEqual(self.visible(*everything), [True] * 4)      # clean audio isn't on yet
        releaser, stuck = s.releaser(), key(s.by_path()[episode(3)]["Id"])
        edit = releaser.jf.edit

        def refuse(item_id, **changes):
            if key(item_id) == stuck:
                raise JellyfinError("no", 500)
            return edit(item_id, **changes)
        with mock.patch.object(releaser.jf, "edit", refuse):
            for _ in range(2):
                releaser.reconcile(dry_run=False)
                self.assertTrue(releaser.last_problems)
                self.assertEqual(self.visible(*everything), [False] * 4)
        s.releaser().viewers.remove("viewer", dry_run=False)         # what they had was saved before that
        self.assertEqual(self.policy(), ([], []))
        self.assertEqual(self.visible(*everything), [True] * 4)
        s.releaser().viewers.set("viewer", "launch", dry_run=False)
        s.reconcile()
        self.assertEqual(self.visible(*everything), [True, False, True, False])

    def test_2_a_pass_that_times_out(self) -> None:
        s = self.server
        s.reconcile()
        video(s.library / FILM, None)                                # replaced by hand: on show until a pass
        self.assertEqual(self.visible(FILM), [True])
        releaser = s.releaser()
        call = releaser.jf.call

        def slow(method, path, params=None, body=None):
            if path == "Items" and "BoxSet" in (params or {}).get("IncludeItemTypes", ""):
                raise JellyfinError("GET Items: timed out")
            return call(method, path, params, body)
        with mock.patch.object(releaser.jf, "call", slow):
            releaser.reconcile(dry_run=False)
        self.assertEqual(self.visible(FILM, episode(1)), [False, False])
        s.finish(FILM)
        s.reconcile()
        self.assertEqual(self.visible(FILM, episode(1)), [True, True])

    def test_3_a_second_level(self) -> None:
        s = self.server
        config = s.config()
        config["levels"]["more"] = {"code": "qaa", "groups": ["strong"]}
        user = s.jf.call("POST", "Users/New", body={"Name": "second", "Password": PASSWORD})
        second = s.login("second")
        count = lambda: second.get("Items", userId=user["Id"], Recursive=True, IncludeItemTypes="Movie,Episode")["TotalRecordCount"]
        self.assertGreater(count(), 0)
        s.reconcile()
        Releaser(config).viewers.set("second", "more", dry_run=False)
        self.assertEqual(count(), 0)                                 # nothing has their track
        Releaser(config).reconcile(dry_run=False)
        self.assertEqual(count(), 0)
        Releaser(config).viewers.remove("second", dry_run=False)
        s.reconcile()
        self.assertGreater(count(), 0)

    def test_3b_a_level_the_config_no_longer_has(self) -> None:
        s = self.server
        s.finish(FILM)
        s.reconcile()
        config = s.config()
        config["levels"]["gone"] = config["levels"]["launch"]
        Releaser(config).viewers.set("viewer", "gone", dry_run=False)
        del config["levels"]["gone"]
        video(s.library / FILM, None)
        releaser = Releaser(config)
        releaser.reconcile(dry_run=False)
        self.assertIn("no level 'gone'", releaser.last_problems[0])
        self.assertEqual(self.visible(FILM, episode(1)), [False, False])
        self.assertNotIn("clean-ready", s.by_path()[FILM]["Tags"])
        s.finish(FILM)
        s.releaser().viewers.set("viewer", "launch", dry_run=False)
        s.reconcile()
        self.assertEqual(self.visible(FILM, episode(1)), [True, True])

    def test_4_asking_too_often_puts_the_scan_off(self) -> None:
        """Why a waiting file isn't reported on every pass."""
        s = self.server
        s.reconcile()
        video(s.library / episode(4), None)
        body = {"Updates": [{"Path": f"/media/{episode(4)}", "UpdateType": "Created"}]}
        for _ in range(8):
            s.jf.call("POST", "Library/Media/Updated", body=body)
            time.sleep(DELAY / 2)
        self.assertNotIn(episode(4), s.by_path())                    # four times the delay, and still nothing
        s.reconcile()
        self.assertNotIn("clean-ready", s.by_path()[SHOW]["Tags"])
        wait("the scan", lambda: episode(4) in s.by_path(), 60)
        self.assertEqual(self.visible(episode(4)), [False])

    def test_5_a_lost_notification(self) -> None:
        s = self.server
        s.reconcile()
        settings = s.jf.get("System/Configuration")
        s.jf.call("POST", "System/Configuration", body={**settings, "LibraryMonitorDelay": 3600})   # it never comes
        video(s.library / episode(5), None)
        s.reconcile()
        with mock.patch("jellyfin.releaser.time.time", return_value=time.time() + 40 * 60):
            s.reconcile()                                            # asks for a scan of the whole library
        self.assertNotIn("clean-ready", s.by_path()[SHOW]["Tags"])
        with s.watched() as sightings:
            wait("the scan it asked for", lambda: episode(5) in s.by_path(), 60)
            self.assertEqual(self.visible(episode(5)), [False])
            s.reconcile()
            self.assertEqual(self.visible(episode(5), episode(1)), [False, True])
        self.assertEqual(sightings, [])


if __name__ == "__main__":
    unittest.main()
