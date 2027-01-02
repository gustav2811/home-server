"""Is everything in the original also in the new file, unchanged?

Every packet of every stream is compared by content hash, time and flags, then the descriptions around them:
codec settings, names, languages, flags, chapters, attachments and tags. What may differ is listed in HARMLESS,
with the reason. Anything else is a difference, and a difference refuses the swap.

Two lenses, because each tool hides something: ffprobe for all files, plus mkvmerge -J and mkvextract for MKV and
our own box reader for MP4.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Collection, Iterator, Sequence

from . import boxes
from .tools import ToolFailed, popen, run

MKV, MP4, AVI = "mkv", "mp4", "avi"
CONTAINERS = {".mkv": MKV, ".mp4": MP4, ".m4v": MP4, ".avi": AVI}

HARMLESS = {
    "track statistics (BPS, DURATION, NUMBER_OF_*, _STATISTICS_*)": "mkvmerge measures them again",
    "muxing and writing application, the MP4 encoder tag": "names the program that wrote the container",
    "MP4 brands and creation times": "ffmpeg writes its own; players use the codec, not the brand",
    "fra against fre, and other double codes": "two ISO 639-2 codes for one language",
    "a TargetTypeValue of 50 on an MKV tag": "the value the MKV standard gives a tag without one",
    "an IETF language beside an unchanged old-style one": "mkvmerge writes both",
    "up to 1 ms on MKV packet times, 3 ms for sound": "MKV stores whole milliseconds, and one time per group of up to "
                                                      "8 sound packets; ffprobe estimates the ones in between",
    "a packet duration where the MKV had none": "mkvmerge writes the codec's fixed packet length",
    "chapter UIDs": "mkvmerge renumbers small ones; a tag that points at one would show up as a lost tag",
    "the default flag, AVI only": "an AVI has none; the first track of each kind gets it",
    "HEVC in MKV: copies of the codec settings in front of a picture": "mkvmerge adds them; checked byte by byte",
    "H.264 in MKV: access unit delimiters and filler data": "mkvmerge drops them. They hold no picture; everything else "
                                                            "in the packet is checked byte by byte",
    "H.264 in MKV: a wrong copy of the profile in the header of the codec settings": "mkvmerge copies it again from the "
                                                                                    "settings themselves, which are the same",
    "SubRip in MKV: how a line break inside a subtitle is written": "mkvmerge makes each one CR LF; checked byte by byte",
    "the order of an MKV's colour settings": "the same settings with the same values",
    "a name or tag that is empty": "the same as none; mkvmerge leaves it out",
    "an MKV display size that is only a ratio, such as 16x9": "mkvmerge writes the same shape in pixels",
    "the frame rate and gamma fields of old MKVs": "the standard dropped them, and so does mkvmerge",
    "the bit depth label on DTS sound": "mkvmerge reads it from the stream itself",
    "lacing, content compression, cue and cluster layout, box order": "packaging; the packets are compared unpacked",
    "bit rates in MP4 (btrt, esds)": "ffmpeg measures them again",
    "a chapter text track in an MP4": "ffmpeg writes it from the chapter list, which is compared",
    "the last packet of an MP4 audio track up to one packet longer": "ffmpeg drops the trim after the last sample",
    "AVI only: packet durations, up to 30 ms on audio times": "an AVI has no real timestamps; readers estimate them",
}

# Not compared as fields, because packets, order or the container lens cover them, or they are listed above.
_SKIP_STREAM = {"index", "id", "bit_rate", "max_bit_rate", "nb_frames", "nb_read_packets", "duration", "duration_ts",
                "start_pts", "start_time", "time_base", "codec_long_name", "tags", "disposition",
                "avg_frame_rate", "nal_length_size"}
_SKIP_AVI = {"codec_tag", "codec_tag_string", "extradata_size", "extradata_hash", "bits_per_sample"}
_STATS = re.compile(r"^(BPS|DURATION|NUMBER_OF_FRAMES|NUMBER_OF_BYTES|_STATISTICS_\w+)(-\w+)?$", re.I)
_SKIP_TAGS = {"encoder", "major_brand", "minor_version", "compatible_brands", "creation_time", "vendor_id"}
_TWINS = dict(p.split("/") for p in "alb/sqi arm/hye baq/eus bur/mya chi/zho cze/ces dut/nld fre/fra geo/kat ger/deu "
              "gre/ell ice/isl mac/mkd mao/mri may/msa per/fas rum/ron slo/slk tib/bod wel/cym".split())
_LANGUAGE = re.compile(r"(?!und|mis|mul|zxx|q[a-t])[a-z]{3}")  # not "unknown", "several", "none" or private use
_NONE = -(1 << 62)
_PACKET = struct.Struct("<qqqBI16s")  # pts, dts and duration in microseconds, flags, size, content hash
_CONTENT = slice(25, 45)


@dataclass
class Packets:
    """All packets of one stream, packed: a film has over a million."""
    data: bytearray = field(default_factory=bytearray)

    def __len__(self) -> int:
        return len(self.data) // _PACKET.size

    def __iter__(self):
        return _PACKET.iter_unpack(self.data)

    def content(self, n: int) -> bytes:
        return bytes(self.data[n * _PACKET.size:(n + 1) * _PACKET.size][_CONTENT])

    @property
    def start(self) -> float:
        """Seconds."""
        return min((p if p != _NONE else d for p, d, *_ in self if max(p, d) != _NONE), default=0) / 1e6

    @property
    def end(self) -> float:
        """Seconds."""
        return max((max(p, d) + max(n, 0) for p, d, n, *_ in self if max(p, d) != _NONE), default=0) / 1e6


@dataclass
class Probe:
    path: Path
    kind: str
    streams: list[dict]             # the ones a viewer can play, in order
    pictures: list[dict]            # embedded cover art
    attachments: list[dict]
    chapters: list[tuple[float, float, str]]
    tags: dict[str, str]
    movie: boxes.Movie | None = None
    messages: str = ""


def container(path: Path) -> str:
    try:
        return CONTAINERS[path.suffix.lower()]
    except KeyError:
        raise ValueError(f"can't rewrite a {path.suffix or 'nameless'} file: {path.name}") from None


def probe(path: str | Path, kind: str | None = None) -> Probe:
    path = Path(path)
    kind = kind or container(path)
    out, messages = run(["ffprobe", "-v", "error", "-show_data_hash", "sha256", "-show_streams", "-show_chapters",
                         "-show_format", "-of", "json", path])
    info = json.loads(out)
    movie = boxes.read(path) if kind == MP4 else None
    chapter_tracks = movie.chapter_ids if movie else set()
    result = Probe(path, kind, [], [], [], [], info["format"].get("tags", {}), movie, messages)
    for s in info["streams"]:
        if s.get("codec_type") == "attachment":
            result.attachments.append(s)
        elif s.get("disposition", {}).get("attached_pic"):
            result.pictures.append(s)
        elif int(s.get("id", "0"), 0) not in chapter_tracks:
            result.streams.append(s)
    result.chapters = [(float(c["start_time"]), float(c["end_time"]), c.get("tags", {}).get("title", ""))
                       for c in info["chapters"]]
    return result


def packets(path: str | Path) -> dict[int, Packets]:
    """Reads the whole file."""
    result: dict[int, Packets] = {}
    with tempfile.TemporaryFile() as errors:
        proc = popen(["ffprobe", "-v", "error", "-show_data_hash", "sha256", "-show_entries",
                      "packet=stream_index,pts_time,dts_time,duration_time,size,flags,data_hash:packet_side_data=",
                      "-of", "compact=p=0:s=|", path], stdout=subprocess.PIPE, stderr=errors)
        try:
            for line in proc.stdout:
                f = dict(part.split("=", 1) for part in line.decode().rstrip().split("|") if "=" in part)
                if "stream_index" not in f:
                    continue
                times = [_NONE if f.get(k, "N/A") == "N/A" else round(float(f[k]) * 1e6)
                         for k in ("pts_time", "dts_time", "duration_time")]
                flags = ("K" in f["flags"]) | ("D" in f["flags"]) << 1 | ("C" in f["flags"]) << 2
                result.setdefault(int(f["stream_index"]), Packets()).data += _PACKET.pack(
                    *times, flags, int(f["size"]), bytes.fromhex(f.get("data_hash", ":" + "0" * 32).split(":")[1][:32]))
        except BaseException:
            proc.kill()
            raise
        finally:
            proc.stdout.close()
            code = proc.wait()
        if code:
            errors.seek(0)
            raise ToolFailed("ffprobe", code, errors.read().decode(errors="replace"))
    return result


# ---------- the comparison ----------

def language(value: str | None) -> str:
    value = (value or "und").lower()
    return _TWINS.get(value, value)


def _tags(tags: dict[str, str]) -> dict[str, str]:
    out = {}
    for key, value in tags.items():
        key = key.lower().removeprefix("movie/")
        if value and not _STATS.match(key) and key not in _SKIP_TAGS:
            out[key] = language(value) if key == "language" else value
    if out.get("language") == "und":
        del out["language"]
    return out


def _diff(where: str, a: dict, b: dict) -> list[str]:
    return [f"{where}: {k} was {a.get(k)!r}, now {b.get(k)!r}" for k in sorted(a.keys() | b.keys())
            if a.get(k) != b.get(k)]


def _near(a: int, b: int, slack: int) -> bool:
    return a == b or (a != _NONE and b != _NONE and abs(a - b) <= slack)


def compare_packets(where: str, a: Packets, b: Packets, kind: str, media: str = "",
                    new_kind: str | None = None) -> list[str]:
    """`kind` is the original's container and sets how exact times must be."""
    if len(a) != len(b):
        return [f"{where}: {len(a)} packets, now {len(b)}"]
    if kind == MP4 and new_kind in (None, MP4) and a.data == b.data:
        return []
    exact = kind == MP4 and new_kind in (None, MP4)
    slack = 2 if exact else 1001
    late = slack if exact or media != "audio" else 30_000 if kind == AVI else 3001
    last = len(a) - 1
    for n, (x, y) in enumerate(zip(a, b)):
        at = f"{where}: packet {n} at {max(x[0], x[1], 0) / 1e6:.3f} s"
        if x[4:] != y[4:]:
            return [f"{at} has different content"]
        if x[3] != y[3]:
            return [f"{at} has different flags"]
        if not _near(x[0], y[0], late) or not _near(x[1], y[1], late):
            return [f"{at} moved from {x[:2]} to {y[:2]} microseconds"]
        if kind == AVI or _near(x[2], y[2], slack) or not exact and x[2] == _NONE:
            continue
        if exact and media == "audio" and n == last and 0 <= y[2] - x[2] <= max((p[2] for p in a), default=0):
            continue
        return [f"{at} lasted {x[2]} microseconds, now {y[2]}"]
    return []


