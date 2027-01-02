"""Is it the right drive, mounted, writable, roomy and free of new errors? If not, everything stops.

Trouble is written to <state_dir>/drive-stop.json, on the system disk, and every later run refuses to start until
someone has looked at the drive and used `clear`.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Protocol

from contract.interfaces import DriveTrouble
from contract.record import write_json

DEVICE_ERRORS = "device errors"
BY_UUID = Path("/dev/disk/by-uuid")
SYS = Path("/sys")
_TROUBLE = re.compile(r"I/O error|EXT4-fs (error|warning)|aborted journal|offline|USB disconnect|reset \w*-?speed|"
                      r"reset \w+ USB|Synchronize Cache.*failed|FAILED Result|critical \w+ error|Remounting filesystem|"
                      r"device descriptor read|device not accepting|unable to read|lost (async|sync) page write|shut down",
                      re.I)

# Many USB adapters refuse a trim (DISCARD), and Linux tries one again after each reconnect. The kernel logs the refusal
# almost like a failure, but no data was involved.
_SCSI = re.compile(r"\[(\w+)\] tag#(\d+) (.*)")
_REFUSED_TRIM = re.compile(r"critical target error, dev \w+, .*\(DISCARD\)")


def _without_refused_trims(lines: list[str]) -> list[str]:
    """One refusal is several lines: FAILED Result, the drive's reason, the command, and the block layer's summary."""
    failures: list[tuple[int, list[str]]] = []      # where FAILED Result is, and what was said about that command
    latest: dict[tuple[str, str], list[str]] = {}
    for n, line in enumerate(lines):
        if m := _SCSI.search(line):
            disk, tag, text = m.groups()
            if "FAILED Result" in text:
                latest[disk, tag] = []
                failures.append((n, latest[disk, tag]))
            latest.setdefault((disk, tag), []).append(text)
    refused = {n for n, said in failures
               if any("Sense Key : Illegal Request" in t for t in said)
               and any(re.match(r"CDB: (Write same|Unmap)", t, re.I) for t in said)}
    return [ln for n, ln in enumerate(lines) if n not in refused and not _REFUSED_TRIM.search(ln)]


class ErrorSource(Protocol):
    def snapshot(self, device: int) -> dict:
        """Counters and identity now. Compared with the snapshot of the last good check."""

    def log(self, device: int, since: float, earlier: dict) -> list[str] | None:
        """Kernel messages about this drive since then. None if the log can't be read."""


