"""Another file lands under the title's name at the worst moment, a copy turns out to be bad, the clock or the
journal is wrong. The newer file always wins, and no last good copy is ever deleted."""
import errno
import os
import shutil
import signal
import unittest
from pathlib import Path
from unittest import mock

from contract import media
from contract.interfaces import DriveTrouble
from contract.record import Fingerprint

from . import replacer as module
from .drive import Drive
from .fixtures import _CACHE, AnyDrive, Library, additions, clip, decodes, sha
from .replacer import Refused, SafeReplacer
from .test_crash import in_child, wait

DAY = 24 * 3600


class Races(Library):
    def upgrade(self, name: Path, source: str = "5.1.mkv") -> None:
        """As Sonarr does it: copied next to the library, then renamed over the old file."""
        temp = self.lib / "incoming"
        shutil.copyfile(clip(source).path, temp)
        os.replace(temp, name)

    def after(self, method: str, happen):
        """`happen` right after one of SafeReplacer's own checks has passed."""
        real = getattr(SafeReplacer, method)

        def checked(*args):
            result = real(*args)
            happen()
            return result
        return mock.patch.object(SafeReplacer, method, staticmethod(checked) if method == "_good" else checked)

    def killed(self, source: Path, name: str, step: str, also=lambda: None) -> None:
        def on_step(at):
            if at == step:
                also()
                os.kill(os.getpid(), signal.SIGKILL)
        additions(name)
        self.assertEqual(wait(in_child(lambda: self.swap(source, name, self.replacer(on_step=on_step)))), -signal.SIGKILL)

    def later(self) -> str:
        self.time += DAY
        return " ".join(self.replacer().finish_held(dry_run=False))

    def shas(self, folder: Path) -> list[str]:
        return [sha(p) for p in sorted(folder.rglob("*")) if p.is_file()]

    def newer_wins(self, source: Path, name: str = "stereo.mkv", newer: str = "5.1.mkv") -> None:
        """The newer file is alone in the library; ours is gone; the original waits until the newer was read."""
        self.assertEqual(self.visible(), [f"movies/{source.name}"])
        self.assertEqual(sha(source), sha(clip(newer).path))
        self.assertEqual(self.shas(self.hold), [sha(clip(name).path)])
        self.assertIn("newer file", self.later())
        self.assertEqual((sha(source), self.shas(self.hold), self.replacer().pending()), (sha(clip(newer).path), [], []))