def compare_stream(where: str, a: dict, b: dict, kind: str) -> list[str]:
    skip = _SKIP_STREAM | (_SKIP_AVI if kind == AVI else set())
    if a.get("codec_name") == "mov_text":
        skip = skip | {"extradata_hash", "extradata_size"}  # the box reader compares it without its bit rate
    out = _diff(where, {k: v for k, v in a.items() if k not in skip}, {k: v for k, v in b.items() if k not in skip})
    if kind == AVI:  # MKV can say things about a track that AVI can't; only what the AVI said must survive
        out = [d for d in out if " was None," not in d]
        # An AVI's audio header holds wave-format fields that MKV has no use for. A picture's settings matter.
        if a.get("codec_type") == "video" and a.get("extradata_hash") != b.get("extradata_hash"):
            out.append(f"{where}: codec settings changed")
    flags = [{k: v for k, v in s.get("disposition", {}).items() if v and (kind != AVI or k != "default")} for s in (a, b)]
    out += _diff(where, *flags)
    if a.get("codec_name") == "dts":
        out = [d for d in out if ": audio_bits_per_sample " not in d]
    return out + _diff(where, _tags(a.get("tags", {})), _tags(b.get("tags", {})))


# ---------- what mkvmerge rewrites inside a packet ----------
# Each rule gets the original's codec settings and returns a check of one packet, before and after.