class KernelErrors:
    """The real source: counters under /sys and the kernel's log."""

    def _block(self, device: int) -> Path | None:
        try:
            return (SYS / f"dev/block/{os.major(device)}:{os.minor(device)}").resolve(strict=True)
        except OSError:
            return None

    def snapshot(self, device: int) -> dict:
        def number(path: Path) -> int | None:
            try:
                return int(path.read_text().strip(), 0)
            except (OSError, ValueError):
                return None

        found: dict = {"boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "counters": {}}
        if block := self._block(device):
            disk = block.parent if (block / "partition").exists() else block
            usb = re.findall(r"/(\d+-[\d.]+)(?=/)", str(disk))
            found.update(name=block.name, disk=disk.name, usb=usb[-1] if usb else None,
                         seq=number(disk / "diskseq"))
            # The filesystem keeps its own count, which survives a reboot. SCSI counts failed commands.
            for name, path in (("filesystem errors", SYS / f"fs/ext4/{block.name}/errors_count"),
                               (DEVICE_ERRORS, disk / "device/ioerr_cnt")):
                if (value := number(path)) is not None:
                    found["counters"][name] = value
        return found

    def log(self, device: int, since: float, earlier: dict) -> list[str] | None:
        now = self.snapshot(device)
        names = {n for s in (now, earlier) for n in (s.get("name"), s.get("disk")) if n}
        ports = {s.get("usb") for s in (now, earlier)} - {None}
        about = "|".join([rf"\b{re.escape(n)}\b" for n in names] + [rf"\busb {re.escape(p)}:" for p in ports])
        if not about:
            return None
        try:
            # Not -k: that leaves out everything before the last restart.
            res = subprocess.run(["journalctl", "_TRANSPORT=kernel", "-q", "--no-pager", "-o", "short-iso",
                                  f"--since=@{int(since)}"],
                                 capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if res.returncode or res.stderr.strip():  # such as no permission, or no journal
            return None
        lines = [ln for ln in res.stdout.decode(errors="replace").splitlines() if re.search(about, ln)]
        return [ln for ln in _without_refused_trims(lines) if _TROUBLE.search(ln)]


class Drive:
    def __init__(self, config: dict, *, errors: ErrorSource | None = None, by_uuid: Path = BY_UUID,
                 clock: Callable[[], float] = time.time):
        files = config["files"]
        self.library = Path(config["library_root"])
        self.holding = Path(config["holding_dir"]) if config["holding_dir"] else None
        self.state = Path(config["state_dir"])
        self.uuid, self.device = files["drive_uuid"], files["drive_device"]
        self.min_free = files["min_free_gb"] * 10 ** 9
        self.first_look = config["schedule"]["drive_quiet_days_before_backlog"] * 86400
        self.errors, self.by_uuid, self.clock = errors or KernelErrors(), by_uuid, clock
        self.notes: list[str] = []

    @property
    def _stop(self) -> Path:
        return self.state / "drive-stop.json"

    @property
    def _baseline(self) -> Path:
        return self.state / "drive-ok.json"

    @property
    def configured(self) -> bool:
        return bool(self.uuid or self.device)

    def stopped(self) -> str | None:
        try:
            return json.loads(self._stop.read_text(encoding="utf-8"))["reason"]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError):
            return "the stop flag can't be read"

    def trouble(self, reason: str) -> DriveTrouble:
        """Raise what this returns. The first reason is kept."""
        if self.stopped() is None:
            write_json(self._stop, {"reason": reason, "at": self.clock()})
        return DriveTrouble(reason)

    def identity(self) -> list[str]:
        """Quick: the right drive, mounted and writable. Repeated between steps, because a drive that drops off
        leaves an empty folder behind on the system disk."""
        out = []
        try:
            mounted = os.stat(self.library).st_dev
            if self.uuid:
                want = os.stat(self.by_uuid / self.uuid).st_rdev
                if want != mounted:
                    out.append(f"{self.library} isn't on the drive with the configured UUID: not mounted, or the wrong disk")
            if self.device:
                if os.stat(self.device).st_rdev != mounted:
                    out.append(f"{self.library} isn't on {self.device}: not mounted, or the wrong disk")
            if os.statvfs(self.library).f_flag & os.ST_RDONLY:
                out.append("the drive is mounted read-only")
            if self.holding and self.holding.exists() and os.stat(self.holding).st_dev != mounted:
                out.append("the holding folder isn't on the library's drive")
        except OSError as exc:
            out.append(f"the drive can't be read: {exc}")
        return out

    def failing(self) -> list[str]:
        """After something went wrong: is the drive to blame? Tries a real write, because a drive that failed
        underneath can still look mounted."""
        if problems := self.identity():
            return problems
        try:
            self._probe_write(full_ok=True)
        except OSError as exc:
            return [f"writing to the drive failed: {exc}"]
        return []

    def _look(self, need: int | None = 0) -> tuple[list[str], dict]:
        problems, self.notes = self.identity(), []
        snap: dict = {}
        if problems:
            return problems, snap
        if not self.configured:
            self.notes.append("no drive_uuid or drive_device in the config, so nothing says this is the right disk")
        try:
            free = shutil.disk_usage(self.library).free
            if need is not None and free < need + self.min_free:
                problems.append(f"not enough room: {free / 1e9:.1f} GB free, "
                                f"{need / 1e9:.1f} GB needed plus {self.min_free / 1e9:.0f} GB to spare")
            else:
                self._probe_write(full_ok=need is None)
            device = os.stat(self.library).st_dev
        except OSError as exc:
            return [f"writing to the drive failed: {exc}"], snap
        snap = {"at": self.clock(), **self.errors.snapshot(device)}
        try:
            before = json.loads(self._baseline.read_text(encoding="utf-8"))
        except FileNotFoundError:
            before = {}
        except ValueError:
            return ["the last drive check can't be read"], snap
        # The first check has nothing to compare with, so it goes back as far as the drive has to have been quiet.
        since = before.get("at", snap["at"] - self.first_look)
        lines = self.errors.log(device, since, before)
        same_boot = before.get("boot") == snap.get("boot")
        if same_boot and before.get("seq") != snap.get("seq"):
            problems.append("the drive went away and came back since the last check")
        for name, count in snap["counters"].items():
            was = before.get("counters", {}).get(name)
            if was is not None and count > was:
                # This one also counts questions that the drive doesn't know, such as those of a SMART check every five
                # minutes. A real failure is in the log as well.
                if name != DEVICE_ERRORS or lines is None:
                    problems.append(f"{count - was} new {name}")
            elif was is not None and count < was and same_boot:
                problems.append(f"the count of {name} started again: the drive reconnected")
        if lines:
            day = time.strftime("%-d %B", time.localtime(since))
            problems.append(f"{len(lines)} kernel messages about trouble since {day}, the last one: {lines[-1][:200]}")
        if lines is None:
            self.notes.append("the kernel log can't be read, so only error counters were checked")
            if not snap["counters"]:
                self.notes[-1] = "neither the kernel log nor any error counter can be read"
                if self.configured:
                    problems.append(self.notes[-1])
        return problems, snap

    def _probe_write(self, full_ok: bool = False) -> None:
        try:
            fd = os.open(self.library, os.O_TMPFILE | os.O_RDWR, 0o600)  # has no name, so nothing can stay behind
            try:
                os.write(fd, b"ok")
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            if exc.errno == errno.EOPNOTSUPP or full_ok and exc.errno == errno.ENOSPC:
                return
            raise

    def check(self, need: int | None = 0) -> None:
        """`need` is the bytes about to be written; None when only tidying up, which a full drive allows.
        Raises DriveTrouble, and remembers it."""
        if reason := self.stopped():
            raise DriveTrouble(f"stopped earlier: {reason}. Check the drive, then run `clear`")
        problems, snap = self._look(need)
        if problems:
            raise self.trouble("; ".join(problems))
        write_json(self._baseline, snap)

    def report(self) -> list[str]:
        """For the `drive` command. Changes nothing except a write test."""
        problems, _ = self._look(0)
        if reason := self.stopped():
            problems.insert(0, f"STOPPED: {reason}")
        return (problems or ["the drive is fine"]) + [f"note: {n}" for n in self.notes]

    def clear(self, dry_run: bool = True) -> list[str]:
        """After someone has checked the drive. Accepts the current error counts and everything in the log so far, but
        not a drive that is missing, wrong, read-only or can't be written."""
        if problems := self.failing():
            return [f"not cleared: {p}" for p in problems]
        reason = self.stopped()
        if not dry_run:
            write_json(self._baseline, {"at": self.clock(), **self.errors.snapshot(os.stat(self.library).st_dev)})
            self._stop.unlink(missing_ok=True)
        if reason:
            return [f"{'would clear' if dry_run else 'cleared'}: {reason}"]
        return [f"{'would count' if dry_run else 'counted'} the drive as checked: only trouble from now on matters"]
