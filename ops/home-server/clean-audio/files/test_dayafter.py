"""finish_held reads for a long time. The file it reads is deleted or replaced meanwhile, or the owner has to decide."""
import os
import shutil
import signal
import unittest
from pathlib import Path
from unittest import mock

from contract.interfaces import DriveTrouble

from . import replacer as module
from .fixtures import clip, sha
from .replacer import Refused, SafeReplacer
from .test_crash import in_child, wait
from .test_downloads import A, B, WithTorrents
from .test_races import DAY, Races

ORIGINAL, NEWER = "stereo.mkv", "5.1.mkv"


class Meanwhile(Races):
    def finish(self, function: str, happen, upgraded: bool, prepare=lambda source: None) -> tuple[Path, str]:
        """`happen` once, right after the first time that `function` has read the title's file."""
        source, done = self.put(ORIGINAL), []
        self.swap(source, ORIGINAL)
        if upgraded:
            self.upgrade(source)
        prepare(source)
        owner = module if function == "fingerprint_from_disk" else SafeReplacer
        real = getattr(owner, function)

        def read(*args):
            result = real(*args)
            if not done and source in args:
                done.append(1)
                happen(source)
            return result
        with mock.patch.object(owner, function, read):
            said = self.later()
        self.assertTrue(done)
        return source, said

    def unfinished(self, source: Path) -> None:
        temp = self.lib / "incoming"
        temp.write_bytes(clip(NEWER).path.read_bytes()[:90_000])
        os.replace(temp, source)

    def held(self) -> None:
        self.assertEqual(self.shas(self.hold), [sha(clip(ORIGINAL).path)])

    def test_deleted_while_it_was_read(self):
        for function, upgraded in (("_unreadable", True), ("fingerprint_from_disk", False)):
            with self.subTest(function):
                source, said = self.finish(function, Path.unlink, upgraded)
                self.held()
                self.assertIn("missing", said)
                self.replacer().decide(self.replacer().pending()[0].id, False, dry_run=False)

    def test_an_unfinished_file_lands_while_it_was_read(self):
        for function, upgraded in (("_unreadable", True), ("fingerprint_from_disk", False)):
            with self.subTest(function):
                source, said = self.finish(function, self.unfinished, upgraded)
                self.held()
                self.assertRegex(said, "stops after|can't be read")
                self.replacer().decide(self.replacer().pending()[0].id, False, dry_run=False)

    def test_replaced_while_qbittorrent_was_asked(self):
        source = self.put(ORIGINAL)
        self.swap(source, ORIGINAL)

        class Slow:
            def copy_of(self, path):
                source.unlink(missing_ok=True)
        self.time += DAY
        self.assertIn("missing", self.replacer(Slow()).finish_held(dry_run=False)[0])
        self.held()

    def test_replaced_after_a_crash_between_the_check_and_the_delete(self):
        source = self.put(ORIGINAL)
        self.swap(source, ORIGINAL)
        self.time += DAY
        stop = self.replacer(on_step=lambda s: s == "checked" and os.kill(os.getpid(), signal.SIGKILL))
        self.assertEqual(wait(in_child(lambda: stop.finish_held(dry_run=False))), -signal.SIGKILL)
        source.unlink()
        self.replacer().finish_held(dry_run=False)
        self.held()
        self.assertIn("missing", self.later())

    def test_a_good_upgrade_during_the_read_is_no_damage(self):
        source, said = self.finish("fingerprint_from_disk", self.upgrade, False)
        self.assertIn("newer file", said)
        self.assertEqual((sha(source), self.shas(self.hold)), (sha(clip(NEWER).path), []))
        self.assertIsNone(self.replacer().drive.stopped())

    def test_an_upgrade_after_damage_was_found(self):
        """The put-back must expect the damaged file, not whatever is there by then."""
        source = self.put(ORIGINAL)
        self.swap(source, ORIGINAL)
        stat = os.stat(source)
        with open(source, "r+b") as fh:
            fh.seek(stat.st_size // 2)
            fh.write(bytes(64))
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.time += DAY
        tool = self.replacer()
        real = tool.drive.trouble

        def trouble(reason):
            if not tool.drive.stopped():
                self.upgrade(source)
            return real(reason)
        tool.drive.trouble = trouble
        with self.assertRaises(DriveTrouble):
            tool.finish_held(dry_run=False)
        self.replacer().drive.clear(dry_run=False)
        self.newer_wins(source)

    def test_killed_right_after_the_original_was_linked_back(self):
        """Then an upgrade lands. The hidden link must not stay behind for ever."""
        for tidy in ("recover", "finish_held"):
            with self.subTest(tidy):
                source = self.put(ORIGINAL)
                self.swap(source, ORIGINAL)
                stat = os.stat(source)
                with open(source, "r+b") as fh:
                    fh.seek(stat.st_size // 2)
                    fh.write(bytes(64))
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.time += DAY
                stop = self.replacer(on_step=lambda s: s == "original linked" and os.kill(os.getpid(), signal.SIGKILL))
                self.assertEqual(wait(in_child(lambda: stop.finish_held(dry_run=False))), -signal.SIGKILL)
                self.upgrade(source)
                self.assertEqual(len(self.visible()), 2)
                self.replacer().drive.clear(dry_run=False)
                getattr(self.replacer(), tidy)(dry_run=False)
                self.assertEqual(self.visible(), ["movies/Film.mkv"])
                if tidy == "recover":
                    self.newer_wins(source)
                self.assertEqual((sha(source), self.shas(self.hold)), (sha(clip(NEWER).path), []))

    def test_a_hidden_file_that_nobody_else_has_is_kept(self):
        """The same leftover, but by now it's the last copy of the original."""
        source = self.put(ORIGINAL)
        held = self.swap(source, ORIGINAL).held
        os.rename(held, self.replacer().pending()[0].temp)
        source.unlink()
        self.replacer().recover(dry_run=False)
        self.assertEqual(self.visible(), [])
        self.held()


class Stopped(Exception):
    pass


class DuringTheRewrite(WithTorrents, Races):
    """The title is replaced while its new file is written, compared or read back."""

    def cut_off(self, film: Path) -> None:
        temp = self.lib / "incoming"
        temp.write_bytes(clip(NEWER).path.read_bytes()[:90_000])
        os.replace(temp, film)

    def at(self, step: str, happen):
        return lambda now: now == step and happen()

    def rewrite(self, *args, **kw) -> None:
        """A replaced title shows up as differences or as an error, depending on the moment."""
        try:
            result = self.swap(*args, **kw)
        except Refused as exc:
            raise Stopped from exc
        if result.differences:
            raise Stopped

    def original_is_kept(self, film: Path) -> None:
        self.assertEqual(self.shas(self.hold), [sha(clip(ORIGINAL).path)])
        said = self.later()
        self.assertRegex(said, "another file has taken its place, but .*Kept: ")
        self.assertEqual(self.shas(self.hold), [sha(clip(ORIGINAL).path)])
        film.unlink()
        self.replacer().decide(self.replacer().pending()[0].id, True, dry_run=False)
        self.assertEqual((sha(film), self.shas(self.hold)), (sha(clip(ORIGINAL).path), []))

    def test_a_cut_off_import(self):
        for step in ("linked", "tried", "prepared", "written", "compared", "verified"):
            with self.subTest(step):
                film = self.put(ORIGINAL)
                with self.assertRaises(Stopped):
                    self.rewrite(film, ORIGINAL, self.replacer(on_step=self.at(step, lambda: self.cut_off(film))))
                self.assertEqual(self.visible(), ["movies/Film.mkv"])
                self.original_is_kept(film)

    def test_a_cut_off_import_after_a_kill(self):
        for step in ("written", "verified"):
            with self.subTest(step):
                film = self.put(ORIGINAL)
                self.killed(film, ORIGINAL, step, lambda: self.cut_off(film))
                self.replacer().recover(dry_run=False)
                self.assertEqual(self.visible(), ["movies/Film.mkv"])
                self.original_is_kept(film)

    def test_the_torrent_goes_as_well(self):
        """The download was a second copy when the rewrite started. That says nothing about when it ends."""
        film = self.download(ORIGINAL, "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])

        def happen():
            (self.down / "film.mkv").unlink()
            self.fake.torrents.clear()
            self.cut_off(film)
        with self.assertRaises(Stopped):
            self.rewrite(film, ORIGINAL, self.replacer(self.qb, self.at("verified", happen)))
        self.original_is_kept(film)

    def test_a_good_upgrade(self):
        """The original goes once the newer file has been read, although nobody had measured it before."""
        film = self.put(ORIGINAL)
        with self.assertRaises(Stopped):
            self.rewrite(film, ORIGINAL, self.replacer(on_step=self.at("written", lambda: self.upgrade(film))))
        self.newer_wins(film)

    def test_our_link_stays_for_the_day_beside_the_torrent(self):
        """The torrent is removed with its files on the first day, and then the new file turns out damaged."""
        film, original = self.download(ORIGINAL, "film.mkv", "Film.mkv"), sha(clip(ORIGINAL).path)
        self.fake.add(A, ["film.mkv"])
        self.swap(film, ORIGINAL, self.replacer(self.qb))
        self.assertEqual((self.shas(self.hold), self.replacer(self.qb).pending()[0].torrent), ([original], A))
        self.fake.torrents.clear()
        (self.down / "film.mkv").unlink()
        stat = os.stat(film)
        with open(film, "r+b") as fh:
            fh.seek(stat.st_size // 2)
            fh.write(b"\0" * 64)
        os.utime(film, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaisesRegex(DriveTrouble, "back in its place"):
            self.finish()
        self.assertEqual(sha(film), original)

    def test_a_dry_run_leaves_nothing(self):
        film, held = self.put(ORIGINAL), []

        def happen():
            held.extend(p for p in self.hold.iterdir() if not p.name.startswith("."))
            self.cut_off(film)
        with self.assertRaises(Stopped):
            self.rewrite(film, ORIGINAL, self.replacer(on_step=self.at("written", happen)), dry_run=True)
        self.assertEqual((held, list(self.hold.iterdir()), self.replacer().pending()), ([], [], []))


class Owner(WithTorrents):
    def swapped(self, on_step=lambda s: None) -> Path:
        film = self.download(ORIGINAL, "film.mkv", "Film.mkv")
        self.fake.add(A, ["film.mkv"])
        self.swap(film, ORIGINAL, self.replacer(self.qb, on_step))
        return film

    def test_an_upgrade_under_another_name(self):
        """Never deleted by itself. discard lets our link go, and the torrent stays."""
        film = self.swapped()
        film.unlink()
        shutil.copyfile(clip(NEWER).path, film.with_name("Film.1080p.mkv"))
        self.finish()
        said = self.finish(30)[0]
        job = self.replacer(self.qb).pending()[0]
        self.assertRegex(said, f"restore with {job.id}, or discard")
        self.assertIn("would delete", self.replacer(self.qb).decide(job.id, False))
        self.assertIn("deleted", self.replacer(self.qb).decide(job.id, False, dry_run=False))
        self.assertEqual((self.finish(), self.fake.deleted, self.shas(self.hold)), ([], [], []))
        self.assertEqual(sha(self.down / "film.mkv"), sha(clip(ORIGINAL).path))

    def test_a_closed_episode_still_keeps_its_season_pack(self):
        episodes = [self.download(ORIGINAL, f"Season/e{n}.mkv", f"E{n}.mkv") for n in (1, 2)]
        self.fake.add(B, ["Season/e1.mkv", "Season/e2.mkv"])
        for e in episodes:
            self.replace(e)
        episodes[0].unlink()
        self.finish()
        job = next(j for j in self.replacer(self.qb).pending() if j.final == str(episodes[0]))
        self.replacer(self.qb).decide(job.id, False, dry_run=False)
        self.assertIn("e1.mkv isn't in the library", " ".join(self.finish()))
        self.assertEqual(self.fake.deleted, [])

    def test_an_episode_deleted_while_another_was_read(self):
        episodes = [self.download(ORIGINAL, f"Season/e{n}.mkv", f"E{n}.mkv") for n in (1, 2)]
        self.fake.add(B, ["Season/e1.mkv", "Season/e2.mkv"], "uploading")
        for e in episodes:
            self.replace(e)
        self.finish()
        self.fake.torrents[B]["state"] = "stoppedUP"
        real = SafeReplacer._must_stay

        def slow(*args):
            episodes[0].unlink(missing_ok=True)
            return real(*args)
        with mock.patch.object(SafeReplacer, "_must_stay", slow):
            self.assertIn("changed while", " ".join(self.finish()))
        self.assertEqual(self.fake.deleted, [])

    def torrent_gone(self, step: str) -> None:
        if step == "exchanged":  # leaves the original only in our hands
            (self.down / "film.mkv").unlink()
            self.fake.torrents.clear()

    def test_restore_when_the_torrent_went_during_the_swap(self):
        film = self.swapped(self.torrent_gone)
        film.unlink()
        said = self.finish()[0]
        job = self.replacer(self.qb).pending()[0]
        copy = next(self.hold.iterdir())
        self.assertIn(str(copy), said)
        self.assertIn(str(copy), self.replacer(self.qb).decide(job.id, True))
        self.replacer(self.qb).decide(job.id, True, dry_run=False)
        self.assertEqual((sha(film), list(self.hold.iterdir())), (sha(clip(ORIGINAL).path), []))

    def test_restore_a_newer_file_that_was_pushed_aside(self):
        """Two upgrades in a row, the last one deleted since. The first is all that is left."""
        film, times = self.download(ORIGINAL, "film.mkv", "Film.mkv"), []
        self.fake.add(A, ["film.mkv"])

        def land(name):
            os.replace(shutil.copy(clip(name).path, self.lib / "u"), film)
        real = SafeReplacer._unchanged

        def on_step(step):
            if step == "putting back" and not times:
                times.append(1)
                land("laced-5.1.mkv")
        with mock.patch.object(SafeReplacer, "_unchanged", lambda *a: (real(*a), land(NEWER))[0]):
            with self.assertRaises(Refused):
                self.swap(film, ORIGINAL, self.replacer(self.qb, on_step))
        film.unlink()
        copy = next(self.hold.glob("*-displaced-*"))
        self.assertIn(str(copy), self.finish()[0])
        next(p for p in self.hold.iterdir() if p != copy).unlink()  # with the original there, that would be restored
        job = self.replacer(self.qb).pending()[0]
        self.assertIn(str(copy), self.replacer(self.qb).decide(job.id, True, dry_run=False))
        self.assertEqual((sha(film), list(self.hold.iterdir()), self.replacer(self.qb).pending()),
                         (sha(clip(NEWER).path), [], []))


if __name__ == "__main__":
    unittest.main()