def _units(data: bytes, width: int) -> list[bytes] | None:
    """The parts of an H.264 or HEVC packet, each behind its length. None if they don't add up."""
    found, at = [], 0
    while at < len(data):
        size = int.from_bytes(data[at:at + width], "big")
        unit = data[at + width:at + width + size]
        if not size or len(unit) != size:
            return None
        found.append(unit)
        at += width + size
    return found


def _hevc_rewrite(settings: bytes) -> Callable[[bytes, bytes], bool]:
    """The old packet behind copies of units that the codec settings hold."""
    if len(settings) < 23 or settings[0] != 1:
        return lambda was, now: False
    known, at = set(), 23
    for _ in range(settings[22]):
        count = int.from_bytes(settings[at + 1:at + 3], "big")
        at += 3
        for _ in range(count):
            size = int.from_bytes(settings[at:at + 2], "big")
            known.add(settings[at + 2:at + 2 + size])
            at += 2 + size

    def same(was: bytes, now: bytes) -> bool:
        extra = _units(now[:len(now) - len(was)], (settings[21] & 3) + 1) if was and now.endswith(was) else None
        return bool(extra) and known.issuperset(extra)
    return same


def _h264_rewrite(settings: bytes) -> Callable[[bytes, bytes], bool]:
    """The old packet without its access unit delimiters (9) and filler data (12)."""
    if len(settings) < 7 or settings[0] != 1:
        return lambda was, now: False
    width = (settings[4] & 3) + 1

    def same(was: bytes, now: bytes) -> bool:
        units = _units(was, width)
        return units is not None and _units(now, width) == [u for u in units if u[0] & 31 not in (9, 12)]
    return same


