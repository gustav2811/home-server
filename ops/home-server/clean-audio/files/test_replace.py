"""The swap itself, the day after, undo, and everything that can change in between."""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from contract import job
from contract.interfaces import Busy, DriveTrouble, PipelineResult
from contract.record import PROCESSING, READY, Fingerprint, Store, TitleRecord, Transcript

from . import mux, replacer as module
from .fixtures import Library, additions, clip, lag, sha
from .replacer import Refused, SafeReplacer

DAY = 24 * 3600


class Swap(Library):
    def test_mkv_and_mp4(self):
        for name in ("5.1.mkv", "stereo.mp4"):
            with self.subTest(name):
                source = self.put(name)
                os.chmod(source, 0o640)
                os.chown(source, 1234, 2345)
                os.utime(source, (1e9, 1e9))
                before = sha(source)
                seen = []

                def save(path, mark):
                    seen.append((path, mark, sha(source) == before))  # called while the original is still in place

                result = self.replacer().replace(source, additions(name), Fingerprint.of(source), save, dry_run=False)
                self.assertEqual((result.path, result.differences, result.dry_run), (source, [], False))
                self.assertEqual(seen, [(source, result.output, True)])
                self.assertTrue(result.output.matches(source, full=True))
                self.assertEqual(sha(result.held), before)
                self.assertComplete(clip(name).path, source)
                stat = os.stat(source)
                self.assertEqual((stat.st_mode & 0o777, stat.st_uid, stat.st_gid), (0o640, 1234, 2345))
                self.assertGreater(stat.st_mtime, 1.7e9)  # new, so Jellyfin rereads the tracks
                self.assertEqual(self.visible(), [f"movies/{source.name}"])
                source.unlink()

    def test_the_other_link_never_changes(self):
        """A seeding download shares the original's storage."""
        source = self.put("stereo.mkv")
        seed = self.root / "download.mkv"
        os.link(source, seed)
        before, inode = sha(seed), os.stat(seed).st_ino
        self.swap(source, "stereo.mkv")
        self.assertEqual((sha(seed), os.stat(seed).st_ino), (before, inode))
        self.assertNotEqual(os.stat(source).st_ino, inode)

    def test_avi_becomes_mkv(self):
        source = self.put("stereo.avi")
        before = sha(source)
        result = self.swap(source, "stereo.avi")
        self.assertEqual(result.path, source.with_suffix(".mkv"))
        self.assertEqual(self.saved[0][0], result.path)
        self.assertEqual(self.visible(), ["movies/Film.mkv"])
        self.assertEqual(sha(result.held), before)
        self.assertComplete(clip("stereo.avi").path, result.path)

    def test_avi_beside_an_unrelated_mkv(self):
        source, other = self.put("stereo.avi"), self.put("stereo.mkv")
        with self.assertRaisesRegex(Refused, "already exists"):
            self.swap(source, "stereo.avi")
        other.unlink()

        def late(step):  # it turns up while we work
            if step == "recorded":
                shutil.copy(clip("stereo.mkv").path, other)

        with self.assertRaisesRegex(Refused, "last moment"):
            self.swap(source, "stereo.avi", self.replacer(on_step=late))
        self.replacer().recover(dry_run=False)
        self.assertEqual((sha(source), sha(other)), (sha(clip("stereo.avi").path), sha(clip("stereo.mkv").path)))
        self.assertEqual(self.replacer().pending(), [])

    def test_dry_run_checks_everything_and_changes_nothing(self):
        source = self.put("stereo.mkv")
        before = (sha(source), os.stat(source).st_mtime_ns, os.stat(source).st_nlink)
        result = self.swap(source, "stereo.mkv", dry_run=True)
        self.assertTrue(result.dry_run and result.output.sha256 and not result.held and not result.differences)
        self.assertEqual((sha(source), os.stat(source).st_mtime_ns, os.stat(source).st_nlink), before)
        self.assertEqual((self.saved, self.visible(), list(self.hold.iterdir()), self.replacer().pending()),
                         ([], ["movies/Film.mkv"], [], []))

    def test_differences_refuse_the_swap(self):
        source = self.put("stereo.mkv")
        real = mux.write

        def lossy(old, adds, prepared, temp, kind, dropped, work):
            real(old, adds, prepared, temp, kind, dropped, work)
            subprocess.run(["mkvpropedit", "-q", str(temp), "--edit", "track:a1", "--set", "flag-default=0"], check=True)
            return ""

        mux.write = lossy
        self.addCleanup(setattr, mux, "write", real)
        result = self.swap(source, "stereo.mkv")
        self.assertTrue(any("default" in d for d in result.differences))
        self.assertEqual((sha(source), self.saved, list(self.hold.iterdir()), self.visible()),
                         (sha(clip("stereo.mkv").path), [], [], ["movies/Film.mkv"]))

    def test_an_upgrade_at_any_moment_wins(self):
        for when in ("prepared", "compared", "link planned", "linked", "recorded"):
            with self.subTest(when):
                source = self.put("stereo.mkv")

                def upgrade(step):
                    if step == when:
                        os.replace(shutil.copy(clip("5.1.mkv").path, self.lib / "upgrade"), source)

                with self.assertRaises(Refused):
                    self.swap(source, "stereo.mkv", self.replacer(on_step=upgrade))
                self.assertEqual(sha(source), sha(clip("5.1.mkv").path))
                self.replacer().recover(dry_run=False)
                self.time += DAY  # a copy of the older file may stay until the newer one has been read
                self.replacer().finish_held(dry_run=False)
                self.assertEqual((self.replacer().pending(), list(self.hold.iterdir())), ([], []))

    def test_a_raising_record_stops_the_swap(self):
        source = self.put("stereo.mkv")

        def fail(path, mark):
            raise RuntimeError("no room for the record")

        with self.assertRaisesRegex(RuntimeError, "no room"):
            self.replacer().replace(source, additions("stereo.mkv"), Fingerprint.of(source), fail, dry_run=False)
        self.assertEqual((sha(source), self.replacer().pending(), list(self.hold.iterdir()), self.visible()),
                         (sha(clip("stereo.mkv").path), [], [], ["movies/Film.mkv"]))

    def test_a_busy_lock_is_no_failure(self):
        source, tool = self.put("stereo.mkv"), self.replacer()
        with tool._lock():
            for act in (lambda: self.swap(source, "stereo.mkv"), lambda: self.replacer().recover(),
                        lambda: self.replacer().finish_held()):
                with self.assertRaises(Busy):
                    act()

    def test_refusals(self):
        source = self.put("stereo.mkv")
        with self.assertRaisesRegex(Refused, "no longer the file"):
            self.replacer().replace(source, additions("stereo.mkv"), Fingerprint(1, "x"), self.save, dry_run=False)
        link = source.with_name("Link.mkv")
        link.symlink_to(source)
        with self.assertRaisesRegex(Refused, "ordinary"):
            self.swap(link, "stereo.mkv")
        outside = shutil.copy(source, self.root / "outside.mkv")
        with self.assertRaisesRegex(Refused, "isn't in the library"):
            self.swap(outside, "stereo.mkv")
        for bad in (None, str(self.lib / "holding"), str(self.root)):
            with self.subTest(bad), self.assertRaises(Refused):
                SafeReplacer({**self.cfg, "holding_dir": bad})
        first = self.replacer()
        with first._lock(), self.assertRaises(Busy):
            self.replacer().finish_held()
        media_with_mis = self.lib / "movies" / "Mis.mkv"
        subprocess.run(["mkvmerge", "-q", "-o", media_with_mis, "--language", "1:mis", source], check=True)
        with self.assertRaisesRegex(Refused, "already uses"):
            self.swap(media_with_mis, "stereo.mkv")
        self.assertEqual(self.replacer().pending(), [])

    def test_a_missing_tool_leaves_the_original(self):
        source = self.put("stereo.mkv")
        path, os.environ["PATH"] = os.environ["PATH"], str(self.tmp)
        try:
            with self.assertRaisesRegex(Exception, "not installed"):
                self.swap(source, "stereo.mkv")
        finally:
            os.environ["PATH"] = path
        self.assertEqual(self.replacer().pending(), [])


