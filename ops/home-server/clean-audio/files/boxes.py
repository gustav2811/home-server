"""Just enough of the MP4 box structure to see what ffprobe hides: which tracks exist, how they refer to each
other, their enabled flags, and which boxes a remux would drop. Below that, the
picture settings of an MKV that mkvmerge -J leaves out."""
from __future__ import annotations

import io
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator

_PARENTS = {"moov", "trak", "mdia", "minf", "stbl", "udta", "tref", "edts"}


@dataclass
class Track:
    id: int = 0
    tkhd: int = 0                   # offset of the tkhd payload, so its flags can be patched
    version: int = 0
    flags: int = 0
    group: int = 0                  # alternate_group: tracks the viewer picks one of
    handler: str = ""
    name: str | None = None         # udta/name, which ffprobe doesn't show
    refs: dict[str, list[int]] = field(default_factory=dict)
    samples: int = 0
    bytes: int = 0
    entries: list[str] = field(default_factory=list)      # sample descriptions, such as avc1
    entry_boxes: set[str] = field(default_factory=set)    # boxes inside them, such as avcC, colr or dvcC
    text_format: bytes = b""        # a subtitle track's description, without the bitrate box
    extra: set[str] = field(default_factory=set)          # udta boxes


@dataclass
class Movie:
    tracks: list[Track] = field(default_factory=list)
    metadata: set[str] = field(default_factory=set)       # ilst keys, with freeform names spelled out
    boxes: set[str] = field(default_factory=set)          # moov, udta and top-level boxes
    faststart: bool = False
    fragmented: bool = False

    @property
    def chapter_ids(self) -> set[int]:
        return {i for t in self.tracks for i in t.refs.get("chap", [])}