class Upgrades(Races):
    def test_between_the_last_check_and_the_swap(self):
        source = self.put("stereo.mkv")
        with self.after("_unchanged", lambda: self.upgrade(source)), self.assertRaisesRegex(Refused, "last moment"):
            self.swap(source, "stereo.mkv")
        self.newer_wins(source)

    def test_while_recover_reads_the_new_file(self):
        source = self.put("stereo.mkv")
        self.killed(source, "stereo.mkv", "recorded")
        with self.after("_good", lambda: self.upgrade(source)):
            self.replacer().recover(dry_run=False)
        self.newer_wins(source)

    def test_while_the_original_is_read_to_be_put_back(self):
        source = self.put("stereo.mkv")
        self.swap(source, "stereo.mkv")
        self.damage(source)
        self.time += DAY
        with self.after("_good", lambda: self.upgrade(source)), self.assertRaises(DriveTrouble):
            self.replacer().finish_held(dry_run=False)
        self.replacer().drive.clear(dry_run=False)
        self.newer_wins(source)

    def damage(self, path: Path) -> None:
        stat = os.stat(path)
        with open(path, "r+b") as fh:
            fh.seek(stat.st_size // 2)
            fh.write(bytes(64))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    def test_still_being_written(self):
        """What the other program writes after our swap still ends up in its file."""
        source, open_files = self.put("stereo.mkv"), []

        def land():
            self.upgrade(source)
            open_files.append(open(source, "ab"))

        with self.after("_unchanged", land), self.assertRaises(Refused):
            self.swap(source, "stereo.mkv")
        with open_files[0] as fh:
            fh.write(b"the rest")
        self.assertTrue(source.read_bytes().endswith(b"the rest"))

    def test_written_into_the_original_itself(self):
        source = self.put("stereo.mkv")

        def grow():
            with open(source, "ab") as fh:
                fh.write(b"more")

        with self.after("_unchanged", grow), self.assertRaises(Refused):
            self.swap(source, "stereo.mkv")
        self.assertTrue(source.read_bytes().endswith(b"more"))

    def test_two_in_a_row(self):
        """The second lands while the first is being put back. The newest gets the name; the other is kept."""
        source, times = self.put("stereo.mkv"), []

        def on_step(step):
            if step == "putting back" and not times:
                times.append(1)
                self.upgrade(source, "laced-5.1.mkv")

        with self.after("_unchanged", lambda: self.upgrade(source)), self.assertRaises(Refused):
            self.swap(source, "stereo.mkv", self.replacer(on_step=on_step))
        self.assertEqual((sha(source), self.visible()), (sha(clip("laced-5.1.mkv").path), ["movies/Film.mkv"]))
        self.assertEqual(set(self.shas(self.hold)), {sha(clip(n).path) for n in ("stereo.mkv", "5.1.mkv")})
        self.assertIn("newer file", self.later())
        self.assertEqual((self.shas(self.hold), self.replacer().pending()), ([], []))

    def test_killed_with_the_newer_file_in_our_hands(self):
        for name, step in (("stereo.mkv", "exchanged"), ("stereo.mkv", "putting back"), ("stereo.avi", "moved aside")):
            with self.subTest(step):
                source = self.put(name)
                with self.after("_unchanged", lambda: self.upgrade(source)):
                    self.killed(source, name, step)
                self.replacer().recover(dry_run=False)
                self.assertEqual(self.visible(), [f"movies/{source.name}"])
                self.assertEqual(sha(source), sha(clip("5.1.mkv").path))
                self.assertEqual(self.shas(self.hold), [sha(clip(name).path)])
                shutil.rmtree(self.root)
                shutil.rmtree(self.state)
                self.lay_out(self.root)

    def test_deleted_at_the_last_moment(self):
        """Not brought back, neither as it was nor as ours. The original is kept for the owner to decide."""
        for name in ("stereo.mkv", "stereo.avi"):
            with self.subTest(name):
                source = self.put(name)
                with self.after("_unchanged", source.unlink), self.assertRaises(Refused):
                    self.swap(source, name)
                self.assertEqual((self.visible(), self.shas(self.hold)), ([], [sha(clip(name).path)]))
                self.assertIn("missing", self.later())
                self.replacer().decide(self.replacer().pending()[0].id, True, dry_run=False)
                self.assertEqual((sha(source), self.shas(self.hold)), (sha(clip(name).path), []))
                source.unlink()

    def test_an_avi_upgraded_after_the_mkv_appeared(self):
        source = self.put("stereo.avi")

        def on_step(step):
            if step == "mkv linked":
                self.upgrade(source, "laced-stereo.mkv")  # the content is what counts here, not its type

        with self.assertRaises(Refused):
            self.swap(source, "stereo.avi", self.replacer(on_step=on_step))
        self.assertEqual((self.visible(), sha(source)), (["movies/Film.avi"], sha(clip("laced-stereo.mkv").path)))
        self.assertEqual(self.shas(self.hold), [sha(clip("stereo.avi").path)])

    def test_a_filesystem_without_an_exchange(self):
        source, steps = self.put("stereo.mkv"), []
        with mock.patch.object(module, "exchange", side_effect=OSError(errno.EINVAL, "Invalid argument")):
            with self.assertRaisesRegex(Refused, "exchange"):
                self.swap(source, "stereo.mkv", self.replacer(on_step=steps.append))
        self.assertNotIn("written", steps)
        self.assertEqual((sha(source), self.shas(self.hold), self.replacer().pending()), (sha(clip("stereo.mkv").path), [], []))


class NewerFiles(Races):
    """A day after the swap another file has the name. Is it good enough to let the original go?"""

    def judge(self, make) -> str:
        source = self.put("stereo.mkv")
        self.swap(source, "stereo.mkv")
        temp = self.lib / "incoming.mkv"
        make(source.read_bytes(), temp)
        os.replace(temp, source)
        said = self.later()
        self.assertEqual(self.shas(self.hold), [sha(clip("stereo.mkv").path)], said)
        return said

    def test_cut_off(self):
        for part in (0.55, 0.9):
            with self.subTest(part):
                self.assertRegex(self.judge(lambda data, temp: temp.write_bytes(data[:int(len(data) * part)])),
                                 "stops after|can't be read")
                self.replacer().decide(self.replacer().pending()[0].id, False, dry_run=False)

    def test_shorter(self):
        self.assertIn("stops after", self.judge(lambda data, temp: media.run(
            ["ffmpeg", "-v", "error", "-i", clip("stereo.mkv").path, "-t", "4", "-map", "0:v", "-map", "0:a", "-c", "copy",
             temp])))

    def test_damaged_in_the_middle(self):
        def scribble(data, temp):
            half = len(data) // 2
            temp.write_bytes(data[:half] + os.urandom(20000) + data[half + 20000:])
        self.assertIn("without errors", self.judge(scribble))


class Checks(Races):
    """Each safeguard on its own, with nothing but the code under test keeping a second copy."""

    def big(self) -> Path:
        """Big enough to have parts that the quick fingerprint doesn't look at."""
        ready = _CACHE / "big.mkv"
        if not ready.exists():
            (_CACHE / "extra.bin").write_bytes(os.urandom(6_000_000))
            media.run(["mkvmerge", "-q", "-o", ready, "--attachment-mime-type", "application/octet-stream", "--attach-file",
                       _CACHE / "extra.bin", clip("stereo.mkv").path])
        path = self.lib / "movies" / "Film.mkv"
        shutil.copyfile(ready, path)
        return path

    def rot(self, path: Path) -> None:
        """One changed byte that the size, the time and the quick fingerprint all miss."""
        stat, quick = os.stat(path), Fingerprint.of(path)
        with open(path, "r+b") as fh:
            fh.seek(stat.st_size // 2)
            byte = fh.read(1)
            fh.seek(-1, 1)
            fh.write(bytes([byte[0] ^ 1]))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(Fingerprint.of(path), quick)

    def test_recover_reads_the_new_file_in_full(self):
        source = self.big()
        whole = sha(source)
        self.killed(source, "stereo.mkv", "recorded")
        self.rot(next(source.parent.glob(".clean-audio-*.tmp")))
        self.assertIn("undone", self.replacer().recover(dry_run=False)[0])
        self.assertEqual((sha(source), self.shas(self.hold)), (whole, []))

    def test_a_day_later_the_new_file_is_read_in_full(self):
        source = self.big()
        whole = sha(source)
        self.swap(source, "stereo.mkv")
        self.rot(source)
        with self.assertRaisesRegex(DriveTrouble, "back in its place"):
            self.later()
        self.assertEqual(sha(source), whole)

    def test_recover_needs_a_second_copy_of_the_original(self):
        source = self.put("stereo.mkv")
        self.killed(source, "stereo.mkv", "recorded")
        next(self.hold.iterdir()).unlink()
        self.assertIn("undone", self.replacer().recover(dry_run=False)[0])
        self.assertEqual((sha(source), self.visible()), (sha(clip("stereo.mkv").path), ["movies/Film.mkv"]))

    def test_recover_after_the_original_changed(self):
        source = self.put("stereo.mkv")
        self.killed(source, "stereo.mkv", "recorded")
        self.upgrade(source)
        os.link(source, self.root / "seeding")  # as Sonarr imports a download
        steps = []
        self.replacer(on_step=steps.append).recover(dry_run=False)
        self.assertNotIn("exchanged", steps)  # seen beforehand, so the newer file never leaves its name
        self.newer_wins(source)

    def test_undo_keeps_the_original_when_another_file_has_the_name(self):
        source = self.put("stereo.mkv")
        with self.assertRaises(Refused):
            self.swap(source, "stereo.mkv", self.replacer(on_step=lambda s: s == "linked" and self.upgrade(source)))
        self.newer_wins(source)

    def test_an_upgrade_before_the_swap_is_seen_in_time(self):
        source, steps = self.put("stereo.mkv"), []

        def on_step(step):
            steps.append(step)
            if step == "recorded":
                self.upgrade(source)
        with self.assertRaisesRegex(Refused, "newer file stays"):
            self.swap(source, "stereo.mkv", self.replacer(on_step=on_step))
        self.assertNotIn("exchanged", steps)
        self.newer_wins(source)

    def test_replaced_while_it_was_linked(self):
        """The link then holds the newer file. The caller must not record anything."""
        source = self.put("stereo.mkv")
        with self.assertRaisesRegex(Refused, "being linked"):
            self.swap(source, "stereo.mkv", self.replacer(on_step=lambda s: s == "link planned" and self.upgrade(source)))
        self.assertEqual((self.saved, sha(source)), ([], sha(clip("5.1.mkv").path)))

    def test_the_drive_is_checked_again_before_the_swap(self):
        source = self.put("stereo.mkv")

        def errors(step):
            if step == "verified":
                self.errors.now["counters"]["filesystem errors"] = 3
        with self.assertRaisesRegex(DriveTrouble, "3 new filesystem errors"):
            self.swap(source, "stereo.mkv", self.replacer(on_step=errors))
        self.assertEqual((sha(source), self.saved), (sha(clip("stereo.mkv").path), []))

    def test_the_drive_is_still_there_at_the_swap(self):
        source, tool = self.put("stereo.mkv"), self.replacer()
        tool.step = lambda s: s == "recorded" and setattr(tool.drive, "identity", lambda: ["another disk"])
        with self.assertRaisesRegex(DriveTrouble, "another disk"):
            self.swap(source, "stereo.mkv", tool)
        self.assertEqual(sha(source), sha(clip("stereo.mkv").path))

    def test_a_torrent_is_no_second_copy_unless_it_shares_the_storage(self):
        source = self.put("stereo.mkv")
        claims = mock.Mock(copy_of=lambda path: "a" * 40)
        self.assertEqual(sha(self.swap(source, "stereo.mkv", self.replacer(claims)).held), sha(clip("stereo.mkv").path))

    def test_a_link_that_cannot_reach_the_holding_folder(self):
        source, steps = self.put("stereo.mkv"), []
        for dry_run in (True, False):
            with mock.patch.object(module.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
                with self.assertRaisesRegex(Refused, "can't be linked"):
                    self.swap(source, "stereo.mkv", self.replacer(on_step=steps.append), dry_run=dry_run)
        self.assertNotIn("written", steps)
        self.assertEqual((list(self.hold.iterdir()), self.replacer().pending(), self.replacer().drive.stopped()), ([], [], None))

    def test_a_real_run_needs_the_drive_in_the_config(self):
        source = self.put("stereo.mkv")
        plain = SafeReplacer(self.cfg, drive=Drive(self.cfg, errors=self.errors))
        for act in (lambda: self.swap(source, "stereo.mkv", plain), lambda: plain.strip(source, dry_run=False),
                    lambda: plain.recover(dry_run=False), lambda: plain.finish_held(dry_run=False),
                    lambda: plain.decide("x", True, dry_run=False)):
            with self.assertRaisesRegex(Refused, "drive_uuid"):
                act()
        self.assertEqual(sha(source), sha(clip("stereo.mkv").path))
        self.assertFalse(self.swap(source, "stereo.mkv", plain, dry_run=True).differences)

    def test_a_film_track_that_starts_with_clean_is_kept(self):
        source = self.lib / "movies" / "Film.mkv"
        media.run(["mkvmerge", "-q", "-o", source, "--language", "1:mis", "--track-name", "1:Cleaned-up commentary",
                   "--default-track-flag", "1:no", clip("stereo.mkv").path])
        before = sha(source)
        with self.assertRaisesRegex(Refused, "already uses"):
            self.swap(source, "stereo.mkv")
        with self.assertRaisesRegex(Refused, "no clean tracks"):
            self.replacer().strip(source, dry_run=False)
        with self.assertRaisesRegex(Refused, "is called Clean"):
            self.swap(source, "stereo.mkv", code="qaa", title="Clean-ish")
        self.assertEqual(sha(source), before)


class ClockAndJournal(Races):
    def test_a_clock_that_jumps(self):
        """Wrong at the swap, put right later: the uptime says that hardly any time has passed."""
        source, up = self.put("stereo.mkv"), [50.0]

        def tool():
            return SafeReplacer(self.cfg, clock=lambda: self.time, uptime=lambda: ["boot", up[0]],
                                drive=AnyDrive(self.cfg, errors=self.errors))
        self.time = 1000.0
        self.swap(source, "stereo.mkv", tool())
        self.time, up[0] = 1.8e9, 60.0
        self.assertEqual((tool().finish_held(dry_run=False), len(self.shas(self.hold))), ([], 1))
        self.time, up[0] = 500.0, 60.0 + DAY
        self.assertIn("correct", tool().finish_held(dry_run=False)[0])

    def test_a_clock_that_goes_back_over_a_restart(self):
        source, boot = self.put("stereo.mkv"), ["one", 50.0]

        def tool():
            return SafeReplacer(self.cfg, clock=lambda: self.time, uptime=lambda: list(boot),
                                drive=AnyDrive(self.cfg, errors=self.errors))
        self.time = 1.8e9
        self.swap(source, "stereo.mkv", tool())
        self.time, boot[:] = 1000.0, ["two", 5.0]
        self.assertEqual(tool().finish_held(dry_run=False), [])
        self.time, boot[1] = self.time + DAY, 5.0 + DAY
        self.assertIn("correct", tool().finish_held(dry_run=False)[0])

    def test_a_journal_entry_that_cannot_be_read(self):
        bad, good = self.put("stereo.mkv", "Bad.mkv"), self.put("stereo.mkv", "Good.mkv")
        held = self.swap(bad, "stereo.mkv").held
        entry = next((self.state / "jobs").glob("[!.]*.json"))
        self.swap(good, "stereo.mkv")
        entry.write_text(entry.read_text()[:40])
        self.assertIn("can't be read", self.replacer().recover(dry_run=False)[0])
        said = self.later()
        self.assertIn(f"{entry.stem} can't be read", said)
        self.assertIn("Good.mkv: read back in full and correct", said)  # the others go on
        self.assertEqual(list(self.hold.iterdir()), [held])
        with self.assertRaisesRegex(Refused, "by hand"):
            self.replacer().decide(entry.stem, True)
        self.assertIn("would delete", self.replacer().decide(entry.stem, False))
        self.assertTrue(held.exists())
        self.replacer().decide(entry.stem, False, dry_run=False)
        self.assertEqual((held.exists(), self.replacer().recover(dry_run=False)), (False, []))
        self.assertTrue(decodes(bad))


if __name__ == "__main__":
    unittest.main()
