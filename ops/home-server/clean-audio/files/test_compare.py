"""The new file holds everything, the clean track is in time, and any other difference is noticed."""
import json
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from contract import media
from contract.interfaces import Addition

from . import boxes, mux
from . import compare as module
from .compare import compare, packets, probe, same_shape
from .fixtures import _CACHE, additions, clip, decodes, lag

VIDEO = ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001:duration=3"]
AUDIO = ["-f", "lavfi", "-i", "aevalsrc=0.2*sin(2*PI*300*t+20*sin(3*t)):d=3:s=48000"]


def ff(*args):
    media.run(["ffmpeg", "-v", "error", "-y", *args])


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def build(self, source: Path, adds: list[Addition], dropped=()) -> tuple[Path, list[str]]:
        kind = mux.target_kind(source)
        prepared = [mux.prepare(a, kind, self.tmp, n) for n, a in enumerate(adds)]
        out = self.tmp / f"out-{source.stem}.{kind}"
        mux.write(probe(source), adds, prepared, out, kind, dropped, self.tmp)
        result = compare(source, out, dropped, kind)
        return out, result.differences + mux.check_additions(result, adds, prepared)

    def sound(self, seconds: float = 3) -> list[Addition]:
        path = self.tmp / "sound.m4a"
        ff("-f", "lavfi", "-i", f"aevalsrc=0.2*sin(2*PI*300*t+20*sin(3*t)):d={seconds}:s=48000", "-c:a", "aac", path)
        return [Addition(path, "audio", "mis", "Clean")]