def _walk(fh: BinaryIO, start: int, end: int) -> Iterator[tuple[str, int, int]]:
    while start + 8 <= end:
        fh.seek(start)
        size, kind = struct.unpack(">I4s", fh.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", fh.read(8))[0], 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            return
        yield kind.decode("latin-1"), start + head, start + size
        start += size


def _payload(fh: BinaryIO, a: int, b: int, limit: int = 1 << 26) -> bytes:
    fh.seek(a)
    return fh.read(min(b - a, limit))


def read(path: str | Path) -> Movie:
    movie = Movie()
    with open(path, "rb") as fh:
        order = []
        for kind, a, b in _walk(fh, 0, os.fstat(fh.fileno()).st_size):
            order.append(kind)
            movie.boxes.add(kind)
            movie.fragmented |= kind == "moof"
            if kind == "moov":
                for sub, c, d in _walk(fh, a, b):
                    movie.boxes.add(f"moov/{sub}")
                    if sub == "trak":
                        movie.tracks.append(_track(fh, c, d))
                    elif sub == "udta":
                        _userdata(fh, c, d, movie)
        movie.faststart = "moov" in order and "mdat" in order and order.index("moov") < order.index("mdat")
    return movie


def _userdata(fh: BinaryIO, a: int, b: int, movie: Movie) -> None:
    for kind, c, d in _walk(fh, a, b):
        movie.boxes.add(f"udta/{kind}")
        if kind != "meta":
            continue
        for sub, e, f in _walk(fh, c + 4, d):
            if sub == "ilst":
                for key, g, h in _walk(fh, e, f):
                    if key == "----":
                        parts = {k: _payload(fh, i, j)[4:].decode("utf-8", "replace")
                                 for k, i, j in _walk(fh, g, h) if k in ("mean", "name")}
                        key = f"----:{parts.get('mean')}:{parts.get('name')}"
                    movie.metadata.add(key)


def _track(fh: BinaryIO, a: int, b: int) -> Track:
    t = Track()

    def visit(a: int, b: int, inside: str) -> None:
        for kind, c, d in _walk(fh, a, b):
            if inside == "tref":
                raw = _payload(fh, c, d)
                t.refs[kind] = list(struct.unpack(f">{len(raw) // 4}I", raw[:len(raw) // 4 * 4]))
            elif inside == "udta":
                t.extra.add(kind)
                if kind == "name":
                    t.name = _payload(fh, c, d).decode("utf-8", "replace")
            elif kind == "tkhd":
                raw = _payload(fh, c, d)
                t.tkhd, t.version, t.flags = c, raw[0], int.from_bytes(raw[1:4], "big")
                t.id = int.from_bytes(raw[20:24] if t.version else raw[12:16], "big")
                at = 46 if t.version else 34
                t.group = int.from_bytes(raw[at:at + 2], "big")
            elif kind == "hdlr" and inside == "mdia":
                t.handler = _payload(fh, c, d)[8:12].decode("latin-1")
            elif kind == "stsz":
                raw = _payload(fh, c, d)
                fixed, t.samples = struct.unpack(">II", raw[4:12])
                t.bytes = fixed * t.samples if fixed else sum(struct.unpack(f">{t.samples}I", raw[12:12 + 4 * t.samples]))
            elif kind == "stsd":
                for entry, e, f in _walk(fh, c + 8, d):
                    t.entries.append(entry)
                    skip = {"vide": 78, "soun": 28, "sbtl": 38, "text": 38}.get(t.handler)
                    if skip is None:
                        continue
                    if t.handler == "soun" and int.from_bytes(_payload(fh, e + 8, e + 10), "big") == 1:
                        skip += 16
                    if entry == "tx3g":
                        t.text_format += _payload(fh, e, e + skip)
                    for box, g, h in _walk(fh, e + skip, f):
                        t.entry_boxes.add(box)
                        if entry == "tx3g" and box != "btrt":
                            t.text_format += box.encode("latin-1") + _payload(fh, g, h)
            elif kind in _PARENTS:
                visit(c, d, kind)

    visit(a, b, "trak")
    return t


def set_choice(path: str | Path, track_id: int, enabled: bool, group: int) -> None:
    """Patch one track's enabled flag and alternate group in place. ffmpeg invents both when it writes an MP4.
    Only ever used on our own unfinished file."""
    track = next(t for t in read(path).tracks if t.id == track_id)
    with open(path, "r+b") as fh:
        fh.seek(track.tkhd + 1)
        fh.write((track.flags & ~1 | int(enabled)).to_bytes(3, "big"))
        fh.seek(track.tkhd + (46 if track.version else 34))
        fh.write(group.to_bytes(2, "big"))


# ---------- the picture settings of an MKV ----------

PICTURE = {0x9A: "interlaced", 0x9D: "field-order", 0x54B3: "aspect-ratio-type"}  # those mkvmerge may drop, by
# mkvpropedit's names
OBSOLETE = {0x2383E3, 0x2FB523}  # FrameRate and GammaValue
PIXELS, DISPLAY = (0xB0, 0xBA), (0x54B0, 0x54BA)  # width and height
_COLOUR, _MASTERING = 0x55B0, 0x55D0  # the two settings that hold others
_SEGMENT, _TRACKS, _ENTRY, _NUMBER, _VIDEO = 0x18538067, 0x1654AE6B, 0xAE, 0xD7, 0xE0


def _element(fh, end: int) -> tuple[int, int, int] | None:
    """(ID, where its content starts, where it ends)."""
    def number(keep: bool) -> tuple[int, int]:
        first = fh.read(1)
        if not first or not first[0]:
            raise ValueError("not a readable MKV")
        more = 8 - first[0].bit_length()
        raw = int.from_bytes(first + fh.read(more), "big")
        return raw if keep else raw & ((1 << 7 * (more + 1)) - 1), more + 1

    if fh.tell() >= end:
        return None
    ident, _ = number(True)
    size, length = number(False)
    start = fh.tell()
    return ident, start, end if size == (1 << 7 * length) - 1 else start + size  # all ones: size unknown


def mkv_pictures(path: str | Path) -> dict[int, dict[int, bytes]]:
    """Per video track number, every picture setting that isn't zero, by element ID."""
    def children(start: int, end: int):
        fh.seek(start)
        while found := _element(fh, end):
            yield found
            fh.seek(found[2])

    out = {}
    with open(path, "rb") as fh:
        size = fh.seek(0, 2)
        segment = next((c for c in children(0, size) if c[0] == _SEGMENT), None)
        tracks = next((c for c in children(*segment[1:]) if c[0] == _TRACKS), None) if segment else None
        for entry in [c for c in children(*tracks[1:]) if c[0] == _ENTRY] if tracks else ():
            parts, number = {}, 0
            for ident, start, end in list(children(*entry[1:])):
                fh.seek(start)
                if ident == _NUMBER:
                    number = int.from_bytes(fh.read(end - start), "big")
                elif ident == _VIDEO:
                    for leaf, a, b in list(children(start, end)):
                        fh.seek(a)
                        if value := fh.read(b - a).lstrip(b"\0"):
                            parts[leaf] = value
            out[number] = parts
    return out


def same_setting(key: int, was: bytes, now: bytes) -> bool:
    """The colour settings may come in another order."""
    def parts(ident: int, data: bytes):
        if ident not in (_COLOUR, _MASTERING):
            return data
        fh, found = io.BytesIO(data), []
        while leaf := _element(fh, len(data)):
            fh.seek(leaf[1])
            found.append((leaf[0], parts(leaf[0], fh.read(leaf[2] - leaf[1]))))
        return sorted(found)

    try:
        return was == now or key == _COLOUR and parts(key, was) == parts(key, now)
    except ValueError:
        return False
