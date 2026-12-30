"""Running ffmpeg, ffprobe and mkvmerge, and reading a file back from the disk itself."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import mmap
import os
import signal
import subprocess
from pathlib import Path
from typing import Sequence

from contract.record import Fingerprint

# What a drive that is full, failing or gone looks like, as an errno or in a program's messages.
DRIVE_ERRNOS = {errno.EIO, errno.ENOSPC, errno.EROFS, errno.ENODEV, errno.ENXIO, errno.ESTALE, errno.ENOTCONN,
                errno.ESHUTDOWN, errno.EDQUOT, errno.ENOMEDIUM, errno.EREMOTEIO, errno.EBADMSG, errno.EUCLEAN}
_DRIVE_TEXT = [os.strerror(e).lower() for e in DRIVE_ERRNOS] + ["no space left", "drive may be full"]  # mkvmerge's

_libc = ctypes.CDLL(None, use_errno=True)


class ToolFailed(Exception):
    def __init__(self, tool: str, code: int, text: str):
        super().__init__(f"{tool} failed ({code}): {text[-800:].strip()}")
        self.drive = any(t in text.lower() for t in _DRIVE_TEXT)


def _die_with_parent() -> None:
    _libc.prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG: a killed job must not leave a muxer writing


def popen(cmd: Sequence[object], **kw) -> subprocess.Popen:
    # A UTF-8 locale: under LANG=C mkvmerge cuts its output off at the first accented letter.
    env = {**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    return subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL, env=env, preexec_fn=_die_with_parent, **kw)


def run(cmd: Sequence[object], ok: Sequence[int] = (0,)) -> tuple[bytes, str]:
    """(stdout, messages)."""
    try:
        proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise ToolFailed(str(cmd[0]), 127, "not installed") from None
    try:
        out, err = proc.communicate()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    text = err.decode(errors="replace")
    if proc.returncode not in ok:
        # mkvmerge reports errors on stdout
        raise ToolFailed(str(cmd[0]), proc.returncode, text + out[-2000:].decode(errors="replace"))
    return out, text


def _renameat2(a: str | Path, b: str | Path, flag: int) -> None:
    call = getattr(_libc, "renameat2", None)
    if call is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS), str(b))
    if call(-100, os.fsencode(a), -100, os.fsencode(b), flag):  # AT_FDCWD
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(a), None, str(b))


def exchange(a: str | Path, b: str | Path) -> None:
    """Swaps two names in one step, so whatever was at `b` a moment ago is now at `a` and nothing is overwritten."""
    _renameat2(a, b, 2)


def rename_new(a: str | Path, b: str | Path) -> None:
    """A rename that fails if `b` exists."""
    _renameat2(a, b, 1)


def fsync_path(path: str | Path) -> None:
    """Also for a folder: a rename or link is only durable once its folder is synced."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def forget(path: str | Path) -> None:
    """Sync, then drop the file from the page cache, so the next read has to go to the drive."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def hash_from_disk(path: str | Path) -> tuple[str, bool]:
    """(sha256, whether the page cache was bypassed). Uses O_DIRECT where the filesystem has it."""
    forget(path)
    digest = hashlib.sha256()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECT)
        direct = True
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
        fd, direct = os.open(path, os.O_RDONLY), False
    try:
        with mmap.mmap(-1, 4 << 20) as buffer:  # page-aligned, which O_DIRECT needs
            offset, size = 0, os.fstat(fd).st_size
            while offset < size:
                n = os.preadv(fd, [buffer], offset)
                if not n:
                    raise OSError(errno.EIO, "the file ended early", str(path))
                digest.update(memoryview(buffer)[:n])
                offset += n
    finally:
        os.close(fd)
    return digest.hexdigest(), direct


def fingerprint_from_disk(path: str | Path) -> Fingerprint:
    sha, _ = hash_from_disk(path)
    quick = Fingerprint.of(path)
    return Fingerprint(quick.size, quick.sampled, sha)