class RoundTrip(Tmp):
    def test_everything_survives_and_the_clean_track_is_in_time(self):
        for name, tracks in (("5.1.mkv", 3), ("laced-5.1.mkv", 3), ("laced-stereo.mkv", 3), ("stereo.mkv", 3),
                             ("5.1.mp4", 3), ("stereo.mp4", 3), ("stereo.avi", 1)):
            with self.subTest(name):
                adds = additions(name)
                out, differences = self.build(clip(name).path, adds)
                self.assertEqual(differences, [])
                self.assertTrue(decodes(out))
                self.assertLessEqual(abs(lag(out, 0, tracks)), 96)  # 2 ms
                now = probe(out)
                clean = now.streams[-2:]
                self.assertEqual([s["tags"]["language"] for s in clean], ["mis", "mis"])
                for s in clean:
                    self.assertFalse(any(s["disposition"].values()))
                    # Jellyfin shows an MP4 track's handler name
                    self.assertEqual(s["tags"].get("title") or s["tags"]["handler_name"], "Clean")

    def test_private_language_codes(self):
        for name in ("stereo.mkv", "stereo.mp4"):
            out, differences = self.build(clip(name).path, additions(name, "qaa"))
            self.assertEqual((differences, probe(out).streams[-1]["tags"]["language"]), ([], "qaa"))

    def test_rich_mkv(self):
        """Ordered chapters in two languages, nested tags, links, a fine time scale, cropping, cover art, flags."""
        base, rich = self.tmp / "base.mkv", self.tmp / "rich.mkv"
        ff(*VIDEO, *AUDIO, "-c:v", "libx264", "-bf", "3", "-c:a", "ac3", base)
        ff(*VIDEO, "-frames:v", "1", self.tmp / "cover.jpg")
        (self.tmp / "chapters.xml").write_text("""<?xml version="1.0"?><Chapters><EditionEntry>
            <EditionFlagOrdered>1</EditionFlagOrdered><ChapterAtom><ChapterUID>8888888888888</ChapterUID>
            <ChapterTimeStart>00:00:01.000000000</ChapterTimeStart><ChapterTimeEnd>00:00:02.500000000</ChapterTimeEnd>
            <ChapterDisplay><ChapterString>Köksträdgård</ChapterString><ChapterLanguage>swe</ChapterLanguage></ChapterDisplay>
            <ChapterDisplay><ChapterString>Garden</ChapterString><ChapterLanguage>eng</ChapterLanguage></ChapterDisplay>
            </ChapterAtom></EditionEntry></Chapters>""", encoding="utf-8")
        (self.tmp / "tags.xml").write_text("""<?xml version="1.0"?><Tags><Tag><Targets><TargetTypeValue>70</TargetTypeValue>
            </Targets><Simple><Name>COLLECTION</Name><String>Set</String></Simple></Tag></Tags>""")
        media.run(["mkvmerge", "-q", "-o", rich, "--title", "Ünï", "--chapters", self.tmp / "chapters.xml",
                   "--global-tags", self.tmp / "tags.xml", "--attachment-mime-type", "image/jpeg", "--attach-file",
                   self.tmp / "cover.jpg", "--link-to-next", "0x11223344556677889900aabbccddeeff", "--timestamp-scale",
                   "100000", "--language", "1:pt-BR", "--original-flag", "1:yes", "--cropping", "0:2,2,2,2", base],
                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"})
        out, differences = self.build(rich, self.sound())
        self.assertEqual(differences, [])
        for name, edit, word in (("crop", ["--edit", "track:v1", "--set", "pixel-crop-top=0"], "crop"),
                                 ("ietf", ["--edit", "track:a1", "--set", "language-ietf=pt-PT"], "language_ietf"),
                                 ("link", ["--edit", "info", "--delete", "next-uid"], "next_segment_uid"),
                                 ("date", ["--edit", "info", "--delete", "date"], "date_utc"),
                                 ("tags", ["--tags", "global:"], "COLLECTION"),
                                 ("chapters", ["--chapters", ""], "chapter"),
                                 ("cover", ["--delete-attachment", "1"], "cover")):
            with self.subTest(name):
                bad = self.tmp / "bad.mkv"
                shutil.copy(out, bad)
                media.run(["mkvpropedit", "-q", bad, *edit])
                self.assertTrue(any(word in d for d in compare(rich, bad).differences))

    def test_the_interlaced_flag(self):
        """mkvmerge drops it. It's put back, and its loss would be noticed."""
        source = self.tmp / "tv.mkv"
        shutil.copy(clip("laced-stereo.mkv").path, source)
        media.run(["mkvpropedit", "-q", source, "--edit", "track:v1", "--set", "interlaced=1", "--set", "field-order=1"])
        out, differences = self.build(source, additions("laced-stereo.mkv"))
        self.assertEqual((differences, boxes.mkv_pictures(out)[1][0x9A], decodes(out)), ([], b"\1", True))
        media.run(["mkvpropedit", "-q", out, "--edit", "track:v1", "--delete", "interlaced"])
        self.assertTrue(any("interlaced" in d for d in compare(source, out).differences))

    def test_a_clean_track_out_of_time(self):
        """Later or earlier than the film, by less than a second."""
        for name, shifts in (("stereo.mkv", (100, 900)), ("stereo.mp4", (200,))):
            good = additions(name)[0]
            for ms in shifts:
                late, early = self.tmp / f"late{ms}.mka", self.tmp / f"early{ms}.m4a"
                media.run(["mkvmerge", "-q", "-o", late, "--sync", f"0:{ms}", good.path])
                ff("-ss", str(ms / 1000 + 0.05), "-i", good.path, "-c:a", "aac", early)
                for path, word in ((late, "starts at"), (early, "ends at")):
                    with self.subTest(name=name, path=path.name):
                        found = self.build(clip(name).path, [Addition(path, "audio", "mis", "Clean")])[1]
                        self.assertTrue(any(word in d for d in found), found)

    def test_a_film_whose_sound_starts_late(self):
        """The clean track starts at 0 of the file, so it has to hold the silence before the sound."""
        source = self.tmp / "late.mkv"
        media.run(["mkvmerge", "-q", "-o", source, "--sync", "1:500", clip("stereo.mkv").path])
        good = additions("stereo.mkv")[0]
        self.assertTrue(any("ends at" in d for d in self.build(source, [good])[1]))
        whole = self.tmp / "whole.m4a"
        ff("-i", good.path, "-af", "adelay=500:all=1", "-c:a", "aac", whole)
        out, differences = self.build(source, [Addition(whole, "audio", "mis", "Clean")])
        self.assertEqual(differences, [])

    def test_other_codecs(self):
        many, m4v = self.tmp / "many.mkv", self.tmp / "hevc.m4v"
        ff(*VIDEO, *AUDIO * 5, *[a for n in range(6) for a in ("-map", n)], "-c:v", "libx265", "-preset", "ultrafast",
           "-x265-params", "log-level=none", "-strict", "-2", "-c:a:0", "libopus", "-c:a:1", "truehd", "-c:a:2", "flac",
           "-c:a:3", "eac3", "-c:a:4", "dca", many)
        ff(*VIDEO, "-frames:v", "1", self.tmp / "cover.jpg")
        ff(*VIDEO, *AUDIO, *AUDIO, "-i", self.tmp / "cover.jpg", *[a for n in range(4) for a in ("-map", n)], "-c:v:0",
           "libx265", "-tag:v:0", "hvc1", "-x265-params", "log-level=none", "-preset", "ultrafast", "-c:v:1", "copy",
           "-disposition:v:1", "attached_pic", "-c:a", "aac", "-disposition:a", "0", "-metadata", "show=Garden",
           "-movflags", "+faststart", "-f", "mp4", m4v)
        for source in (many, m4v):
            with self.subTest(source.name):
                self.assertEqual(self.build(source, self.sound())[1], [])
        self.assertTrue(boxes.read(self.tmp / "out-hevc.mp4").faststart)

    def test_damaged_clean_track_beside_opus(self):
        """ffmpeg 8 complains about good Opus tracks. That is ignored, and a complaint about ours isn't."""
        source, adds = self.tmp / "opus.mkv", self.sound()
        ff(*VIDEO, *AUDIO, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "libopus", source)
        self.assertEqual(self.build(source, adds)[1], [])
        data = bytearray(adds[0].path.read_bytes())
        middle = data.index(b"mdat") + 8000
        data[middle:middle + 2000] = b"\xff" * 2000
        adds[0].path.write_bytes(data)
        self.assertRegex("\n".join(self.build(source, adds)[1]), r"doesn't decode cleanly: \[aac @")

    def test_avi_with_b_frames(self):
        """AVI has no B-frame times, so the picture must decode to the same frames in the same order."""
        for codec in ("mpeg4", "libxvid"):
            with self.subTest(codec):
                avi = self.tmp / f"{codec}.avi"
                ff(*VIDEO, *AUDIO, "-c:v", codec, "-bf", "2", "-c:a", "ac3", "-metadata", "title=Garden", "-metadata",
                   "artist=Someone", avi)
                out, differences = self.build(avi, self.sound())
                self.assertEqual(differences, [])
                frames = [media.run(["ffmpeg", "-v", "error", "-i", p, "-map", "0:v", "-f", "framemd5", "-"]).stdout
                          for p in (avi, out)]
                hashes = [[ln.split(b",")[-1] for ln in f.splitlines() if not ln.startswith(b"#")] for f in frames]
                self.assertEqual(*hashes)
                self.assertGreater(len(hashes[0]), 60)


class WrittenByFfmpeg(Tmp):
    """mkvmerge rewrites some things in an MKV that ffmpeg or HandBrake wrote. Those pass, and a real change doesn't."""

    def film(self, *codec: str) -> tuple[Path, Path]:
        """(source, new file), with colours, key pictures every second and a subtitle of two lines."""
        srt, source = self.tmp / "in.srt", self.tmp / "ffmpeg.mkv"
        srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nWe should look\nat the garden\n\n")
        ff(*VIDEO, *AUDIO, "-i", srt, "-map", "0", "-map", "1", "-map", "2", "-pix_fmt", "yuv420p", *codec, "-g", "24",
           "-color_range", "tv", "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
           "-c:a", "ac3", "-c:s", "srt", source)
        out, differences = self.build(source, self.sound())
        self.assertEqual(differences, [])
        return source, out

    def rewritten(self, source: Path, out: Path, stream: int) -> tuple[object, list[tuple[bytes, bytes]]]:
        """The check for this track, and every packet that isn't the same any more."""
        films, reads = [probe(source), probe(out)], [packets(source)[stream], packets(out)[stream]]
        track = films[0].streams[stream]
        pairs = list(zip(*(module._contents(f, [(f.streams[stream], p)], self.tmp) for f, p in zip(films, reads))))
        self.assertNotIn(None, [x for pair in pairs for x in pair])
        same = module._REWRITES[track["codec_name"]](module._settings(films[0], track))
        changed = [(a, b) for a, b in pairs if a != b]
        self.assertTrue(changed and all(same(a, b) for a, b in changed))
        for a, b in changed:
            self.assertFalse(same(a, b[:-1] + bytes([b[-1] ^ 1])))
            self.assertFalse(same(a, b[:-1]))
            self.assertFalse(same(a, b + b[-1:]))
        return same, changed

    def test_hevc(self):
        source, out = self.film("-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:min-keyint=24")
        same, changed = self.rewritten(source, out, 0)
        self.assertGreater(len(changed), 1)  # not only the first picture
        was, now = changed[-1]
        extra = module._units(now[:-len(was)], 4)
        self.assertEqual({u[0] >> 1 & 63 for u in extra} - {32, 33, 34, 39}, set())
        other = extra[0][:-1] + bytes([extra[0][-1] ^ 1])
        self.assertFalse(same(was, len(other).to_bytes(4, "big") + other + was))
        self.assertFalse(same(was, was + now[:-len(was)]))

    def test_h264(self):
        source, out = self.film("-c:v", "libx264", "-preset", "ultrafast", "-b:v", "3M", "-maxrate", "3M", "-bufsize",
                                "3M", "-x264-params", "aud=1:nal-hrd=cbr:filler=1")
        same, changed = self.rewritten(source, out, 0)
        kinds = {u[0] & 31 for was, _ in changed for u in module._units(was, 4)}
        self.assertLessEqual({9, 12}, kinds)
        was, now = max(changed, key=lambda c: len(module._units(c[1], 4)))
        units = module._units(now, 4)
        self.assertFalse(same(was, b"".join(len(u).to_bytes(4, "big") + u for u in units[1:])))
        self.assertFalse(same(was, b"".join(len(u).to_bytes(4, "big") + u for u in reversed(units))))

    def test_a_wrong_profile_in_the_header(self):
        """As in one real file. The settings themselves are right, so players show the same."""
        source, _ = self.film("-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "baseline")
        settings = module._settings(probe(source), probe(source).streams[0])
        data = source.read_bytes()
        self.assertEqual(data.count(settings), 1)
        source.write_bytes(data.replace(settings, settings[:2] + b"\0" + settings[3:]))
        out, differences = self.build(source, self.sound())
        self.assertEqual(differences, [])
        was, now = (module._settings(probe(p), probe(p).streams[0]) for p in (source, out))
        self.assertEqual((was[2], now), (0, settings))
        for n in range(len(now)):
            self.assertFalse(module._same_h264_settings(was, now[:n] + bytes([now[n] ^ 1]) + now[n + 1:]), n)

    def test_subtitles(self):
        source, out = self.film("-c:v", "libx264", "-preset", "ultrafast")
        same, changed = self.rewritten(source, out, 2)
        self.assertEqual(changed, [(b"We should look\nat the garden", b"We should look\r\nat the garden")])
        for now in (b"We should look at the garden", b"We should look\r\n\r\nat the garden", b"at the garden"):
            self.assertFalse(same(changed[0][0], now))

    def test_many_subtitles_take_one_more_read(self):
        """Films with forty of them exist, and a read takes minutes."""
        first, _ = self.film("-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:min-keyint=24")
        source = self.tmp / "many.mkv"
        ff("-i", first, "-map", "0:v", "-map", "0:s", "-map", "0:a", *["-map", "0:s"] * 4, "-c", "copy", source)
        out, differences = self.build(source, self.sound())
        self.assertEqual(differences, [])
        with unittest.mock.patch.object(module, "popen", wraps=module.popen) as started:
            self.assertEqual(compare(source, out).differences, [])
        self.assertEqual(sum(c.args[0][0] == "ffmpeg" for c in started.call_args_list), 2)
        srt = self.tmp / "other.srt"
        srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nWe should look\nin the garden\n\n")
        for wrong in (1, 5):  # track 2 is the sound
            maps = ["-map", "0:v", "-map", "0:s", "-map", "0:a", *["-map", "0:s"] * 4]
            maps[{1: 3, 5: 11}[wrong]] = "1:s"
            changed = self.tmp / f"changed{wrong}.mkv"
            ff("-i", first, "-i", srt, *maps, "-c", "copy", "-c:s", "srt", changed)
            out, _ = self.build(changed, self.sound())
            differences = compare(source, out).differences
            self.assertEqual([d.split(" ")[1] for d in differences if "different content" in d], [str(wrong)], differences)

    def test_a_read_that_fails(self):
        """The new file ends too early for the second read: an error, never a pass."""
        source, out = self.film("-c:v", "libx264", "-preset", "ultrafast")
        listed = packets(out)
        out.write_bytes(b"nothing")
        film = module.Probe(**{**vars(probe(source)), "path": out})
        with self.assertRaises(module.ToolFailed):
            list(module._contents(film, [(film.streams[2], listed[2])], self.tmp))

    def test_a_changed_picture_beside_harmless_ones(self):
        """In a key picture that also got copies of the settings."""
        source, out = self.film("-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:min-keyint=24")
        keys = [p for p in json.loads(media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "packet=pos,size,flags", "-of", "json", out]).stdout)["packets"]
                if "K" in p["flags"]]
        data = bytearray(out.read_bytes())
        data[int(keys[1]["pos"]) + int(keys[1]["size"]) - 40] ^= 1
        out.write_bytes(data)
        self.assertTrue(any("track 0" in d and "different content" in d for d in compare(source, out).differences))

    def test_the_order_of_the_colours(self):
        one, two = bytes.fromhex("55ba810155b1810155bb8101"), bytes.fromhex("55b1810155bb810155ba8101")
        self.assertTrue(boxes.same_setting(0x55B0, one, two))
        for other in ("55b1810155bb810155ba8102", "55b1810155bb8101", "55b1810155bb810155ba810155ba8101", "", "00"):
            self.assertFalse(boxes.same_setting(0x55B0, one, bytes.fromhex(other)), other)
        self.assertFalse(boxes.same_setting(0x54B0, one, two))

    def test_a_comma_in_the_name(self):
        """One such episode also has zeros for its id."""
        for name, uid in (("Cabbages, Beans, and Leeks.mkv", None), ("Beans, and =@Leeks (1).mkv", "00" * 16)):
            source = self.tmp / name
            shutil.copy(clip("stereo.mkv").path, source)
            if uid:
                media.run(["mkvpropedit", "-q", source, "--edit", "info", "--set", f"segment-uid={uid}"])
            was, (out, differences) = module.identify(source), self.build(source, additions("stereo.mkv"))
            self.assertEqual(differences, [])
            uids = [i["container"]["properties"]["segment_uid"] for i in (was, module.identify(out))]
            self.assertEqual(uids[0], uids[1])
            self.assertEqual(uids[0], uid or uids[0])

    def test_a_shape_given_as_a_ratio(self):
        source = self.tmp / "ratio.mkv"
        shutil.copy(clip("stereo.mkv").path, source)
        wide, high = (int.from_bytes(boxes.mkv_pictures(source)[1][k], "big") for k in boxes.PIXELS)
        media.run(["mkvpropedit", "-q", source, "--edit", "track:v1", "--set", "display-width=16", "--set", "display-height=9"])
        out, differences = self.build(source, additions("stereo.mkv"))
        self.assertEqual(differences, [])
        self.assertNotEqual(boxes.mkv_pictures(out)[1][0x54B0], b"\x10")
        media.run(["mkvpropedit", "-q", out, "--edit", "track:v1", "--set", f"display-width={wide * 3 // 4}", "--set",
                   f"display-height={high}"])
        self.assertTrue(any("picture setting 0x54b0" in d for d in compare(source, out).differences))
        for was, now, pixels, same in (((16, 9), (1280, 720), (1280, 720), True), ((16, 9), (1024, 576), (720, 576), True),
                                       ((16, 9), (853, 480), (720, 480), True), ((4, 3), (1280, 720), (1280, 720), False),
                                       ((16, 9), (1280, 700), (1280, 720), False), ((16, 9), (640, 360), (1280, 720), False),
                                       ((1280, 720), (1280, 720), (1920, 1080), False), ((0, 0), (0, 0), (1280, 720), False)):
            self.assertEqual(same_shape(was, now, pixels), same, (was, now, pixels))