class DayAfter(Library):
    def later(self, days=1.0, dry_run=False):
        self.time += days * DAY
        return self.replacer().finish_held(dry_run=dry_run)

    def swapped(self, name="stereo.mkv"):
        source = self.put(name)
        return source, self.swap(source, name).held

    def test_the_original_goes_after_a_day_and_not_before(self):
        source, held = self.swapped()
        self.assertEqual((self.later(0.9), held.exists()), ([], True))
        self.assertIn("would", self.later(0.2, dry_run=True)[0])
        self.assertTrue(held.exists())
        self.assertIn("correct", self.later(0)[0])
        self.assertEqual((held.exists(), self.replacer().pending(), self.later()), (False, [], []))
        self.assertComplete(clip("stereo.mkv").path, source)

    def test_a_damaged_new_file_is_put_back_and_everything_stops(self):
        for name in ("stereo.mkv", "stereo.avi"):
            with self.subTest(name):
                source, held = self.swapped(name)
                new = source.with_suffix(".mkv")
                stat = os.stat(new)
                with open(new, "r+b") as fh:  # as bit rot would: the size and time stay the same
                    fh.seek(stat.st_size // 3)
                    byte = fh.read(1)
                    fh.seek(-1, 1)
                    fh.write(bytes([byte[0] ^ 1]))
                os.utime(new, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.assertIn("damaged", self.later(dry_run=True)[0])
                with self.assertRaisesRegex(DriveTrouble, "back in its place"):
                    self.later()
                self.assertEqual((sha(source), self.visible()), (sha(clip(name).path), [f"movies/{source.name}"]))
                self.assertFalse(held.exists())
                with self.assertRaises(DriveTrouble):
                    self.swap(source, name)
                self.replacer().drive.clear(dry_run=False)
                source.unlink()

    def test_a_missing_new_file_waits_for_the_owner(self):
        source, held = self.swapped()
        source.unlink()  # the family may have deleted the title
        self.assertIn("missing", self.later()[0])
        self.assertEqual((source.exists(), held.exists()), (False, True))
        held_job = self.replacer().pending()[0]
        self.assertIn("would put", self.replacer().decide(held_job.id, True))
        self.assertFalse(source.exists())
        self.replacer().decide(held_job.id, True, dry_run=False)
        self.assertEqual((sha(source), held.exists(), self.replacer().pending()), (sha(clip("stereo.mkv").path), False, []))

    def test_the_owner_lets_the_original_go(self):
        source, held = self.swapped()
        source.unlink()
        self.later()
        self.replacer().decide(self.replacer().pending()[0].id, False, dry_run=False)
        self.assertEqual((held.exists(), self.replacer().pending()), (False, []))

    def test_a_file_changed_by_someone_else_is_reported(self):
        source, held = self.swapped()
        with open(source, "ab") as fh:
            fh.write(b"x")
        self.assertIn("someone changed", self.later()[0])
        self.assertTrue(held.exists())

    def test_an_upgrade_meanwhile(self):
        source, held = self.swapped()
        os.replace(shutil.copy(clip("5.1.mkv").path, self.lib / "u"), source)
        self.assertIn("newer file", self.later()[0])
        self.assertEqual((sha(source), held.exists(), self.replacer().pending()), (sha(clip("5.1.mkv").path), False, []))

    def test_a_broken_upgrade_keeps_the_original(self):
        source, held = self.swapped()
        (self.lib / "u").write_bytes(b"not a film" * 1000)
        os.replace(self.lib / "u", source)
        self.assertIn("can't be read", self.later()[0])
        self.assertTrue(held.exists())

    def test_renamed_by_sonarr(self):
        source, held = self.swapped()
        source.rename(source.with_name("New name.mkv"))
        self.assertIn("correct", self.later()[0])
        self.assertFalse(held.exists())

    def test_a_second_rewrite_and_undo(self):
        """A redo replaces our earlier track. The true original stays until the last new file has been checked."""
        source, first = self.swapped()
        second = self.swap(source, "stereo.mkv", title="Clean version: heavily edited, about 3 gaps a minute.").held
        self.assertEqual(self.languages(source).count("mis"), 2)
        self.time += 0.5 * DAY
        third = self.replacer().strip(source, dry_run=False).held
        self.assertNotIn("mis", self.languages(source))
        self.assertComplete(clip("stereo.mkv").path, source)
        self.assertEqual(self.later(0.6), [])
        self.assertTrue(first.exists() and second.exists() and third.exists())
        self.assertEqual(len(self.later(0.5)), 1)
        self.assertEqual((list(self.hold.iterdir()), self.replacer().pending()), ([], []))
        with self.assertRaisesRegex(Refused, "no clean tracks"):
            self.replacer().strip(source, dry_run=False)

    def test_two_levels_side_by_side(self):
        source, _ = self.swapped()
        self.swap(source, "stereo.mkv", code="qaa")
        languages = self.languages(source)
        self.assertEqual((languages.count("mis"), languages.count("qaa")), (2, 2))
        self.assertLess(abs(lag(source, 0, 3)), 96)
        self.assertLess(abs(lag(source, 0, 4)), 96)


class WithTheJob(Library):
    """contract/job.py driving the swap, with a stand-in for the pipeline."""

    def process(self, source, title, kind, workdir):
        audio, srt = additions(source.name.replace("Film", "stereo"))
        record = TitleRecord(title, kind, PROCESSING, "v1", Fingerprint.of(source))
        return PipelineResult(record, Transcript(title, kind, record.source, 1.0, "en", None), audio.path, srt.path)

    def test_the_record_matches_the_file(self):
        store = Store(self.state)
        for name in ("stereo.mkv", "stereo.avi"):
            source = self.put(name)
            title = f"movies/{source.name}"
            self.assertIsNone(job.run_title(title, "film", self.cfg, store, self, self.replacer()).error)
            self.assertIsNone(store.load(title))
            made = job.run_title(title, "film", self.cfg, store, self, self.replacer(), dry_run=False)
            self.assertEqual((made.status, made.title), (READY, "movies/Film.mkv"), made.error)
            self.assertTrue(store.load("movies/Film.mkv").output.matches(self.lib / "movies/Film.mkv", full=True))
            source.with_suffix(".mkv").unlink()

    def test_a_crash_after_the_record_was_saved(self):
        """Until recover() finishes the swap, the record matches nothing on disk: hidden."""
        source, store = self.put("stereo.mkv"), Store(self.state)

        class Crash(BaseException):
            pass

        def die(step):
            if step == "recorded":
                raise Crash

        tool = self.replacer(on_step=die)
        tool._undo = lambda job: True  # a killed process doesn't tidy up
        with self.assertRaises(Crash):
            job.run_title("movies/Film.mkv", "film", self.cfg, store, self, tool, dry_run=False)
        self.assertFalse(store.load("movies/Film.mkv").output.matches(source))
        self.assertIn("finished", self.replacer().recover(dry_run=False)[0])
        self.assertTrue(store.load("movies/Film.mkv").output.matches(source))


class CommandLine(Library):
    def cli(self, *args, code=0):
        import json
        config = self.tmp / "config.json"
        config.write_text(json.dumps({k: self.cfg[k] for k in ("library_root", "state_dir", "holding_dir", "files")}))
        res = subprocess.run([sys.executable, "-m", "files", "--config", config, *map(str, args)], capture_output=True,
                             text=True, cwd=Path(module.__file__).parent.parent)
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        return res.stdout + res.stderr

    def test_dry_by_default(self):
        source = self.put("stereo.mkv")
        audio, srt = additions("stereo.mkv")
        add = ("add", source, "--audio", audio.path, "--srt", srt.path)
        self.assertIn("dry run", self.cli(*add))
        self.assertEqual(sha(source), sha(clip("stereo.mkv").path))
        self.assertIn("drive_uuid", self.cli(*add, "--apply", code=1))
        self.assertIn("unchanged", self.cli("verify", source, source))
        self.assertIn("track", self.cli("verify", source, clip("5.1.mkv").path, code=1))
        self.assertIn("nothing to do", self.cli("finish"))
        self.assertIn("no clean tracks", self.cli("strip", source, code=1))


if __name__ == "__main__":
    unittest.main()
