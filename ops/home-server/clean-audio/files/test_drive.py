"""A real ext4 filesystem on a loop device that fills up, disappears, or loses its power at each step.

Those need root and a loop device, and skip without them. The rules of the drive check run everywhere.
"""
import errno
import fcntl
import os
import shutil
import struct
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from contract.interfaces import DriveTrouble

from . import drive as module, tools
from .drive import Drive, KernelErrors
from .fixtures import Library, clip, sha

EXT4_SHUTDOWN, NO_FLUSH = 0x8004587D, 2  # every read and write fails from here on; unsynced data is lost


def sh(*cmd) -> str:
    return subprocess.run([str(c) for c in cmd], check=True, capture_output=True, text=True).stdout.strip()


class Checks(Library):
    def drive(self) -> Drive:
        return Drive(self.cfg, errors=self.errors, clock=lambda: self.time, by_uuid=self.tmp / "by-uuid")

    def stops(self, words: str) -> None:
        with self.assertRaisesRegex(DriveTrouble, words):
            self.drive().check()
        with self.assertRaisesRegex(DriveTrouble, "stopped earlier"):  # and stays stopped, even if it looks fine
            Drive({**self.cfg, "files": {**self.cfg["files"], "min_free_gb": 0}}, errors=self.errors).check()
        self.assertIn("would clear", self.drive().clear()[0])
        self.assertIsNotNone(self.drive().stopped())
        self.drive().clear(dry_run=False)
        self.assertIsNone(self.drive().stopped())

    def test_fine(self):
        self.drive().check(1000)
        self.assertEqual(self.drive().report()[0], "the drive is fine")
        self.assertTrue(any("drive_uuid" in ln for ln in self.drive().report()))

    def test_room(self):
        self.cfg["files"]["min_free_gb"] = 10 ** 7
        self.stops("not enough room")
        self.drive().check(None)  # tidying up is allowed on a full drive

    def test_errors_since_the_last_good_check(self):
        self.errors.now["counters"]["device errors"] = 7
        self.drive().check()  # the first check sets the starting point
        self.drive().check()
        self.errors.now["counters"]["device errors"] = 9
        self.stops("2 new device errors")
        self.drive().check()
        self.errors.now["counters"]["device errors"] = 0
        self.stops("reconnected")
        self.errors.now["seq"] = 2
        self.stops("went away and came back")
        self.errors.now.update(boot="other", seq=1)
        self.drive().check()  # numbers start again after a reboot
        self.errors.lines = ["usb 2-1: USB disconnect, device number 5"]
        self.stops("USB disconnect")

    def test_an_unreadable_log_stops_only_a_configured_drive(self):
        self.errors.now["counters"], self.errors.lines = {}, None
        self.drive().check()
        self.right_uuid()
        self.stops("neither the kernel log")

    def right_uuid(self):
        """Files have no block device to point at, so stand one in."""
        self.cfg["files"]["drive_uuid"] = "U"
        real = os.stat

        def stat(path, *a, **kw):
            if str(path).endswith("by-uuid/U"):
                return mock.Mock(st_rdev=real(self.lib).st_dev)
            return real(path, *a, **kw)

        patch = mock.patch.object(module.os, "stat", stat)
        patch.start()
        self.addCleanup(patch.stop)

    def test_wrong_or_missing_drive(self):
        self.cfg["files"]["drive_uuid"] = "MISSING"
        with self.assertRaisesRegex(DriveTrouble, "can't be read"):
            self.drive().check()
        self.assertIn("not cleared", self.drive().clear(dry_run=False)[0])
        self.assertIsNotNone(self.drive().stopped())
        self.cfg["files"].update(drive_uuid=None, drive_device="/dev/null")
        self.assertIn("wrong disk", " ".join(self.drive().identity()))

    def test_kernel_log_lines(self):
        """Only trouble, and only this drive's, by its name or its USB port."""
        source = KernelErrors()
        log = "\n".join(["t kernel: usb 2-1: USB disconnect, device number 5",
                         "t kernel: usb 2-4: USB disconnect, device number 6",
                         "t kernel: blk_update_request: I/O error, dev sdb, sector 1",
                         "t kernel: EXT4-fs error (device sdb1): ext4_find_entry",
                         "t kernel: sd 1:0:0:0: [sdb] Attached SCSI disk",
                         "t kernel: usb 2-1: new SuperSpeed USB device number 7",
                         "t kernel: I/O error, dev sdc, sector 1"])
        done = subprocess.CompletedProcess([], 0, log.encode(), b"")
        now = {"name": "sdd1", "disk": "sdd", "usb": "2-1"}
        with mock.patch.object(source, "snapshot", return_value=now), mock.patch.object(
                module.subprocess, "run", return_value=done):
            lines = source.log(0, 0, {"name": "sdb1", "disk": "sdb", "usb": "2-1"})  # it came back as another name
        self.assertEqual([lines.index(ln) for ln in lines], [0, 1, 2])
        self.assertTrue("2-1" in lines[0] and "sdb" in lines[1] and "sdb1" in lines[2])

    def test_real_counters(self):
        snap = KernelErrors().snapshot(os.stat(self.lib).st_dev)
        self.assertTrue(snap["boot"])

    def test_injected_errors(self):
        """Without root: the drive fails or fills up inside each kind of call."""
        for code, where in ((errno.ENOSPC, "forget"), (errno.EIO, "fingerprint_from_disk"), (errno.EROFS, "fsync_path")):
            with self.subTest(where):
                source = self.put("stereo.mkv")
                with mock.patch(f"files.replacer.{where}", side_effect=OSError(code, os.strerror(code))):
                    with self.assertRaises(DriveTrouble):
                        self.swap(source, "stereo.mkv")
                self.assertEqual(sha(source), sha(clip("stereo.mkv").path))
                self.drive().clear(dry_run=False)
                self.replacer().recover(dry_run=False)
                self.assertEqual((self.visible(), self.replacer().pending()), (["movies/Film.mkv"], []))

    def test_what_the_drive_gives_back_is_what_counts(self):
        source = self.put("stereo.mkv")
        real = tools.fingerprint_from_disk
        with mock.patch("files.replacer.fingerprint_from_disk", lambda p: type(real(p))(*[real(p).size, "x", "y"])):
            with self.assertRaisesRegex(DriveTrouble, "something else"):
                self.swap(source, "stereo.mkv")
        self.assertEqual((sha(source), self.visible()), (sha(clip("stereo.mkv").path), ["movies/Film.mkv"]))

    def test_read_back_bypasses_the_cache(self):
        big = self.tmp / "big"
        big.write_bytes(os.urandom(9_000_001))
        digest, direct = tools.hash_from_disk(big)
        self.assertEqual(digest, sha(big))
        self.assertTrue(direct)


