"""Writes the new file: everything in the original, copied as it is, plus the additions.

MKV is written by mkvmerge, MP4 by ffmpeg. For MKV, ffmpeg loses too much: track, attachment and segment UIDs,
links between files, and the exact times once an added track starts before 0. For MP4 there is no such choice.
An AVI becomes an MKV through mkvmerge, which keeps the picture's packets and times as the AVI had them.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Sequence

from contract.interfaces import Addition

from . import boxes
from .compare import (AVI, MKV, MP4, Comparison, Packets, Probe, compare_packets, container, cues, identify, label,
                      language, packets, probe)
from .tools import run

CODES = ("mis", "qaa", "qab", "qac", "qad", "qae")


# Seconds. One packet of priming may be missing at the start; both encoders pad their last packet.
START_SLACK, END_SLACK = 0.05, 0.1


class Unsuitable(Exception):
    """This file or addition can't be handled. The original is untouched."""


def prepare(addition: Addition, target: str, work: Path, n: int) -> Path:
    """An audio addition without its encoder priming. The packets before time 0 only warm up the decoder, and
    in an MKV they would move the track by 1024 samples on players that ignore the delay. Without them, the
    first packet plays at time 0 everywhere; its first 21 ms fade in."""
    if addition.language not in CODES:
        raise Unsuitable(f"{addition.language} is not a clean-track language code")
    if addition.kind == "subtitle":
        if not cues(addition.path):
            raise Unsuitable("the clean subtitles are empty")
        return addition.path
    if addition.kind != "audio":
        raise Unsuitable(f"can't add a {addition.kind}")
    if addition.path.suffix.lower() not in (".m4a", ".mp4", ".mka", ".mkv"):
        raise Unsuitable("the clean audio must be an .m4a or .mka: other files don't record the encoder's delay")
    out = work / f"addition-{n}{'.mka' if target == MKV else '.m4a'}"
    run(["ffmpeg", "-v", "error", "-y", "-copyts", "-i", addition.path, "-map", "0:a:0", "-c", "copy",
         "-bsf:a", r"noise=drop=lt(pts\,0)", "-map_metadata", "-1", "-map_chapters", "-1", out])
    return out


def write(source: Probe, additions: Sequence[Addition], prepared: Sequence[Path], temp: Path, target: str,
          dropped: Sequence[int], work: Path) -> str:
    """Creates `temp`. Returns the muxer's warnings; the comparison decides whether they matter."""
    return (_mkv if target == MKV else _mp4)(source, additions, prepared, temp, dropped, work)


def _mkv(source: Probe, additions, prepared, temp: Path, dropped, work: Path) -> str:
    info = identify(source.path)
    properties = info["container"]["properties"]
    ids = [t["id"] for t in info["tracks"]]
    kept = [i for n, i in enumerate(ids) if n not in dropped]
    order = [f"0:{i}" for i in kept] + [f"{n}:0" for n in range(1, len(additions) + 1)]
    cmd: list[object] = ["mkvmerge", "-q", "-o", temp, "--track-order", ",".join(order)]
    if source.kind == MKV:
        if properties.get("segment_uid"):
            cmd += ["--segment-uid", properties["segment_uid"]]  # `=FILE` would split a name at its commas
        for key, option in (("previous_segment_uid", "--link-to-previous"), ("next_segment_uid", "--link-to-next")):
            if properties.get(key):
                cmd += [option, properties[key]]
        if (scale := properties.get("timestamp_scale", 1_000_000)) != 1_000_000:
            cmd += ["--timestamp-scale", scale]
        for option, kind in (("audio", "audio"), ("subtitle", "subtitles")):
            if gone := [str(ids[n]) for n in dropped if info["tracks"][n]["type"] == kind]:
                cmd += [f"--{option}-tracks", "!" + ",".join(gone)]
    else:
        cmd += _avi_names(source, ids, work)
    cmd.append(source.path)
    for a, path in zip(additions, prepared):
        cmd += ["--no-chapters", "--no-global-tags", "--no-track-tags", "--no-attachments", "--language",
                f"0:{a.language}", "--track-name", f"0:{a.title}", "--default-track-flag", "0:no",
                "--forced-display-flag", "0:no"]
        if a.kind == "subtitle":
            cmd += ["--sub-charset", "0:UTF-8"]
        cmd.append(path)
    out, _ = run(cmd, ok=(0, 1))
    if source.kind == MKV:  # mkvmerge stamps today's date; the original's says when it was made
        date = properties.get("date_utc")
        edits: list[object] = ["--edit", "info", *(["--set", f"date={date}"] if date else ["--delete", "date"])]
        was, now = boxes.mkv_pictures(source.path), boxes.mkv_pictures(temp)
        numbers = [t["properties"].get("number") for t in info["tracks"]]
        for n, i in enumerate((i for i in range(len(ids)) if i not in dropped), 1):
            for key, name in boxes.PICTURE.items():  # such as the interlaced flag, which mkvmerge drops
                value = was.get(numbers[i], {}).get(key)
                if value and now.get(n, {}).get(key) != value:
                    edits += ["--edit", f"track:{n}", "--set", f"{name}={int.from_bytes(value, 'big')}"]
        run(["mkvpropedit", "-q", temp, *edits], ok=(0, 1))
    return out.decode(errors="replace").strip()


