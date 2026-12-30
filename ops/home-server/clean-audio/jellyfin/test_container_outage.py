"""Against the pinned Jellyfin: what is visible, and for how long, where the import script can't close the gap.

The numbers are printed, because the spec asks for them to be measured.
"""
import sys
import time
import unittest

from .testkit import Server, docker, need_docker, pinned_image, video, wait

SHOW = "series/Library/Garden Tales"
FILM = "movies/Library/Turnip (2001)/Turnip (2001).mkv"
DELAY = 8  # Jellyfin waits this long after a file change; 60 s is its default


def episode(n: int) -> str:
    return f"{SHOW}/Season 01/Garden Tales - S01E{n:02}.mkv"


def report(text: str) -> None:
    print(f"\nMEASURED: {text}", file=sys.stderr)


class Outage(unittest.TestCase):
    def setUp(self) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        need_docker(pinned_image("media-arr/compose.yaml", "sonarr"))
        self.server = s = Server(monitor_delay=DELAY)
        self.addCleanup(s.close)
        for n in (1, 2):
            s.finish(episode(n))
        s.finish(FILM)
        s.scan()
        s.reconcile()

    def assert_hidden(self, title: str) -> None:
        item = self.server.by_path().get(title)
        self.assertIsNotNone(item, f"Jellyfin doesn't have {title}, so this would prove nothing")
        self.assertEqual(self.server.seen(item), set(), title)

    def test_imports_while_jellyfin_is_down(self) -> None:
        s = self.server
        s.container.stop()
        for title in (FILM, episode(2), episode(3)):   # two same-name upgrades and a new episode
            (s.library / title).unlink(missing_ok=True)
            started = time.monotonic()
            done = s.script(title)                     # fails here if the import would have
            self.assertLess(time.monotonic() - started, 25)
            self.assertIn("left to the reconciler", done.stderr)
            video(s.library / title, None)
        self.assertEqual(len(list((s.tmp / "state/imports").glob("*.json"))), 3)
        s.jf.url = "http://127.0.0.1:1"
        with s.watched() as sightings:
            s.container.start()
            s.jf.url = s.viewer.url = s.container.url
            releaser = s.releaser()
            up = time.monotonic()
            releaser.jf.await_up(120)
            answered = time.monotonic()
            releaser.reconcile(dry_run=False)
            passed = time.monotonic()
            self.assertEqual(releaser.last_problems, [])
            during = len(sightings)
            seen = [float(x.split("s ")[0]) for x in sightings]
            for title in (FILM, episode(2)):
                self.assert_hidden(title)
            s.scan()                                   # a scan finds the new episode; the series is already hidden
            self.assert_hidden(episode(3))
            s.reconcile()
            self.assert_hidden(episode(3))
            self.assertLessEqual({"all items", "the item page"}, s.seen(s.by_path()[SHOW]))
            self.assertIn("all items", s.seen(s.by_path()[episode(1)]))
        report(f"after an outage Jellyfin answered {answered - up:.1f} s after its container started, and the first "
               f"pass, begun at once, took {passed - answered:.1f} s. The same-name upgrades were visible for "
               f"{max(seen) - min(seen) if seen else 0:.1f} s of that")
        self.assertEqual(sightings[during:], [])
        self.assertEqual([x for x in sightings if episode(3) in x], [])
        self.assertEqual(list((s.tmp / "state/imports").glob("*.json")), [])

    def test_a_planned_stop(self) -> None:
        """With `hide` before the stop, the upgrades are never on show, not even before the first pass."""
        s = self.server
        done, problems = s.releaser().viewers.hide(5, dry_run=False)
        self.assertTrue(done and not problems)
        s.reconcile()                                  # the timer's pass, just before the stop
        self.assertEqual(s.seen(s.by_path()[FILM]), set())
        s.container.stop()
        for title in (FILM, episode(2), episode(3)):
            video(s.library / title, None)
        with s.watched() as sightings:
            s.restart()
            time.sleep(5)                              # the first pass is late
            self.assertGreater(s.rounds, 0)
            s.releaser().viewers.hide(0, dry_run=False)     # the five minutes are over
            s.scan()
            s.reconcile()
            for title in (FILM, episode(2), episode(3)):
                self.assert_hidden(title)
            self.assertIn("all items", s.seen(s.by_path()[episode(1)]))
        self.assertEqual(sightings, [])

    def test_jellyfin_hangs_during_an_import(self) -> None:
        s = self.server
        docker("pause", s.container.name)
        try:
            started = time.monotonic()
            done = s.script(episode(2))
            took = time.monotonic() - started
        finally:
            docker("unpause", s.container.name)
        self.assertLess(took, 25)
        self.assertIn("left to the reconciler", done.stderr)
        report(f"with Jellyfin hanging, the import script gave up after {took:.1f} s")

    def test_files_copied_in_by_hand(self) -> None:
        s = self.server
        # A new episode, and a pass before Jellyfin gets to it: never visible.
        with s.watched() as sightings:
            video(s.library / episode(3), None)
            s.reconcile()
            self.assertNotIn("clean-ready", s.by_path()[SHOW]["Tags"])
            wait("the scan", lambda: episode(3) in s.by_path(), 60)
            self.assert_hidden(episode(3))
            s.reconcile()
            self.assert_hidden(episode(3))
            self.assertIn("all items", s.seen(s.by_path()[SHOW]))
        self.assertEqual(sightings, [])

        # Without a pass in time, it is visible: the series tag is inherited. This is the gap.
        with s.watched() as sightings:
            started = time.monotonic()
            video(s.library / episode(4), None)
            wait("the gap", lambda: sightings, 60, 0.05)
            opened = time.monotonic() - started
            s.reconcile()
            closed = len(sightings)
            self.assert_hidden(episode(4))
            time.sleep(1)
            self.assertLessEqual(len(sightings) - closed, 1)  # at most the look that was already under way
        report(f"a new episode copied in by hand is visible {opened:.1f} s later (Jellyfin's delay was {DELAY} s; the "
               "default is 60 s), until the next pass")

        # A file replaced by hand under its own name is visible at once, until the next pass.
        with s.watched() as sightings:
            started = time.monotonic()
            video(s.library / FILM, None)
            wait("the gap", lambda: sightings, 60, 0.05)
            opened = time.monotonic() - started
            began = time.monotonic()
            s.reconcile()
            took = time.monotonic() - began
            self.assert_hidden(FILM)
        report(f"a file replaced by hand under its own name is visible at once ({opened:.1f} s), until the next pass, "
               f"which took {took:.1f} s")


if __name__ == "__main__":
    unittest.main()
