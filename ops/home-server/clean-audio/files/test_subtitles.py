"""Subtitles in other languages are left out when a title gets its clean track, and nothing else is."""
import functools
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from contract import media
from contract.record import Fingerprint

from . import mux, replacer as module
from .compare import AVI, MKV, Probe, _compare_mp4, compare, extra_subtitles, probe
from .fixtures import _CACHE, Library, additions, clip, decodes, sha
from .replacer import Refused

CODES = ["fre", "eng", "spa", "und", "eng", "ger", "eng"]  # the clip's own three are English; the fourth has no language
KEPT = ["eng", None, "eng", "eng"]


@functools.lru_cache(maxsize=None)
def worldwide(name: str, codes: tuple = tuple(CODES)) -> Path:
    """The clip as a streaming service would ship it: other languages before, between and after the English ones.
    The French one is the default and the Spanish one forced. In an MKV each of them has a tag of its own."""
    source, out = clip(name).path, _CACHE / f"{'-'.join(codes)}-{name}"
    srt = _CACHE / "other.srt"
    srt.write_text(media.srt([(0.2, 0.9, "Een"), (1.0, 1.5, "Twee")]), encoding="utf-8")
    others = [c for c in codes if c != "eng"]
    flags = {"fre": "default", "spa": "forced"}
    if name.endswith("mkv"):
        own, order, options = iter((4, 5, 6)), ["0:0", "0:1", "0:2", "0:3"], []
        for n, code in enumerate(others, 1):
            tags = _CACHE / f"{code}.xml"
            tags.write_text("<Tags><Tag><Targets/><Simple><Name>NOTE</Name>"
                            f"<String>{code}</String></Simple></Tag></Tags>")
            options += ["--language", f"0:{code}", "--track-name", f"0:Other {code}", "--tags", f"0:{tags}",
                        "--default-track-flag", f"0:{'yes' if flags.get(code) == 'default' else 'no'}",
                        "--forced-display-flag", f"0:{'yes' if flags.get(code) == 'forced' else 'no'}", srt]
        order += [f"0:{next(own)}" if code == "eng" else f"{others.index(code) + 1}:0" for code in codes]
        some = [] if "eng" in codes else ["--no-subtitles"]
        media.run(["mkvmerge", "-q", "-o", out, "--track-order", ",".join(o for o in order), *some, source, *options])
        return out
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", source, *(["-i", srt] * len(others)), "-map", "0:v", "-map", "0:a"]
    own, options = iter(range(3)), []
    for n, code in enumerate(codes):
        if code == "eng":
            cmd += ["-map", f"0:s:{next(own)}"]
        else:
            cmd += ["-map", f"{others.index(code) + 1}:s"]
            options += [f"-metadata:s:s:{n}", f"language={code}", f"-metadata:s:s:{n}", f"title=Other {code}",
                        f"-disposition:s:{n}", flags.get(code, "0")]
    media.run([*cmd, "-c", "copy", "-c:s", "mov_text", *options, out])
    return out


def subtitles(path: Path) -> list:
    return [None if (code := s.get("tags", {}).get("language")) == "und" else code
            for s in probe(path).streams if s["codec_type"] == "subtitle"]


class Rule(unittest.TestCase):
    def left_out(self, codes, keep=("eng",), kind=MKV):
        streams = [{"codec_type": "video"}, {"codec_type": "audio", "tags": {"language": "fre"}}]
        streams += [{"codec_type": "subtitle", "tags": {"language": c} if c else {}} for c in codes]
        gone = extra_subtitles(Probe(Path("x"), kind, streams, [], [], [], {}), keep)
        return [codes[n - 2] for n in gone]

    def test_which_ones_go(self):
        for codes, keep, gone in (
                (["eng", "fre", "eng", "chi"], ["eng"], ["fre", "chi"]),
                (["fre", "chi"], ["eng"], []),                       # no English: all stay
                (["fre", None], ["eng"], []),                        # the unlabelled one may be English or not
                ([None, "eng", "und", "mis", "mul", "zxx", "qaa", "qtz", "en", "x-klingon", ""], ["eng"], []),
                (["eng", "que", "ENG", "FRE"], ["eng"], ["que", "FRE"]),  # que is a language, not private use
                (["eng", "dut", "nld", "fre"], ["eng", "nld"], ["fre"]),  # two codes for one language
                (["dut", "fre"], ["eng", "nld"], ["fre"]),
                (["nld", "fre"], ["dut"], ["fre"]),
                (["eng", "fre"], [], [])):
            with self.subTest(codes=codes, keep=keep):
                self.assertEqual(self.left_out(codes, keep), gone)
        self.assertEqual(self.left_out(["eng", "fre"], kind=AVI), [])


