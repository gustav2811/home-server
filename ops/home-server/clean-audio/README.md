# Clean audio

Takes strong swearing and blasphemy out of films and series, for the people who ask for it. The spec is
[`docs/clean-audio-prd.md`](../../../docs/clean-audio-prd.md). Nothing here is deployed, and M0 and M1 have not
been done: they need real devices and the owner's ears.

## Layout

| Folder | What it does | Spec |
| --- | --- | --- |
| `contract/` | Records, config, interfaces, test media, and `job.py`, which joins the areas | 5, 8 |
| `pipeline/` | Finds, judges, removes and checks. Makes the clean audio and subtitles | 3, 5 |
| `files/` | Replaces a library file safely | 5 |
| `jellyfin/` | Readiness, the reconciler, per-person settings, the Sonarr and Radarr import script | 5 |
| `eval/` | The test set, scoring, version comparison, the marking page, the reviewer's sampling | 8, 9 |
| `tests/` | All four together | |

The areas import only from `contract/`, never from each other.

## Tests

System packages: `ffmpeg` (with flite), `mkvtoolnix`, and Docker for the Jellyfin tests.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && PYTHON=.venv/bin/python ./run-tests.sh
```

Tests that need speech models (`requirements-models.txt`, `CLEAN_AUDIO_MODELS`) or Docker skip when those are
missing, and say so. The media is generated: synthetic speech in which "banana" and other harmless words stand
in for the real list.

## Config

Copy `clean-audio.json.example` and `words.example.json` and edit the copies. The real word list never goes in
this repo. `python3 -m contract.config [FILE]` prints every point the owner still has to confirm, with its value.

Everything that replaces or removes files does a dry run unless told otherwise.