def _same_h264_settings(was: bytes, now: bytes) -> bool:
    """Bytes 1 to 3 of the header repeat those of the first unit, which starts at byte 8."""
    return len(was) == len(now) > 11 and was[0] == now[0] and was[4:] == now[4:] and now[1:4] == now[9:12]


def _subrip_rewrite(_: bytes) -> Callable[[bytes, bytes], bool]:
    return lambda was, now: now == re.sub(rb"\r\n|\r|\n", b"\r\n", was)


_REWRITES = {"hevc": _hevc_rewrite, "h264": _h264_rewrite, "subrip": _subrip_rewrite}


def _settings(film: Probe, stream: dict) -> bytes:
    shown = json.loads(run(["ffprobe", "-v", "error", "-select_streams", stream["index"], "-show_data", "-show_entries",
                            "stream=extradata", "-of", "json", film.path])[0])["streams"][0].get("extradata", "")
    return bytes.fromhex("".join(re.sub(r"\s", "", line[10:50]) for line in shown.strip().splitlines()))


def _contents(film: Probe, tracks: Sequence[tuple[dict, Packets]], folder: Path) -> Iterator[bytes | None]:
    """The bytes of each packet, one track after the other, or None for one that isn't what its fingerprint says. The
    file is read once for all of them: the first track comes through a pipe, so it may be large; the others wait in
    `folder`."""
    cmd: list[object] = ["ffmpeg", "-v", "error", "-i", film.path]
    for n, (stream, _) in enumerate(tracks):
        cmd += ["-map", f"0:{stream['index']}", "-c", "copy", "-copyinkf", "-copypriorss", "1", "-f", "data",
                folder / str(n) if n else "-"]
    with tempfile.TemporaryFile() as errors:
        proc = popen(cmd, stdout=subprocess.PIPE, stderr=errors, bufsize=1 << 20)
        try:
            for n, (_, listed) in enumerate(tracks):
                with open(folder / str(n), "rb") if n else proc.stdout as source:
                    for *_, size, fingerprint in listed:
                        data = source.read(size)
                        yield data if hashlib.sha256(data).digest()[:16] == fingerprint else None
                    while source.read(1 << 20):
                        pass
                if code := proc.wait():
                    errors.seek(0)
                    raise ToolFailed("ffmpeg", code, errors.read().decode(errors="replace"))
        finally:
            proc.kill()
            proc.stdout.close()
            proc.wait()


