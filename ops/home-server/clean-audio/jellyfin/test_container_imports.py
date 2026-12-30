"""Against the pinned Jellyfin: imports never show anything unready, not even for a moment.

A second thread asks for the viewer's lists all the time. The import script runs in the pinned Sonarr image.
"""
import unittest

from .testkit import Server, need_docker, pinned_image, video, wait

SHOW = "series/Library/Garden Tales"


def episode(n: int) -> str:
    return f"{SHOW}/Season 01/Garden Tales - S01E{n:02}.mkv"


FILM = "movies/Library/Turnip (2001)/Turnip (2001).mkv"


class Imports(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        need_docker(pinned_image("media-arr/compose.yaml", "sonarr"))
        cls.server = s = Server(monitor_delay=1)  # as quick to pick up files as Jellyfin gets
        cls.addClassCleanup(s.close)
        for n in (1, 2):
            s.finish(episode(n))
        s.finish(FILM)
        s.scan()
        s.reconcile()

    def assert_hidden(self, title: str) -> None:
        item = self.server.by_path().get(title)
        self.assertIsNotNone(item, f"Jellyfin doesn't have {title}, so this would prove nothing")
        self.assertEqual(self.server.seen(item), set(), title)

    def assert_shown(self, title: str) -> None:
        places = self.server.seen(self.server.by_path()[title])
        wanted = {"all items", "search hints", "the item page"} | ({"playback info"} if title != SHOW else set())
        self.assertLessEqual(wanted, places, title)

    def start_import(self, title: str) -> None:
        """What Sonarr and Radarr do, in their order: the old file goes first, then the script, then the move."""
        path = self.server.library / title
        path.unlink(missing_ok=True)
        self.server.script(title)
        video(path, None)

    def land(self, title: str) -> None:
        wait(f"Jellyfin to scan {title}", lambda: title in self.server.by_path())

    def test_1_new_episode(self) -> None:
        s = self.server
        # Someone watched episode 1, so Next Up offers episode 2, and would offer 3 after that.
        for n in (1, 2):
            s.viewer.call("POST", f"UserPlayedItems/{s.by_path()[episode(n)]['Id']}", {"userId": s.viewer_id})
        s.viewer.call("DELETE", f"UserPlayedItems/{s.by_path()[episode(2)]['Id']}", {"userId": s.viewer_id})
        self.assert_shown(SHOW)
        with s.watched() as sightings:
            self.start_import(episode(3))
            self.assertNotIn("clean-ready", s.by_path()[SHOW]["Tags"])
            # The finished episodes stay where they were for the viewer, even while the series page is gone.
            self.assertIn("next up", s.seen(s.by_path()[episode(2)]))
            self.land(episode(3))
            self.assert_hidden(episode(3))
            s.reconcile()
            self.assertEqual(list((s.tmp / "state/imports").glob("*")), [])
            self.assert_hidden(episode(3))
            self.assert_shown(SHOW)
            self.assert_shown(episode(1))
            s.finish(episode(3))           # the job is done with it
            s.reconcile()
            self.assert_shown(episode(3))
        self.assertEqual(sightings, [])
        self.assertGreater(s.rounds, 5)

    def test_2_episode_upgraded_under_the_same_name(self) -> None:
        s = self.server
        before = s.by_path()[episode(2)]["Id"]
        with s.watched() as sightings:
            self.start_import(episode(2))
            s.scan()
            self.assertEqual(s.by_path()[episode(2)]["Id"], before)   # the same item, so tags could go stale
            self.assert_hidden(episode(2))
            s.reconcile()
            self.assert_hidden(episode(2))
            self.assert_shown(episode(1))
            self.assert_shown(SHOW)
        self.assertEqual(sightings, [])

    def test_3_film_upgraded_under_the_same_name(self) -> None:
        s = self.server
        with s.watched() as sightings:
            self.start_import(FILM)
            s.scan()
            self.assert_hidden(FILM)
            s.reconcile()
            self.assert_hidden(FILM)
            s.finish(FILM)
            s.reconcile()
            self.assert_shown(FILM)
        self.assertEqual(sightings, [])


if __name__ == "__main__":
    unittest.main()