def _avi_names(source: Probe, ids: list[int], work: Path) -> list[object]:
    """Carries over the few names an AVI can hold."""
    options: list[object] = []
    tags = {k: v for k, v in source.tags.items() if k.lower() not in ("encoder", "title")}
    if title := source.tags.get("title"):
        options += ["--title", title]
    if tags:
        root = ET.Element("Tags")
        tag = ET.SubElement(root, "Tag")
        ET.SubElement(tag, "Targets")
        for key, value in tags.items():
            simple = ET.SubElement(tag, "Simple")
            ET.SubElement(simple, "Name").text = key.upper()
            ET.SubElement(simple, "String").text = value
        ET.ElementTree(root).write(work / "tags.xml", encoding="utf-8", xml_declaration=True)
        options += ["--global-tags", work / "tags.xml"]
    seen = set()
    for i, stream in zip(ids, source.streams):
        options += ["--default-track-flag", f"{i}:{'no' if stream['codec_type'] in seen else 'yes'}"]
        seen.add(stream["codec_type"])
        for key, option in (("title", "--track-name"), ("language", "--language")):
            if value := stream.get("tags", {}).get(key):
                options += [option, f"{i}:{value}"]
    return options


def _mp4(source: Probe, additions, prepared, temp: Path, dropped, work: Path) -> str:
    if odd := {t.handler for t in source.movie.tracks if t.handler not in ("vide", "soun", "sbtl", "subt", "text", "clcp")}:
        raise Unsuitable(f"the MP4 has {', '.join(sorted(odd))} tracks, which ffmpeg can't copy faithfully")
    for t in source.movie.tracks:
        if t.id in source.movie.chapter_ids and t.handler != "text":
            raise Unsuitable("the MP4 has chapter pictures, which ffmpeg would lose")
    cmd: list[object] = ["ffmpeg", "-v", "warning", "-y", "-copyts", "-i", source.path]
    for path in prepared:
        cmd += ["-i", path]
    kept = [s for n, s in enumerate(source.streams) if n not in dropped] + source.pictures
    for s in kept:
        cmd += ["-map", f"0:{s['index']}"]
    counts = {k: sum(s["codec_type"] == k for s in kept) for k in ("audio", "subtitle")}
    named = {t.id: t.name for t in source.movie.tracks}
    options: list[object] = []
    for n, s in enumerate(kept):  # ffmpeg writes track names but doesn't read them
        if name := named.get(int(s.get("id", "0"), 0)):
            options += [f"-metadata:s:{n}", f"title={name}"]
    for n, a in enumerate(additions, 1):
        letter = a.kind[0]
        cmd += ["-map", f"{n}:{letter}:0"]
        at = f"{letter}:{counts[a.kind]}"
        counts[a.kind] += 1
        # ffprobe, and so Jellyfin, sees an MP4 track's name only as its handler name
        options += [f"-metadata:s:{at}", f"language={a.language}", f"-metadata:s:{at}", f"title={a.title}",
                    f"-metadata:s:{at}", f"handler_name={a.title}", f"-disposition:{at}", "0"]
        if a.kind == "subtitle":
            options += [f"-c:{at}", "mov_text"]
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy", *options, "-strict", "unofficial",
            "-movflags", "+faststart" if source.movie.faststart else "0", "-f", "mp4", temp]
    _, warnings = run(cmd)
    # ffmpeg picks its own "enabled" flags and alternate groups. Put the original's back.
    written = probe(temp, MP4)
    before = {t.id: t for t in source.movie.tracks}
    streams = [s for n, s in enumerate(source.streams) if n not in dropped]
    for old, new in zip(streams, written.streams):
        was = before[int(old["id"], 0)]
        boxes.set_choice(temp, int(new["id"], 0), bool(was.flags & 1), was.group)
    for a, new in zip(additions, written.streams[len(streams):]):
        same = [before[int(s["id"], 0)].group for s in streams if s["codec_type"] == a.kind]
        boxes.set_choice(temp, int(new["id"], 0), False, same[0] if same else 0)
    return warnings.strip()


