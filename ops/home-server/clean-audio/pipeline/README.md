# pipeline: find, judge, remove, check

Makes the clean audio track and clean subtitles for one title. It only reads the video; `files/` puts the result in
the library. Spec: sections 3, 5 and 7 of [`docs/clean-audio-prd.md`](../../../../docs/clean-audio-prd.md).

## Commands

Run from `ops/home-server/clean-audio`. Output goes to `--out`, which can't be inside the library or next to the video.

```bash
python3 -m pipeline process FILM.mkv --kind film --words words.json --models MODELS --out OUT
python3 -m pipeline cut FILM.mkv --cuts cuts.txt --method centre-mute --out OUT      # M0: hand-made cuts, no model
python3 -m pipeline compare FILM.mkv --cuts cuts.txt --models MODELS --out OUT       # M1: every method, as FLAC
```

`cuts.txt` has one cut per line, `START END [WORDS]`, in seconds or h:mm:ss.sss. The words are only for the subtitles.
On stereo, `cut` needs the voice model, or `--method silence`, which drops all sound for the word.

`MODELS` (or `CLEAN_AUDIO_MODELS`) holds `whisper-base.en/`, `vosk/vosk-model-small-en-us-0.15/` and `voc_ft.onnx`
(checked against its pinned hash). They are starting points; M1 picks. `build.py` has the names, because the shared
config has no key for them yet.

## How it works

| Step | File | Notes |
| --- | --- | --- |
| Find | `find.py`, `subtitles.py`, `words.py`, `recognise.py` | The full English text subtitles (in the file or beside it) are aligned with what faster-whisper hears |
| Judge | `judge.py` | `claude -p` with no tools; the text goes in on stdin, marked as data. A wrong answer is asked again once, then counts as no answer |
| Time | `timing.py` | vosk aligns the words around each cut, then each edge moves to the quietest moment nearby in the voice |
| Remove | `remove.py`, `cut.py` | Three methods. Works on windows of about 6 s; sound outside a cut stays identical up to the encoder |
| Check | `run.py` | vosk listens to the finished track. A leftover is widened and separated twice, then silenced. Still heard: the title fails |
| Encode | `audio.py` | AAC in .m4a, lined up so that no muxer has to correct anything |

- **Claude away:** the title is held with the reason `judge unavailable since TIME`. A later run reads that time from
  the saved record. After `fallback_after_hours` everything flagged goes, with `needs_rejudge`.
- **Two against one:** a word only the checker hears is left alone if the subtitles and the first recogniser agree on
  a different, unlisted word there. Otherwise a small checker would cut innocent words. `details["checks"]` lists them.
- **`details["guessed_times"]`** lists cuts that could not be aligned. Their edges are the least certain.

## Tests

`python -m unittest discover -s pipeline -t . -p 'test_*.py'`

| Tested with | What |
| --- | --- |
| Real tools and models, on synthetic speech | whisper base.en, vosk small, the voice model, ffmpeg, mkvmerge; stereo and 5.1; edges within 0.13 s of the truth |
| Stand-ins (`standins.py`) | Redoing and failing, holding, the fallback, the judge's answers (recorded or made up), the commands |
| Not tested | Real films, real voices, music with singing, overlapping speech, 7.1 beyond channel order, a full-length film, the server's speed, how any of it sounds to a person, and the quality of Claude's judgement |

One longer run by hand: 26.5 minutes of synthetic 5.1 without subtitles, real models, on a busy 4-core machine.
All 21 words went, 3 of them found only by the checker. Memory peaked at 1.95 GB, the same as for a 24-second clip,
and it took 11 minutes, which says little about the server.

## Known limits

- Without an aligner, or for a word it doesn't know, cut edges can be 0.4 s off and leave part of a word that the
  checker doesn't recognise as one.
- A word that no recogniser hears and no subtitle has gets through. So does a word broken off halfway.
- The foreign-language test for untagged or wrongly tagged audio is rough. Burned-in subtitles are not detected at
  all: the caller has to say so (`burned_in`, `--burned-in`).
- A foreign film with an English dub gets its clean track from the dub, and is not held.
- A word the checker adds is removed without asking Claude.
- 5.1 with side speakers is labelled plain 5.1, because AAC has no standard label for it. The channel order is kept.
- The first 21 ms of the clean track are lost to the encoder.
- The leftover-voice measurement uses the same model as the cut, so it can't see a voice the model missed.

## Existing tools

Read on 30 December 2026, not run. Both are MIT; no code was copied from either.

**[moviefilter](https://github.com/RyanMichalak9808/moviefilter)** (© 2026 RyanMichalak9808) is the closer match: it
removes only the voice, keeps surround, snaps cuts to the voice and re-checks each one. Ideas used here: separate a
window around each cut and splice only the cut, handle channels in pairs, move edges to where the voice stops, separate
again and then silence what won't go, and swap the encoder's priming for real samples. Not used as it is because it
needs PyTorch and Demucs, checks with the recogniser it found the words with, ignores subtitles, and rewrites the
library file itself.

**[Cens-arr](https://github.com/geoguy89/censarr)** (© 2026 geoguy89) is strongest at comparing speech with subtitles.
Ideas used here: read the script around a word instead of trusting one source, recognise masked spellings, drop
subtitles that don't follow the speech, and listen in pieces to save memory. Not used as it is because it silences all
sound for each word, and it is a whole web service with its own library handling.

The voice model is UVR-MDX-NET-Voc_FT from [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui).
Its licence for the model file itself wasn't checked. It is downloaded separately and isn't in this repo.