def can_mount() -> bool:
    if os.geteuid() or not shutil.which("mkfs.ext4"):
        return False
    return hasattr(os, "unshare") and subprocess.run(["losetup", "-f"], capture_output=True).returncode == 0


@unittest.skipUnless(can_mount(), "needs root and a loop device")
class RealDrive(Library):
    SIZE = 40_000_000

    @classmethod
    def setUpClass(cls):
        # Mounts of our own, or a container started meanwhile keeps a copy and the dead filesystem stays in use.
        os.unshare(os.CLONE_NEWNS)
        sh("mount", "--make-rprivate", "/")

    def lay_out(self, root: Path) -> None:
        self.mount = root
        root.mkdir()
        image = self.tmp / "image"
        with open(image, "wb") as fh:
            fh.truncate(self.SIZE)
        sh("mkfs.ext4", "-q", "-m", "0", image)
        self.loop = sh("losetup", "-f", "--show", image)
        self.addCleanup(subprocess.run, ["losetup", "-d", self.loop], capture_output=True)
        self.addCleanup(subprocess.run, ["umount", "-l", str(root)], capture_output=True)
        sh("mount", self.loop, root)
        super().lay_out(root)
        self.cfg["files"]["drive_device"] = self.loop

    def lose_power(self) -> None:
        fd = os.open(self.mount, os.O_RDONLY)
        try:
            fcntl.ioctl(fd, EXT4_SHUTDOWN, struct.pack("I", NO_FLUSH))
        finally:
            os.close(fd)

    def plug_in(self) -> None:
        subprocess.run(["umount", self.mount], capture_output=True)
        sh("mount", self.loop, self.mount)

    def settle(self, source: Path, name: str, step: str) -> None:
        """The owner checks the drive and clears the stop. Then one complete copy, and nothing half-done."""
        whole = sha(clip(name).path)
        films = [p for p in source.parent.iterdir() if not p.name.startswith(".")]
        self.assertTrue(films, step)
        for film in films:
            if sha(film) != whole:
                self.assertComplete(clip(name).path, film)
        with self.assertRaises(DriveTrouble):
            self.replacer().recover(dry_run=False)
        self.replacer().drive.clear(dry_run=False)
        self.replacer().recover(dry_run=False)
        self.assertEqual(len(list(source.parent.iterdir())), 1, step)
        film = next(source.parent.iterdir())
        if sha(film) != whole:
            self.assertComplete(clip(name).path, film)
            self.assertEqual([sha(p) for p in self.hold.iterdir()], [whole], step)
        self.assertEqual(self.replacer().recover(dry_run=False), [])

    def at_each_step(self, name: str, steps: list[str], happen) -> None:
        for step in steps:
            with self.subTest(name=name, step=step):
                source = self.put(name)
                os.sync()

                def on_step(at):
                    if at == step:
                        happen()

                with self.assertRaises(DriveTrouble):
                    self.swap(source, name, self.replacer(on_step=on_step))
                self.plug_in()
                self.settle(source, name, step)
                for p in [*source.parent.iterdir(), *self.hold.iterdir()]:
                    p.unlink()
                for p in (self.state / "jobs").glob("*.json"):
                    p.unlink()

    def test_the_power_goes_at_every_step(self):
        """What wasn't synced is gone after the mount, as when the cable is pulled."""
        self.at_each_step("stereo.mkv", ["prepared", "written", "synced", "compared", "link planned", "link made",
                                         "linked", "recorded", "exchanged"], self.lose_power)
        self.at_each_step("stereo.avi", ["recorded", "mkv linked", "temp gone", "moved aside"], self.lose_power)

    def test_the_mount_disappears(self):
        """The folder is still there, but it's an empty one on the system disk."""
        def vanish():
            sh("umount", "-l", self.mount)
        self.at_each_step("stereo.mkv", ["prepared", "written", "compared", "linked", "recorded", "exchanged"], vanish)
        sh("umount", self.mount)
        self.assertEqual(list(self.mount.rglob("*")), [])  # nothing was written into the empty folder
        sh("mount", self.loop, self.mount)

    def test_the_power_goes_after_a_finished_swap(self):
        source = self.put("stereo.mkv")
        self.swap(source, "stereo.mkv")
        self.lose_power()
        self.time += 90000
        with self.assertRaises(DriveTrouble):
            self.replacer().finish_held(dry_run=False)
        self.plug_in()
        self.replacer().drive.clear(dry_run=False)
        self.assertComplete(clip("stereo.mkv").path, source)
        self.assertIn("correct", self.replacer().finish_held(dry_run=False)[0])
        self.assertEqual(list(self.hold.iterdir()), [])

    def fill(self, leave: int) -> None:
        with open(self.mount / "filler", "wb") as fh:
            free = shutil.disk_usage(self.mount).free
            while free > leave:
                fh.write(bytes(min(free - leave, 1 << 20)))
                fh.flush()
                os.fsync(fh.fileno())
                free = shutil.disk_usage(self.mount).free

    def test_the_drive_fills_up_while_writing(self):
        for name in ("stereo.mkv", "stereo.mp4", "stereo.avi"):
            for leave in (0, 150_000):
                with self.subTest(name=name, leave=leave):
                    source = self.put(name)
                    with self.assertRaisesRegex(DriveTrouble, "(?i)space|room"):
                        self.swap(source, name, self.replacer(on_step=lambda s: s == "prepared" and self.fill(leave)))
                    self.assertEqual(sha(source), sha(clip(name).path))
                    self.assertEqual(self.visible(), [f"movies/{source.name}"])  # the half file is gone
                    with self.assertRaisesRegex(DriveTrouble, "stopped earlier"):
                        self.swap(source, name)
                    (self.mount / "filler").unlink()
                    self.replacer().drive.clear(dry_run=False)
                    self.assertEqual(self.replacer().recover(dry_run=False), [])
                    source.unlink()

    def test_not_enough_room_is_seen_beforehand(self):
        source = self.put("stereo.mkv")
        self.fill(200_000)
        with self.assertRaisesRegex(DriveTrouble, "not enough room"):
            self.swap(source, "stereo.mkv")

    def test_read_only_and_another_disk(self):
        source = self.put("stereo.mkv")
        sh("mount", "-o", "remount,ro", self.mount)
        with self.assertRaisesRegex(DriveTrouble, "read-only"):
            self.swap(source, "stereo.mkv")
        sh("mount", "-o", "remount,rw", self.mount)
        self.replacer().drive.clear(dry_run=False)
        self.cfg["holding_dir"] = str(self.tmp / "elsewhere")  # another filesystem: a link can't reach it
        with self.assertRaisesRegex(Exception, "library's drive"):
            self.swap(source, "stereo.mkv")

    def test_two_bind_mounts_of_one_drive(self):
        """They look like one drive, but a link can't go from one to the other. Seen before anything is written."""
        source, steps = self.put("stereo.mkv"), []
        self.hold.mkdir()
        for folder in (self.lib, self.hold):
            sh("mount", "--bind", folder, folder)
            self.addCleanup(subprocess.run, ["umount", "-l", str(folder)], capture_output=True)
        with self.assertRaisesRegex(Exception, "can't be linked"):
            self.swap(source, "stereo.mkv", self.replacer(on_step=steps.append))
        self.assertEqual((steps, list(self.hold.iterdir()), self.replacer().drive.stopped()), (["link planned"], [], None))

    def test_finds_the_real_error_count(self):
        """ext4 keeps count of its own errors, and ours starts at none."""
        snap = KernelErrors().snapshot(os.stat(self.mount).st_dev)
        self.assertEqual(snap["counters"].get("filesystem errors"), 0)


if __name__ == "__main__":
    unittest.main()