def _dialogue(film: Probe) -> list[dict]:
    """The tracks a clean one can have been made from: English or unlabelled, and no commentary. Another track may
    end at another time, so it would hide a clean track that is out of time."""
    sounds = [s for s in film.streams if s["codec_type"] == "audio"]
    found = [s for s in sounds if language(s.get("tags", {}).get("language")) in ("eng", "en", "und")
             and not any(s["disposition"].get(k) for k in ("comment", "visual_impaired", "descriptions"))
             and "comment" not in s.get("tags", {}).get("title", "").lower()]
    return found or sounds[:1]


def check_additions(result: Comparison, additions: Sequence[Addition], prepared: Sequence[Path]) -> list[str]:
    """The new tracks are there, complete, named, in time, and never chosen for anyone who didn't ask."""
    out = []
    if len(result.added) != len(additions):
        return [f"{len(additions)} tracks to add, found {len(result.added)}"]
    sounds = [result.old_packets.get(s["index"], Packets()) for s in _dialogue(result.old)]
    for position, a, path in zip(result.added, additions, prepared):
        s = result.new.streams[position]
        where = f"added {label(s, position)}"
        tags = s.get("tags", {})
        if s["codec_type"] != a.kind or tags.get("language") != a.language or a.title not in (
                tags.get("title"), tags.get("handler_name")):
            out.append(f"{where}: should be {a.kind} {a.language} {a.title!r}")
        if flags := [k for k, v in s["disposition"].items() if v]:
            out.append(f"{where}: has the flags {flags}")
        if a.kind == "subtitle":
            n = sum(t["codec_type"] == "subtitle" for t in result.new.streams[:position])
            x, y = cues(path), cues(result.new.path, n)
            if len(x) != len(y) or any(p[2] != q[2] or abs(p[0] - q[0]) > 2 or abs(p[1] - q[1]) > 2
                                       for p, q in zip(x, y)):
                out.append(f"{where}: the lines differ from the clean subtitles")
            continue
        given = next(iter(packets(path).values()), Packets())
        out += compare_packets(where, given, result.new_packets.get(s["index"], Packets()), "", "audio")
        # The pipeline's track starts at time 0 of the file, whatever the original's sound does, and ends with it.
        if given.start > START_SLACK:
            out.append(f"{where}: starts at {given.start:.3f} s instead of 0")
        if sounds and min(abs(given.end - x.end) for x in sounds) > END_SLACK:
            out.append(f"{where}: ends at {given.end:.3f} s, but the original's sound ends at "
                       f"{', '.join(f'{x.end:.3f}' for x in sounds)} s")
        n = sum(t["codec_type"] == "audio" for t in result.new.streams[:position])
        _, noise = run(["ffmpeg", "-v", "error", "-i", result.new.path, "-map", f"0:a:{n}", "-f", "null", "-"])
        if noise := _about(s, result.new.streams, noise):
            out.append(f"{where}: doesn't decode cleanly: {noise[:200]}")
    return out


def _about(stream: dict, streams: Sequence[dict], messages: str) -> str:
    """Without what another codec's reader says. Opening a file makes ffmpeg look at every track, and ffmpeg 8 says
    "Error parsing Opus packet header" about some good Opus tracks."""
    others = {s.get("codec_name") for s in streams} - {stream.get("codec_name")}
    return "\n".join(ln for ln in messages.splitlines()
                     if ln.strip() and not ((m := re.match(r"\[(\w+) @ ", ln)) and m[1] in others))


def target_kind(path: Path) -> str:
    kind = container(path)
    return MKV if kind == AVI else kind