def _undo_rewrites(old: Probe, now: Probe, tracks: dict[int, tuple[dict, dict, Packets, Packets]]) -> dict[int, Packets]:
    """The new packets of each track (original, new, its packets, the new packets), with the original's fingerprint on
    each one in which a rewrite from HARMLESS is all that changed. It takes one more read of both files."""
    small = [n for n, (a, *_) in tracks.items() if a["codec_name"] == "subrip"]
    reads = [[n] for n in tracks if n not in small] or [[]]
    reads[0] += small
    out = {n: Packets(y.data[:]) for n, (*_, y) in tracks.items()}
    for group in reads:
        with tempfile.TemporaryDirectory() as a_folder, tempfile.TemporaryDirectory() as b_folder, \
                closing(_contents(old, [(tracks[n][0], tracks[n][2]) for n in group], Path(a_folder))) as before, \
                closing(_contents(now, [(tracks[n][1], tracks[n][3]) for n in group], Path(b_folder))) as after:
            for n in group:
                a, _, x, y = tracks[n]
                same = _REWRITES[a["codec_name"]](b"" if n in small else _settings(old, a))
                for i in range(len(x)):
                    was, is_now = next(before), next(after)
                    if x.content(i) != y.content(i) and None not in (was, is_now) and same(was, is_now):
                        at = i * _PACKET.size
                        out[n].data[at + _CONTENT.start:at + _CONTENT.stop] = x.content(i)
            for rest in (before, after):  # to the end, where a read that failed says so
                next(rest, None)
    return out


def label(stream: dict, n: int) -> str:
    tags = stream.get("tags", {})
    return f"track {n} ({stream.get('codec_type')} {language(tags.get('language'))} {tags.get('title', '')}".rstrip() + ")"


@dataclass
class Comparison:
    differences: list[str]
    added: list[int]                # positions in the new file's streams beyond the original's
    new: Probe
    new_packets: dict[int, Packets]
    old_packets: dict[int, Packets]
    old: Probe


def compare(original: str | Path, new: str | Path, dropped: Sequence[int] = (), new_kind: str | None = None) -> Comparison:
    """`dropped` are positions (in Probe.streams) of the tracks that were left out on purpose: our own earlier ones,
    and extra_subtitles(). Additions come after the original's tracks."""
    old, now = probe(original), probe(new, new_kind)
    out: list[str] = []
    a_packets, b_packets = packets(original), packets(new)
    if now.messages and not old.messages:
        out.append(f"the new file doesn't read cleanly: {now.messages[:300]}")
    wanted = [s for n, s in enumerate(old.streams) if n not in dropped]
    if len(now.streams) < len(wanted):
        out.append(f"{len(wanted)} tracks, now {len(now.streams)}")
    tracks = {n: (a, b, a_packets.get(a["index"], Packets()), b_packets.get(b["index"], Packets()))
              for n, (a, b) in enumerate(zip(wanted, now.streams))}
    rewritten = {n: t for n, t in tracks.items() for a, b, x, y in [t]
                 if a.get("codec_name") in _REWRITES and a["codec_name"] == b.get("codec_name") and old.kind == now.kind == MKV
                 and len(x) == len(y) and any(p[4:] != q[4:] for p, q in zip(x, y))}
    undone = _undo_rewrites(old, now, rewritten) if rewritten else {}
    for n, (a, b, x, y) in tracks.items():
        where = label(a, n)
        if n in undone:
            first, y = y.content(0), undone[n]
            if a["codec_name"] == "hevc" and first != x.content(0) == y.content(0):
                b = {**b, "field_order": a.get("field_order")}  # ffprobe reads it from that first picture
        if (a.get("codec_name") == b.get("codec_name") == "h264" and old.kind == now.kind == MKV
                and a.get("extradata_hash") != b.get("extradata_hash")
                and _same_h264_settings(_settings(old, a), _settings(now, b))):
            b = {**b, "extradata_hash": a.get("extradata_hash")}
        out += compare_stream(where, a, b, old.kind) + compare_packets(where, x, y, old.kind, a["codec_type"], now.kind)

    for name, xs, ys in (("cover picture", old.pictures, now.pictures), ("attachment", old.attachments, now.attachments)):
        if len(xs) != len(ys):
            out.append(f"{len(xs)} {name}s, now {len(ys)}")
        for n, (a, b) in enumerate(zip(xs, ys)):
            out += compare_stream(f"{name} {n}", a, b, old.kind)
            ha, hb = ([p[5] for p in ps.get(s["index"], Packets())] for ps, s in ((a_packets, a), (b_packets, b)))
            if ha != hb:
                out.append(f"{name} {n} has different content")
    if len(old.chapters) != len(now.chapters) or any(
            abs(a[0] - b[0]) > 0.0011 or abs(a[1] - b[1]) > 0.0011 or a[2] != b[2]
            for a, b in zip(old.chapters[:-1], now.chapters[:-1])) or any(
            abs(a[0] - b[0]) > 0.0011 or a[2] != b[2] for a, b in zip(old.chapters[-1:], now.chapters[-1:])):
        out.append(f"chapters were {old.chapters}, now {now.chapters}"[:600])
    if old.kind == MKV and now.kind == MKV:
        out += _compare_mkv(old, now, dropped)
    else:
        out += _diff("the file", _tags(old.tags), _tags(now.tags))
    if old.kind == MP4 and now.kind == MP4:
        out += _compare_mp4(old, now, dropped)
    return Comparison(out, list(range(len(wanted), len(now.streams))), now, b_packets, a_packets, old)


