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

`MODELS` holds `whisper-base.en/`, `vosk/vosk-model-small-en-us-0.15/` and `voc_ft.onnx` (checked against its pinned
hash). Names, folder and threads come from `models` in the config; `--models` or `CLEAN_AUDIO_MODELS` overrides the
folder. They are starting points; M1 picks.

`ClaudeJudge` can run Claude as another user: give it that user's command `prefix` and name (`user`). Each question gets
an empty folder that only that user can open.

## How it works

| Step | File | Notes |
| --- | --- | --- |
| Find | `find.py`, `subtitles.py`, `words.py`, `recognise.py` | The full English text subtitles (in the file or beside it) are aligned with what faster-whisper hears |
| Judge | `judge.py` | `claude -p` with no tools; the text goes in on stdin, marked as data. A wrong answer is asked again once, then counts as no answer |
| Time | `timing.py` | vosk aligns the words around each cut, then each edge moves to the quietest moment nearby in the voice |
| Remove | `remove.py`, `cut.py` | Three methods. Works on windows of about 6 s; sound outside a cut stays identical up to the encoder |
| Check | `run.py` | vosk listens to the finished track. A leftover is widened and separated twice, a misplaced cut is moved, and the last try is silence, without the widening. Still heard: the title fails |
| Encode | `audio.py` | AAC in .m4a, lined up so that no muxer has to correct anything |

- **Claude away:** the title is held with the reason `judge unavailable since TIME`. A later run reads that time from
  the saved record. After `fallback_after_hours` everything flagged goes, with `needs_rejudge`.
- **A voice outside the centre:** with a centre channel, the checker listens three times: to the usual mix, a stereo
  downmix, and everything but the centre. A cut removes the voice from every channel (`mix-separate`) if the centre's
  voice is also in another one, down to -30 dB. If a listed word is heard outside the centre, the whole title does.
  `centre-mute` only has the listening, because it never separates the voice.
- **Opposite phase:** where two channels are clearly upside down to each other, their sum would lose the voice, so only
  the louder one is listened to. This is judged four times a second and adds no listening.
- **A phrase with a pause in it** is still a phrase, up to 10 seconds. Claude gets one question about it, and each part
  is cut on its own. If one of its words is also listed by itself, the phrase ends at a full stop, a new speaker or a
  pause over 1 second, and only the listed word goes.
- **Subtitles never lose a listed word that the sound keeps.** What is still listed after the cuts, such as a phrase
  that closes over a removed word, goes too. If the subtitles would lose anything else, the title is held.
- **Anything the checker hears goes**, except the very word Claude kept, recognised by the words around it.
  `check.outvote_checker` leaves a word alone if the subtitles and the first recogniser agree on another one there.
  It is off by default, and the price was measured: on 6.5 minutes of synthetic speech vosk made up 68 of 745 words in
  the main mix. None was listed, but one that is would be cut.
  `details["checks"]` lists what was heard.
- **Held as "only N words" or "heard only N":** fewer words than `hold.min_words_per_minute`, or one recogniser found less than a fifth
  of what the subtitles or the other one did. A silent film ends up here too and waits for the owner. The fifth is
  a constant in `run.py`.
- **Nothing to remove** is only returned if the checked track is the one that plays by default, every other track is
  English too, and the subtitles hold no listed word but the kept ones. Words in brackets and name labels count.
- **Second runs** reuse what was heard, but read the subtitles again and merge them in.
- **`details["checker_cannot_hear"]`** has the listed words that the checker's vocabulary lacks. If the first recogniser
  and the subtitles miss one of those, nothing catches it.
- **`details["guessed_times"]`** lists cuts that could not be aligned. Their edges are the least certain.

## Tests

`./run-tests.sh pipeline`, one process per file.

| Tested with | What |
| --- | --- |
| Real tools and models, on synthetic speech | whisper base.en, vosk small, the voice model, ffmpeg, mkvmerge; stereo, 5.1, and 5.1 with the voice in the front speakers too; edges within 0.13 s of the truth. A fake `claude` run as another user |
| Stand-ins (`standins.py`) | Redoing and failing, holding, the fallback, the judge's answers (recorded or made up), the commands |
| Not tested | Real films, real voices, music with singing, overlapping speech, 7.1 beyond channel order, a full-length film, the server's speed, how any of it sounds to a person, and the quality of Claude's judgement |

One longer run by hand, before the checker listened to three mixes: 26.5 minutes of synthetic 5.1 without subtitles, real models, on a busy 4-core machine.
All 21 words went, 3 of them found only by the checker. Memory peaked at 1.95 GB, the same as for a 24-second clip,
and it took 11 minutes, which says little about the server.

## Known limits

- Without an aligner, or for a word it doesn't know, cut edges can be 0.4 s off and leave part of a word that the
  checker doesn't recognise as one.
- In 5.1 the second listen takes three times as long.
- A new or better subtitle file only helps if something processes the title again: the video's fingerprint doesn't
  change. A saved transcript replayed elsewhere doesn't have words in brackets that only a newer word list contains.
- An upside-down voice under louder music that isn't upside down is still lost in the mix.
- A phrase of words that aren't listed on their own, with a pause of over 10 seconds in it, isn't found. The title can
  come back as nothing to remove. If one cue holds the whole phrase, the title is held.
- A word that no recogniser hears and no subtitle has gets through. So does a word broken off halfway. A line spoken only in
  the surrounds at 0.15 of the usual level, or only on the left at 0.3, was not heard in a synthetic test.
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
