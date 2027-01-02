"""Decoding, encoding, lining up, and the removal methods, on generated sound."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from contract import media
from contract.config import load_config
from contract.interfaces import Span
from contract.media import RATE, make_clip, read_audio, script_audio
from contract.record import WordRecord

from pipeline import audio
from pipeline.audio import ModelMissing, Patch
from pipeline.cut import LONGEST, CutError, Cutter, _groups
from pipeline.remove import (MdxSeparator, RememberLast, channel_groups, make_method, merge_spans, method_for, resample)
from pipeline.standins import TrueBackground
from pipeline.timing import Level, fit

MODELS = os.environ.get("CLEAN_AUDIO_MODELS")
LINES = ["We should look at the garden today.", "What the banana are you doing?"]


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def lag(a, b, most=3000):
    """How many samples later b is than a."""
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    size = 1 << (2 * n).bit_length()
    fits = np.fft.irfft(np.fft.rfft(b, size) * np.conj(np.fft.rfft(a, size)), size)
    fits = np.concatenate([fits[-most:], fits[:most + 1]])
    return int(fits.argmax()) - most


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class Streams(Temp):
    def encoded(self, source, name="clean.m4a", patches=()):
        stream = audio.choose_audio(audio.probe(source).audio)
        return audio.encode(audio.patched(source, stream, patches), stream, self.tmp / name,
                            audio.bitrate(load_config(), stream.channels))

    def test_the_clean_track_lines_up_however_it_is_muxed(self):
        """Alone, and beside the original the way files/ does it: mkvmerge for MKV and AVI, ffmpeg -copyts for MP4.
        (Without -copyts ffmpeg moves the original, whatever is added to it.)"""
        for kind, layout in ((".mkv", "stereo"), (".mkv", "5.1"), (".mp4", "stereo"), (".avi", "stereo")):
            clip = make_clip(self.tmp / f"a{kind}", LINES, layout)
            clean = self.encoded(clip.path)
            original = read_audio(clip.path).sum(0)
            self.assertLess(abs(audio.probe(clean).duration - original.size / RATE), 0.05)
            out = self.tmp / ("m.mp4" if kind == ".mp4" else "m.mkv")
            if kind == ".mp4":
                ffmpeg("-copyts", "-i", clip.path, "-i", clean, "-map", "0:v", "-map", "0:a", "-map", "1:a", "-c",
                       "copy", out)
            else:
                subprocess.run(["mkvmerge", "-q", "-o", out, clip.path, clean], check=True)
            last = len(audio.probe(out).audio) - 1
            for path, stream in ((clean, "0:a:0"), (out, f"0:a:{last}"), (out, "0:a:0")):
                with self.subTest(source=kind, layout=layout, file=path.name, stream=stream):
                    self.assertLess(abs(lag(original, read_audio(path, stream).sum(0))), 0.003 * RATE)

    def test_a_track_that_starts_late(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, extras=False)
        ffmpeg("-i", clip.path, "-itsoffset", "0.7", "-i", clip.path, "-map", "0:v", "-map", "1:a", "-c", "copy",
               self.tmp / "late.mkv")
        late = read_audio(self.tmp / "late.mkv").sum(0)
        # ffmpeg adds the priming to the offset here, so this is only roughly 0.7 s.
        self.assertLess(abs(lag(clip.mix.sum(0)[:len(late)], late, 40000) - 0.7 * RATE), 0.03 * RATE)
        clean = self.encoded(self.tmp / "late.mkv")
        self.assertLess(abs(lag(late, read_audio(clean).sum(0))), 0.003 * RATE)
        wav = audio.Wav(audio.listening_wav(self.tmp / "late.mkv", audio.probe(self.tmp / "late.mkv").audio[0],
                                            self.tmp / "l.wav"))
        self.assertEqual(float(np.abs(wav.read(0, 11000)).max()), 0.0)
        self.assertGreater(float(np.abs(wav.read(0, wav.samples)).max()), 0.1)

    def test_a_track_that_changes_its_channels(self):
        """A stereo ident before a 5.1 film: six channels from the start, and nothing moves."""
        tone = "sine=440:r=48000:d={}"
        for ident in (0.032, 3.008):  # whole AC-3 frames
            with self.subTest(ident=ident):
                ffmpeg("-f", "lavfi", "-i", tone.format(ident), "-ac", "2", "-c:a", "ac3", self.tmp / "a.ac3")
                ffmpeg("-f", "lavfi", "-i", tone.format(2), "-af", "adelay=1000,pan=5.1(side)|FC=c0", "-c:a", "ac3",
                       self.tmp / "b.ac3")
                both = self.tmp / "both.ac3"
                both.write_bytes((self.tmp / "a.ac3").read_bytes() + (self.tmp / "b.ac3").read_bytes())
                ffmpeg("-i", both, "-c", "copy", self.tmp / "both.mkv")
                stream = self.stream(0, layout="5.1(side)", channels=6)  # what a real file of this kind says
                sound = np.concatenate(list(audio.blocks(self.tmp / "both.mkv", stream)), axis=1)
                self.assertLess(abs(sound.shape[1] / RATE - ident - 3), 0.05)
                skip = round((ident + 0.1) * RATE)  # the decoder itself clicks for 3 ms at the change
                starts = (np.flatnonzero(np.abs(sound[2][skip:]) > 0.02)[0] + skip) / RATE
                self.assertLess(abs(starts - ident - 1), 0.02)

    def test_a_failed_read_is_an_error(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, extras=False)
        stream = audio.choose_audio(audio.probe(clip.path).audio)
        with self.assertRaises(audio.SoundError):
            list(audio.blocks(self.tmp / "gone.mkv", stream))

    def test_channels_keep_their_places(self):
        for source_layout, channels, says in (("5.1(side)", 6, "5.1"), ("5.1", 6, "5.1"), ("7.1", 8, "7.1"),
                                              ("mono", 1, "mono")):
            t = np.arange(2 * RATE) / RATE
            tones = np.stack([0.2 * np.sin(2 * np.pi * (60 if i == 3 else 300 + 200 * i) * t)
                              for i in range(channels)]).astype("<f4")
            path = self.tmp / "tones.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", str(channels),
                            "-channel_layout", source_layout, "-i", "-", "-c:a", "flac", str(path)],
                           input=tones.T.tobytes(), check=True)
            clean = self.encoded(path)
            info = audio.probe(clean).audio[0]
            got = read_audio(clean)
            with self.subTest(source_layout):
                self.assertEqual((info.codec, info.channels, info.layout), ("aac", channels, says))
                for i in range(channels):
                    freq = np.fft.rfft(got[i, RATE // 2:RATE // 2 + RATE]).__abs__().argmax()
                    self.assertEqual(freq, 60 if i == 3 else 300 + 200 * i)

    def test_patches_change_nothing_else(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, "5.1")
        stream = audio.choose_audio(audio.probe(clip.path).audio)
        whole = np.concatenate(list(audio.blocks(clip.path, stream)), axis=1)
        self.assertTrue(np.array_equal(whole, np.concatenate(list(audio.blocks(clip.path, stream, 0.31)), axis=1)))
        patches = []
        for a, b in ((100, 5000), (RATE - 50, 3 * RATE), (whole.shape[1] - 10, whole.shape[1])):
            np.save(self.tmp / f"{a}.npy", np.full((6, b - a), 0.5, np.float32))
            patches.append(Patch(a, b, self.tmp / f"{a}.npy"))
        out = np.concatenate(list(audio.patched(clip.path, stream, patches)), axis=1)
        expected = whole.copy()
        for p in patches:
            expected[:, p.start:p.end] = 0.5
        self.assertTrue(np.array_equal(out, expected))

    def test_what_the_checker_listens_to(self):
        self.assertEqual(set(audio.listening_mixes(self.stream(0, layout="stereo"))), {"main"})
        mixes = audio.listening_mixes(self.stream(0, layout="5.1", channels=6))
        self.assertEqual(set(mixes), {"main", "downmix", "outside"})
        self.assertEqual(mixes["outside"][2], 0)
        for mix in mixes.values():
            self.assertTrue(0.98 < sum(mix) < 1.25 and mix[3] == 0, mix)

    def test_a_voice_in_opposite_phase_doesnt_vanish(self):
        voice, music, words, _ = script_audio(["We look at the garden.", "What the banana are you doing?"])
        a, b = (int(x * RATE) for x in (words[5].start - 0.1, words[-1].end + 0.1))

        def level(layout, mix, voices, part=slice(a, b)):
            names = audio.speakers(layout, 6 if layout == "5.1" else 2)
            sound = np.stack([voice[0] * voices.get(n, 0) + 0.3 * music[i % 2] for i, n in enumerate(names)])
            media.write_wav(self.tmp / "a.wav", sound.astype(np.float32), layout)
            wav = audio.Wav(audio.listening_wav(self.tmp / "a.wav", audio.probe(self.tmp / "a.wav").audio[0],
                                                self.tmp / "b.wav", mix))
            heard = wav.read(0, wav.samples)
            mono = resample(voice[:1], wav.samples)[0]
            at = slice(part.start // 3, part.stop // 3)
            return float((heard[at] * mono[at]).sum() / (mono[at] ** 2).sum())
        self.assertGreater(abs(level("stereo", "main", {"FL": 1, "FR": -1})), 0.9)
        self.assertGreater(abs(level("stereo", "main", {"FL": -0.8, "FR": 0.7})), 0.7)
        self.assertGreater(abs(level("5.1", "outside", {"BL": 0.6, "BR": -0.6})), 0.18)
        for part in (slice(0, a), slice(a, b)):
            self.assertAlmostEqual(level("stereo", "main", {"FL": 1, "FR": 1}, part), 1, delta=0.02)
            self.assertAlmostEqual(level("stereo", "main", {"FL": 1}, part), 0.5, delta=0.02)

    def test_only_the_stretch_in_opposite_phase_is_mixed_differently(self):
        rng = np.random.default_rng(0)
        left = rng.normal(0, 0.1, 10 * audio.LISTEN_RATE).astype(np.float32)
        other = rng.normal(0, 0.1, len(left)).astype(np.float32)
        a, b = 4 * audio.LISTEN_RATE, 6 * audio.LISTEN_RATE
        right = 0.7 * left + 0.7 * other
        right[a:b] = -left[a:b]
        sound, weights = np.stack([left, right]), np.array([0.5, 0.5], np.float32)
        for size in (1000, 70000):  # however the blocks fall
            out = np.concatenate(list(audio._mixed((sound[:, i:i + size] for i in range(0, len(left), size)), weights)))
            self.assertEqual(len(out), len(left))
            self.assertLess(np.abs(out[a:b] - left[a:b]).max(), 1e-6)
            plain = np.r_[0:a - 2 * audio.HOP, b + 2 * audio.HOP:len(left)]
            self.assertLess(np.abs(out - sound.mean(0))[plain].max(), 1e-6)

    @staticmethod
    def stream(index, default=False, layout="stereo", channels=2):
        return audio.AudioStream(index, "eng", "", "aac", channels, layout, RATE, default, False)

    def test_what_plays_by_default(self):
        streams = [self.stream(0), self.stream(1), self.stream(2, True), self.stream(3, True)]
        self.assertEqual(audio.plays_by_default(streams).index, 2)
        self.assertEqual(audio.plays_by_default(streams[:2]).index, 0)

    def test_windows(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, extras=False)
        stream = audio.choose_audio(audio.probe(clip.path).audio)
        whole = np.concatenate(list(audio.blocks(clip.path, stream)), axis=1)
        wanted = [(0, 1000), (500, 90000), (60000, 70000), (whole.shape[1] - 5, whole.shape[1] + 500)]
        for (a, b), got in zip(wanted, audio.windows(clip.path, stream, wanted), strict=True):
            self.assertTrue(np.array_equal(got, whole[:, a:b]))

    def test_the_right_track_is_chosen(self):
        info = audio.probe(make_clip(self.tmp / "a.mkv", LINES).path)
        self.assertEqual((audio.choose_audio(info.audio).index, info.languages), (0, {"eng", "fra"}))
        a = audio.AudioStream(0, "jpn", "", "aac", 6, "5.1", 48000, True, False)
        b = audio.AudioStream(1, "eng", "Commentary", "aac", 2, "stereo", 48000, False, True)
        c = audio.AudioStream(2, "eng", "", "aac", 2, "stereo", 48000, False, False)
        self.assertIs(audio.choose_audio([a, b, c]), c)
        self.assertIs(audio.choose_audio([a, b]), a)

    def test_bitrates(self):
        config = load_config()
        self.assertEqual([audio.bitrate(config, n) for n in (1, 2, 3, 6, 8, 12)], [96, 192, 384, 384, 512, 512])

    def test_long_listening_is_split_in_a_pause(self):
        rate = audio.LISTEN_RATE
        sound = np.random.default_rng(1).normal(0, 0.1, 70 * rate).astype(np.float32)
        sound[int(24 * rate):int(24.5 * rate)] = 0
        path = self.tmp / "n.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "-", "-c:a",
                        "pcm_s16le", str(path)], input=sound.tobytes(), check=True)
        pieces = list(audio.Wav(path).pieces(30))
        self.assertTrue(24 < pieces[1][0] < 24.5)
        self.assertEqual(sum(len(p) for _, p in pieces), 70 * rate)


class Methods(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config()
        cls.clips = {}
        for layout in ("stereo", "5.1"):
            voice, background, words, cues = script_audio(LINES, layout)
            cls.clips[layout] = media.Clip(Path("x"), layout, cues, words, voice + background, voice, background)

    def test_only_the_spans_change_and_the_voice_goes(self):
        for layout, clip in self.clips.items():
            w = clip.find("banana")[0]
            span = Span(w.start - 0.05, w.end + 0.05)
            for name in ("centre-mute", "centre-separate", "mix-separate", "silence"):
                if name.startswith("centre") and layout == "stereo":
                    with self.assertRaises(ValueError):
                        make_method(name, TrueBackground(clip)).remove(clip.mix, RATE, layout, [span])
                    continue
                out = make_method(name, TrueBackground(clip)).remove(clip.mix, RATE, layout, [span])
                a, b = round(span.start * RATE), round(span.end * RATE)
                with self.subTest(layout=layout, method=name):
                    self.assertTrue(np.array_equal(out[:, :a], clip.mix[:, :a]))
                    self.assertTrue(np.array_equal(out[:, b:], clip.mix[:, b:]))
                    inside = slice(a + 960, b - 960)
                    if name.endswith("separate"):
                        self.assertLess(np.abs(out - clip.background)[:, inside].max(), 0.002)
                    elif name == "centre-mute":
                        self.assertEqual(np.abs(out[2, inside]).max(), 0)
                        others = [0, 1, 3, 4, 5]
                        self.assertTrue(np.array_equal(out[others], clip.mix[others]))
                    else:
                        self.assertEqual(np.abs(out[:, inside]).max(), 0)

    def test_fades_lie_inside(self):
        ones = np.ones((2, RATE), np.float32)
        out = make_method("silence", None, 0.02).remove(ones, RATE, "stereo", [Span(0.3, 0.5)])
        self.assertTrue(1 > out[0, round(0.3 * RATE)] > 0.99)
        self.assertLess(float(np.abs(np.diff(out[0])).max()), 0.002)  # no click
        out = make_method("silence", None, 0.02).remove(ones, RATE, "stereo", [Span(0.0, 0.2)])
        self.assertEqual(out[0, 0], 0)

    def test_no_centre_falls_back_to_the_stereo_method(self):
        sep = TrueBackground(self.clips["stereo"])
        self.assertEqual(method_for(self.config, "stereo", 2, sep).name, "mix-separate")
        self.assertEqual(method_for(self.config, "5.1(side)", 6, sep).name, "centre-separate")
        self.assertEqual(method_for(self.config, "quad", 4, sep).name, "mix-separate")
        self.assertEqual(method_for(load_config(audio={"remover": "centre-mute"}), "5.1", 6, None).name, "centre-mute")
        with self.assertRaises(ModelMissing):
            method_for(self.config, "stereo", 2, None)

    def test_channel_groups_leave_the_subwoofer(self):
        self.assertEqual(channel_groups("5.1(side)", 6), [[0, 1], [4, 5], [2]])
        self.assertEqual(channel_groups("7.1", 8), [[0, 1], [4, 5], [6, 7], [2]])
        self.assertEqual(channel_groups("mono", 1), [[0]])

    def test_spans_are_merged(self):
        self.assertEqual(merge_spans([Span(3, 4), Span(1, 2), Span(1.5, 2.5), Span(2.52, 2.9)], 0.05),
                         [Span(1, 2.9), Span(3, 4)])

    def test_the_same_window_is_separated_once(self):
        inner = TrueBackground(self.clips["stereo"])
        sep = RememberLast(inner)
        a = sep.background(self.clips["stereo"].mix, RATE)
        a[:] = 0
        self.assertGreater(np.abs(sep.background(self.clips["stereo"].mix, RATE)).max(), 0)
        self.assertEqual(inner.calls, 1)

    def test_resampling_there_and_back(self):
        t = np.arange(48000) / 48000
        x = np.sin(2 * np.pi * 440 * t)[None].astype(np.float32)
        self.assertLess(np.abs(resample(resample(x, 44100), 48000) - x)[0, 500:-500].max(), 1e-3)


class Cutting(Temp):
    def record(self, n, start, end):
        return WordRecord(f"w{n}", start, end, "strong", "both", "banana", "remove", "x", cut_start=start, cut_end=end)

    def test_a_method_that_touches_more_than_the_cut_is_caught(self):
        clip = make_clip(self.tmp / "a.mkv", LINES[:1], extras=False)
        stream = audio.probe(clip.path).audio[0]
        for harm in (0.0, 1e-4):
            method = make_method("mix-separate", TrueBackground(clip))

            def remove(sound, rate, layout, spans, honest=method.remove, harm=harm):
                out = honest(sound, rate, layout, spans)
                out[0, 10] += harm
                return out
            method.remove = remove
            cutter = Cutter(clip.path, stream, 4.0, [], method, load_config(), self.tmp)
            cutter.settled = {"w0"}
            with self.subTest(harm=harm):
                if harm:
                    with self.assertRaisesRegex(CutError, "outside the cuts"):
                        cutter.update([self.record(0, 1.5, 2.0)])
                else:
                    self.assertEqual(len(cutter.update([self.record(0, 1.5, 2.0)])[0]), 1)

    def test_no_group_of_cuts_grows_without_end(self):
        words = [self.record(i, 10.0 + 4 * i, 16.0 + 4 * i) for i in range(20)]  # each overlaps the next
        groups = _groups(words, 1000.0)
        self.assertGreater(len(groups), 3)
        self.assertTrue(all(g.high - g.low <= LONGEST + 0.01 for g in groups))
        self.assertTrue(all(a.high == b.low for a, b in zip(groups, groups[1:])))
        spans = merge_spans([Span(w.cut_start, w.cut_end) for w in words])
        self.assertEqual(spans, [Span(10.0, 92.0)])
        self.assertTrue(all(w.cut_start <= w.start <= w.end <= w.cut_end for w in words))


class Timing(unittest.TestCase):
    def test_edges_move_into_the_gaps(self):
        rate, v = 16000, np.zeros((1, 32000), np.float32)
        rng = np.random.default_rng(3)
        for a, b in ((0.2, 0.6), (0.7, 1.1), (1.15, 1.6)):
            v[0, int(a * rate):int(b * rate)] = 0.2 * rng.standard_normal(int(b * rate) - int(a * rate))
        level = Level(v, rate)
        start, inner, outer, end = fit(level, 0.63, 1.05, aligned=(True, True), low=0.4, high=1.4, before=0.06,
                                       after=0.08, fade=0.02)
        self.assertAlmostEqual(inner, 0.7, delta=0.015)
        self.assertAlmostEqual(outer, 1.1, delta=0.015)
        self.assertTrue(0.6 <= start <= 0.66, start)      # the whole margin fits
        self.assertTrue(1.11 <= end <= 1.155, end)        # here it doesn't: stop at the next word

    def test_running_speech_has_no_gap(self):
        v = 0.2 * np.random.default_rng(3).standard_normal((1, 32000)).astype(np.float32)
        start, _, _, end = fit(Level(v, 16000), 0.7, 1.1, aligned=(True, True), low=0.4, high=1.4, before=0.06,
                               after=0.08, fade=0.02)
        self.assertTrue(0.6 < start <= 0.7 and 1.1 <= end < 1.2, (start, end))

    def test_silence_does_no_harm(self):
        x = fit(Level(np.zeros((1, 32000), np.float32), 16000), 0.7, 1.1, aligned=(False, False), low=0, high=2,
                before=0.06, after=0.08, fade=0.02)
        self.assertTrue(0.6 < x[0] < x[1] <= 0.7 and 1.1 <= x[2] < x[3] < 1.2, x)


@unittest.skipUnless(MODELS, "SKIPPED: the voice separation model needs CLEAN_AUDIO_MODELS")
class VoiceModel(unittest.TestCase):
    def test_voice_and_music_come_apart(self):
        voice, background, words, _ = script_audio(["What the banana are you doing?"], "stereo", lead=2.0)
        mix = voice + background
        sep = MdxSeparator(Path(MODELS) / "voc_ft.onnx", threads=2)
        part = slice(int(words[0].start * RATE), int(words[-1].end * RATE))

        def db(x, y):
            return 20 * np.log10(np.sqrt((x[:, part] ** 2).mean()) / np.sqrt((y[:, part] ** 2).mean()))
        got = sep.background(mix, RATE)
        self.assertLess(db(mix - got - voice, voice), -20)     # the voice it takes out is the voice
        self.assertLess(db(got - background, background), -8)  # and the music stays

    def test_another_file_is_refused(self):
        with tempfile.NamedTemporaryFile(suffix=".onnx") as fh, self.assertRaises(ModelMissing):
            fh.write(b"not a model")
            fh.flush()
            MdxSeparator(fh.name).background(np.ones((1, 4800), np.float32), RATE)


if __name__ == "__main__":
    unittest.main()