class EnglishOnly(Library):
    def place(self, name: str, codes=tuple(CODES)) -> Path:
        path = self.lib / "movies" / f"Film{Path(name).suffix}"
        shutil.copyfile(worldwide(name, codes), path)
        return path

    def keep(self, value) -> None:
        self.cfg = {**self.cfg, "files": {**self.cfg["files"], "keep_subtitles": value}}

    def refused(self, name: str, write) -> list[str]:
        """What is found when the muxer does something else than it was asked."""
        real = mux.write
        mux.write = lambda *args: write(real, *args)
        self.addCleanup(setattr, mux, "write", real)
        source = self.place(name)
        before = sha(source)
        result = self.swap(source, name)
        mux.write = real
        self.assertEqual((sha(source), self.saved, self.visible()), (before, [], [f"movies/{source.name}"]))
        self.assertTrue(result.differences)
        source.unlink()
        return result.differences

    def test_the_other_languages_go_and_nothing_else(self):
        for name in ("5.1.mkv", "laced-stereo.mkv", "stereo.mp4"):
            with self.subTest(name):
                source = self.place(name)
                before, old = sha(source), probe(source)
                self.assertEqual(subtitles(source), [None if c == "und" else c for c in CODES])
                trial = self.swap(source, name, dry_run=True)
                self.assertEqual((len(trial.left_out), trial.differences, sha(source)), (3, [], before))
                result = self.swap(source, name)
                self.assertEqual(result.differences, [])
                self.assertEqual([part.split("subtitle ")[1][:3] for part in result.left_out], ["fra", "spa", "deu"])
                self.assertEqual(subtitles(source), [*KEPT, "mis"])
                now = probe(source)
                self.assertEqual([s["codec_type"] for s in now.streams if s["codec_type"] != "subtitle"],
                                 ["video", "audio", "audio", "audio", "audio"])
                self.assertIn("fr", self.languages(source)[2])   # another language's sound isn't touched
                self.assertEqual((len(now.attachments), now.chapters), (len(old.attachments), old.chapters))
                self.assertTrue(decodes(source))
                self.assertEqual(sha(result.held), before)       # for a day, everything can still come back
                gone = extra_subtitles(old, ["eng"])
                self.assertEqual(compare(result.held, source, gone).differences, [])
                self.assertTrue(compare(result.held, source).differences)
                source.unlink()

    def test_all_stay(self):
        for why, keep, codes in (("no English", ["eng"], ("fre", "spa", "und")), ("switched off", None, tuple(CODES)),
                                 ("nothing named", [], tuple(CODES))):
            for name in ("stereo.mkv", "stereo.mp4"):
                with self.subTest(why, name=name):
                    self.keep(keep)
                    source = self.place(name, codes)
                    before = subtitles(source)
                    result = self.swap(source, name)
                    self.assertEqual((result.differences, result.left_out), ([], []))
                    self.assertEqual(subtitles(source), [*before, "mis"])
                    source.unlink()

    def test_a_muxer_that_loses_more_is_refused(self):
        def one_more(real, old, adds, prepared, temp, kind, dropped, work):
            return real(old, adds, prepared, temp, kind, sorted({*dropped, self.also}), work)

        for name in ("stereo.mkv", "stereo.mp4"):
            streams = probe(worldwide(name)).streams
            for n, stream in enumerate(streams):
                if n and n not in extra_subtitles(probe(worldwide(name)), ["eng"]):
                    with self.subTest(name=name, lost=n, kind=stream["codec_type"]):
                        self.also = n
                        self.refused(name, one_more)

    def test_a_muxer_that_leaves_them_in_is_refused(self):
        for name in ("stereo.mkv", "stereo.mp4"):
            with self.subTest(name):
                self.refused(name, lambda real, old, adds, prepared, temp, kind, dropped, work: real(
                    old, adds, prepared, temp, kind, dropped[1:], work))

    def test_undo_removes_only_our_tracks(self):
        self.keep(None)
        source = self.place("stereo.mkv")
        before = subtitles(source)
        self.swap(source, "stereo.mkv")
        self.keep(["eng"])
        result = self.replacer().strip(source, dry_run=False)
        self.assertEqual((result.differences, result.left_out, subtitles(source)), ([], [], before))

    def test_a_redo_and_a_second_level(self):
        source = self.place("stereo.mkv")
        self.swap(source, "stereo.mkv", code="qaa")
        for _ in range(2):
            result = self.swap(source, "stereo.mkv")
            self.assertEqual((result.differences, result.left_out), ([], []))
            self.assertEqual(subtitles(source), [*KEPT, "qaa", "mis"])

    def test_a_setting_that_makes_no_sense(self):
        for value in ("eng", ["en"], ["English"], [None]):
            with self.subTest(value), self.assertRaisesRegex(Refused, "keep_subtitles"):
                self.keep(value)
                self.replacer()

    def test_links_between_mp4_tracks(self):
        """A link to a track that was left out goes with it. Any other link has to be there."""
        source = self.place("stereo.mp4")
        old = probe(source)
        gone = extra_subtitles(old, ["eng"])
        result = self.swap(source, "stereo.mp4")
        now = probe(source)
        number = {n: int(s["id"], 0) for n, s in enumerate(old.streams)}
        kept = [n for n in number if n not in gone]
        sound, other = (next(t for t in p.movie.tracks if t.handler == "soun") for p in (old, now))
        new_number = int(now.streams[kept.index(kept[-1])]["id"], 0)
        for was, new, fine in (({"subt": [number[gone[0]]]}, {}, True),
                               ({"subt": [number[gone[0]], number[kept[-1]]]}, {"subt": [new_number]}, True),
                               ({"subt": [number[gone[0]], number[kept[-1]]]}, {}, False),
                               ({"subt": [number[kept[-1]]]}, {}, False)):
            with self.subTest(was=was, new=new):
                sound.refs, other.refs = was, new
                self.assertEqual(not any("links" in d for d in _compare_mp4(old, now, gone)), fine)
        self.assertEqual(result.differences, [])

    def test_the_command_line(self):
        source = self.place("stereo.mkv")
        config = self.tmp / "config.json"
        config.write_text(json.dumps({k: self.cfg[k] for k in ("library_root", "state_dir", "holding_dir", "files")}))

        def cli(*args, code=0):
            res = subprocess.run([sys.executable, "-m", "files", "--config", config, *map(str, args)], text=True,
                                 capture_output=True, cwd=Path(module.__file__).parent.parent)
            self.assertEqual(res.returncode, code, res.stdout + res.stderr)
            return res.stdout

        audio, srt = additions("stereo.mkv")
        said = cli("add", source, "--audio", audio.path, "--srt", srt.path)
        self.assertIn("without 3 subtitles in other languages: track 4 (subtitle fra Other fre)", said)
        original = self.root / "original.mkv"
        os.link(source, original)
        self.swap(source, "stereo.mkv")
        cli("verify", original, source, code=1)
        said = cli("verify", original, source, "--trimmed")
        self.assertEqual((said.count("left out:"), "everything else in the original" in said), (3, True))

    def test_the_day_after(self):
        source = self.place("stereo.mkv")
        held = self.swap(source, "stereo.mkv").held
        self.time += 25 * 3600
        self.assertIn("correct", self.replacer().finish_held(dry_run=False)[0])
        self.assertFalse(held.exists())
        self.assertEqual(self.saved[-1][1], Fingerprint.of(source, full=True))


if __name__ == "__main__":
    unittest.main()