# ---------- MKV ----------

_SKIP_TRACK = re.compile(r"^(number|tag_.*|minimum_timestamp|num_index_entries|codec_private_length|language|"
                         r"language_ietf|content_encoding_algorithms|default_duration|codec_delay)$")
_SKIP_CONTAINER = {"duration", "muxing_application", "writing_application", "is_providing_timestamps"}


def identify(path: str | Path) -> dict:
    return json.loads(run(["mkvmerge", "-J", path], ok=(0, 1))[0])


def _xml(path: Path, what: str) -> ET.Element | None:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "x.xml"
        run(["mkvextract", path, what, target], ok=(0, 1))
        if not target.exists() or not target.read_bytes().strip():
            return None
        return ET.parse(target).getroot()


def mkv_tags(path: Path) -> Counter:
    """Every tag with what it applies to."""
    root, out = _xml(path, "tags"), Counter()

    def simple(el: ET.Element, target: tuple, prefix: str) -> None:
        name = prefix + (el.findtext("Name") or "")
        if not _STATS.match(name):
            value = el.findtext("String") if el.find("Binary") is None else (el.findtext("Binary") or "").strip()
            out[target, name, value or "", el.findtext("TagLanguage") or el.findtext("Language") or "und"] += 1
        for child in el.findall("Simple"):
            simple(child, target, f"{name}/")

    for tag in root if root is not None else ():
        targets = tag.find("Targets")
        target = tuple(sorted((c.tag, c.text or "") for c in (targets if targets is not None else ())
                              if (c.tag, c.text) not in (("TargetTypeValue", "50"), ("TargetType", "MOVIE"))
                              and (c.text or "0") != "0"))
        for el in tag.findall("Simple"):
            simple(el, target, "")
    return out


def same_shape(was: Sequence[int], now: Sequence[int], pixels: Sequence[int]) -> bool:
    """`was` is a bare ratio such as 16x9, and `now` is the picture's own size, stretched one way to that ratio."""
    (w, h), (wide, high) = was, now
    if not (0 < w < pixels[0] and 0 < h < pixels[1] and math.gcd(w, h) == 1):
        return False
    return high == pixels[1] and abs(wide * h - high * w) < h or wide == pixels[0] and abs(wide * h - high * w) < w