class Differences(Tmp):
    """Every kind of loss is reported. The good file is changed in one way at a time."""

    @classmethod
    def setUpClass(cls):
        cls.shared = {}
        for name in ("5.1.mkv", "5.1.mp4"):
            source = clip(name).path
            kind = mux.target_kind(source)
            work = Path(tempfile.mkdtemp(dir=_CACHE))
            prepared = [mux.prepare(a, kind, work, n) for n, a in enumerate(additions(name))]
            out = work / f"good.{kind}"
            mux.write(probe(source), additions(name), prepared, out, kind, (), work)
            cls.shared[name] = source, out, prepared

    def noticed(self, name, bad, *words):
        found = compare(self.shared[name][0], bad).differences
        self.assertTrue(any(all(w in d for w in words) for d in found), found)

    def test_mkv_edits(self):
        _, good, _ = self.shared["5.1.mkv"]
        for edit, word in ((["--edit", "track:a1", "--set", "flag-default=0"], "default"),
                           (["--edit", "track:s2", "--set", "flag-forced=0"], "forced"),
                           (["--edit", "track:s3", "--set", "flag-hearing-impaired=0"], "hearing_impaired"),
                           (["--edit", "track:a3", "--set", "flag-commentary=0"], "comment"),
                           (["--edit", "track:a2", "--set", "name=Other"], "title"),
                           (["--edit", "track:a2", "--set", "language=ger"], "language"),
                           (["--edit", "info", "--set", "title=Other"], "title"),
                           (["--edit", "info", "--set", "segment-uid=1"], "segment_uid"),
                           (["--chapters", ""], "chapters"),
                           (["--tags", "all:"], "COMMENT"),
                           (["--delete-attachment", "1"], "attachment"),
                           (["--attachment-name", "x.ttf", "--update-attachment", "1"], "filename"),
                           (["--attachment-mime-type", "a/b", "--update-attachment", "1"], "mimetype")):
            with self.subTest(word):
                bad = self.tmp / "bad.mkv"
                shutil.copy(good, bad)
                if word == "segment_uid":
                    edit = [*edit[:3], "segment-uid=" + "11" * 16]
                media.run(["mkvpropedit", "-q", bad, *edit])
                self.noticed("5.1.mkv", bad, word)

    def test_lost_and_moved_streams(self):
        _, good, _ = self.shared["5.1.mkv"]
        for args, words in ((["--subtitle-tracks", "4,5"], ["track"]), (["--no-video"], ["track"]),
                            (["--sync", "1:12"], ["track 1", "moved"]), (["--no-attachments"], ["attachment"])):
            with self.subTest(args):
                bad = self.tmp / "bad.mkv"
                media.run(["mkvmerge", "-q", "-o", bad, *args, good])
                self.noticed("5.1.mkv", bad, *words)

    def test_ffmpeg_would_lose_things_from_an_mkv(self):
        """Why mkvmerge writes the MKVs."""
        source, _, _ = self.shared["5.1.mkv"]
        ff("-copyts", "-i", source, "-map", "0", "-c", "copy", self.tmp / "ff.mkv")
        self.noticed("5.1.mkv", self.tmp / "ff.mkv", "segment_uid")

    def test_one_flipped_byte(self):
        for name in self.shared:
            source, good, _ = self.shared[name]
            packets = json.loads(media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                            "packet=pos,size", "-of", "json", good]).stdout)["packets"]
            data = bytearray(good.read_bytes())
            data[int(packets[20]["pos"]) + int(packets[20]["size"]) // 2] ^= 1
            bad = self.tmp / f"bad{source.suffix}"
            bad.write_bytes(data)
            with self.subTest(name):
                self.noticed(name, bad, "track 0", "different content")

    def test_mp4_edits(self):
        source, good, _ = self.shared["5.1.mp4"]
        tracks = boxes.read(good).tracks
        bad = self.tmp / "bad.mp4"
        shutil.copy(good, bad)
        boxes.set_choice(bad, tracks[2].id, True, tracks[2].group)
        self.noticed("5.1.mp4", bad, "default")
        shutil.copy(good, bad)
        boxes.set_choice(bad, tracks[1].id, True, 7)
        self.noticed("5.1.mp4", bad, "alternate group")
        ff("-i", source, "-map", "0:v", "-map", "0:a", "-map", "0:s", "-map_chapters", "-1", "-c", "copy", bad)
        self.noticed("5.1.mp4", bad, "chapters")

    def test_mp4_that_ffmpeg_cannot_copy(self):
        path = self.tmp / "timecode.mp4"
        ff(*VIDEO, *AUDIO, "-c:v", "libx264", "-c:a", "aac", "-timecode", "01:00:00:00", path)
        with self.assertRaisesRegex(mux.Unsuitable, "tmcd"):
            self.build(path, self.sound())

    def test_bad_additions(self):
        source = clip("stereo.mkv").path
        self.assertTrue(any("ends at" in d for d in self.build(source, self.sound(30))[1]))
        good = self.sound()[0]
        raw = self.tmp / "raw.aac"
        ff("-i", good.path, "-c", "copy", raw)
        empty = self.tmp / "empty.srt"
        empty.write_text("")
        for a in (Addition(raw, "audio", "mis", "Clean"), Addition(good.path, "audio", "eng", "Clean"),
                  Addition(empty, "subtitle", "mis", "Clean")):
            with self.subTest(a.path.name), self.assertRaises(Exception):
                self.build(source, [a])

    def test_the_added_track_is_checked_too(self):
        source, good, prepared = self.shared["5.1.mkv"]
        adds = additions("5.1.mkv")
        for edit, word in ((["--edit", "track:a4", "--set", "flag-default=1"], "default"),
                           (["--edit", "track:a4", "--set", "language=eng"], "should be"),
                           (["--edit", "track:s4", "--set", "flag-forced=1"], "forced")):
            bad = self.tmp / "bad.mkv"
            shutil.copy(good, bad)
            media.run(["mkvpropedit", "-q", bad, *edit])
            found = mux.check_additions(compare(source, bad), adds, prepared)
            self.assertTrue(any(word in d for d in found), found)


if __name__ == "__main__":
    unittest.main()