def _compare_mkv(old: Probe, now: Probe, dropped: Sequence[int]) -> list[str]:
    a, b = identify(old.path), identify(now.path)
    out = []

    def missing(where: str, x: dict, y: dict, skip) -> None:
        for key, value in x.items():
            if not skip(key) and y.get(key) != value:
                out.append(f"{where}: {key} was {value!r}, now {y.get(key)!r}")

    ca, cb = a["container"]["properties"], b["container"]["properties"]
    missing("the file", ca, cb, _SKIP_CONTAINER.__contains__)
    kept = [t for n, t in enumerate(a["tracks"]) if n not in dropped]
    for n, (x, y) in enumerate(zip(kept, b["tracks"])):
        dts, avc = x.get("codec") == "DTS", "H.264" in x.get("codec", "") and "H.264" in y.get("codec", "")
        x, y = x["properties"], y["properties"]
        shape = same_shape(*(tuple(int(v) for v in p.get(key, "0x0").split("x")) for p, key in (
            (x, "display_dimensions"), (y, "display_dimensions"), (x, "pixel_dimensions"))))
        settings = avc and _same_h264_settings(*(bytes.fromhex(p.get("codec_private_data", "")) for p in (x, y)))
        missing(f"track {n}", x, y, lambda key: _SKIP_TRACK.match(key) or dts and key == "audio_bits_per_sample"
                or shape and key == "display_dimensions" or settings and key == "codec_private_data")
        if (u := x.get("language_ietf")) and u != y.get("language_ietf"):
            out.append(f"track {n}: language_ietf was {u!r}, now {y.get('language_ietf')!r}")
    for x, y in zip(a["attachments"], b["attachments"]):  # their number is compared by the caller
        missing(f"attachment {x.get('file_name')}", {**x, **x.pop("properties", {})}, {**y, **y.pop("properties", {})},
                {"id"}.__contains__)
    shown = [boxes.mkv_pictures(p.path) for p in (old, now)]
    for n, pair in enumerate(zip(kept, b["tracks"])):  # mkvmerge -J leaves some of these out
        x, y = (s.get(t["properties"].get("number"), {}) for s, t in zip(shown, pair))
        shape = same_shape(*([int.from_bytes(s.get(k, b""), "big") for k in keys] for s, keys in (
            (x, boxes.DISPLAY), (y, boxes.DISPLAY), (x, boxes.PIXELS))))
        out += [f"track {n}: picture setting {boxes.PICTURE.get(k, hex(k))} was {v.hex()}, now {y.get(k, b'').hex() or None}"
                for k, v in x.items() if k not in boxes.OBSOLETE and not boxes.same_setting(k, v, y.get(k, b""))
                and not (shape and k in boxes.DISPLAY)]
    gone = {str(t["properties"].get("uid")) for n, t in enumerate(a["tracks"]) if n in dropped}
    before = Counter({k: v for k, v in mkv_tags(old.path).items() if not any(t[1] in gone for t in k[0])})
    ours = {str(t["properties"].get("uid")) for t in b["tracks"][len(kept):]}
    after = Counter({k: v for k, v in mkv_tags(now.path).items() if not any(t[1] in ours for t in k[0])})
    out += [f"tag lost: {k[1]}={k[2]!r}"[:200] for k in before - after]
    out += [f"tag appeared: {k[1]}={k[2]!r}"[:200] for k in after - before]

    def editions(path: Path) -> list[str]:
        root = _xml(path, "chapters")
        for parent in root.iter() if root is not None else ():
            for child in list(parent):
                if child.tag in ("EditionUID", "ChapterUID", "ChapLanguageIETF"):
                    parent.remove(child)
        return [] if root is None else ["".join(ET.tostring(e, encoding="unicode").split()) for e in root]
    if (x := editions(old.path)) != (y := editions(now.path)):
        out.append(f"chapter editions changed ({len(x)} before, {len(y)} after)")
    return out


# ---------- MP4 ----------

_ENTRY_OK = {"btrt", "free", "skip", "esds", "chan"}  # esds: its content is compared as codec settings
_META_OK = {"\xa9too"}
_BOX_OK = {"free", "skip", "wide", "mdat", "ftyp", "moov/iods", "udta/free", "udta/chpl", "styp", "sidx", "mfra",
           "moof", "moov/mvex", "moov/meta/free", "udta/skip"}


def _compare_mp4(old: Probe, now: Probe, dropped: Sequence[int]) -> list[str]:
    out = []
    by_id = [{t.id: t for t in p.movie.tracks} for p in (old, now)]
    kept = [s for n, s in enumerate(old.streams) if n not in dropped]
    left_out = {int(s["id"], 0) for n, s in enumerate(old.streams) if n in dropped}
    renumbered = {}
    pairs = []
    for a, b in zip(kept, now.streams):
        x, y = by_id[0].get(int(a["id"], 0)), by_id[1].get(int(b["id"], 0))
        if x and y:
            renumbered[x.id] = y.id
            pairs.append((x, y))
    for n, (x, y) in enumerate(pairs):
        fields = [("sample descriptions", x.entries, y.entries), ("enabled", x.flags & 1, y.flags & 1),
                  ("alternate group", x.group, y.group), ("name", x.name, y.name),
                  ("subtitle format", x.text_format, y.text_format)]
        if not old.movie.fragmented:
            fields += [("samples", x.samples, y.samples), ("bytes", x.bytes, y.bytes)]
        fields.append(("links to other tracks",
                       {k: [renumbered.get(i) for i in v if i not in left_out] for k, v in x.refs.items()
                        if k != "chap" and not left_out.issuperset(v)},
                       {k: v for k, v in y.refs.items() if k != "chap"}))
        out += [f"track {n}: {name} was {u!r}, now {v!r}"[:300] for name, u, v in fields if u != v]
        if lost := x.entry_boxes - y.entry_boxes - _ENTRY_OK:
            out.append(f"track {n}: lost its {', '.join(sorted(lost))} box")
        if lost := x.extra - y.extra - {"free"}:
            out.append(f"track {n}: lost its {', '.join(sorted(lost))} information")
    if lost := old.movie.metadata - now.movie.metadata - _META_OK:
        out.append(f"lost these MP4 tags: {', '.join(sorted(lost))}")
    if lost := old.movie.boxes - now.movie.boxes - _BOX_OK:
        out.append(f"lost these MP4 boxes: {', '.join(sorted(lost))}")
    if old.movie.faststart and not now.movie.faststart:
        out.append("the index moved to the end of the file")
    return out


# ---------- the additions ----------

def our_title(title: str, warning: str) -> bool:
    """Exactly a name we give: "Clean", or the very-sweary warning with any number in it. A film's own track can
    also start with "Clean"."""
    number = re.escape(warning).replace(re.escape("{rate}"), r"\d[\d.,]*")
    return title == "Clean" or re.fullmatch(number, title) is not None


def ours(stream: dict, codes: Sequence[str], warning: str) -> bool:
    """A clean track made by an earlier run: our code, our name, and never a default or forced track."""
    tags, flags = stream.get("tags", {}), stream.get("disposition", {})
    name = tags.get("title") or tags.get("handler_name") or ""
    return (tags.get("language") in codes and our_title(name, warning)
            and not flags.get("default") and not flags.get("forced"))


def extra_subtitles(film: Probe, keep: Collection[str]) -> list[int]:
    """Subtitles in other languages than `keep`, as positions in film.streams. What is left out is gone for good, so
    it's none of them if the film has no subtitles in a language of `keep`, and never one without a clear language."""
    keep = {language(code) for code in keep}
    codes = {n: language(s.get("tags", {}).get("language")) for n, s in enumerate(film.streams)
             if s["codec_type"] == "subtitle"}
    if film.kind == AVI or not keep & set(codes.values()):
        return []
    return [n for n, code in codes.items() if code not in keep and _LANGUAGE.fullmatch(code)]


def cues(path: str | Path, stream: int = 0) -> list[tuple[int, int, str]]:
    """Subtitle lines as (start ms, end ms, plain text), without the formatting MP4 can't hold."""
    out, _ = run(["ffmpeg", "-v", "error", "-copyts", "-i", path, "-map", f"0:s:{stream}", "-f", "srt", "-"])
    found = []
    stamp = r"(\d+):(\d+):(\d+),(\d+)"
    for block in re.split(r"\n\s*\n", out.decode("utf-8", "replace").replace("\r", "")):
        if m := re.search(rf"{stamp} --> {stamp}[^\n]*\n(.*)", block, re.S):
            t = [int(x) for x in m.groups()[:8]]
            text = " ".join(re.sub(r"<[^>]*>|\{\\[^}]*\}", "", m[9]).split())
            if text:
                found.append(((t[0] * 3600 + t[1] * 60 + t[2]) * 1000 + t[3],
                              (t[4] * 3600 + t[5] * 60 + t[6]) * 1000 + t[7], text))
    return found
