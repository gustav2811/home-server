# Clean audio

Takes strong swearing and blasphemy out of films and series, for the people who ask for it. The spec is
[`docs/clean-audio-prd.md`](../../../docs/clean-audio-prd.md). Nothing here is in use yet: M0 and M1 have not
been done: they need real devices and the owner's ears. **Start with [`M0.md`](M0.md).**

## Layout

| Folder | What it does | Spec |
| --- | --- | --- |
| `contract/` | Records, config, interfaces, test media, and `job.py`, which joins the areas | 5, 8 |
| `pipeline/` | Finds, judges, removes and checks. Makes the clean audio and subtitles | 3, 5 |
| `files/` | Replaces a library file safely | 5 |
| `jellyfin/` | Readiness, the reconciler, per-person settings, the Sonarr and Radarr import script | 5 |
| `eval/` | The test set, scoring, version comparison, the marking page, the reviewer's sampling | 8, 9 |
| `run.py` | One title by hand through all four, for M0 and M1 | 10 |
| `tests/` | All four together: a generated film and series, with the pinned Jellyfin | |

The areas import only from `contract/`, never from each other. Each has its own README with its limits.

## Tests

System packages: `ffmpeg` (with flite), `mkvtoolnix`, and Docker for the Jellyfin tests.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && PYTHON=.venv/bin/python ./run-tests.sh
```

Tests that need speech models (`requirements-models.txt`, `CLEAN_AUDIO_MODELS`) or Docker skip when those are
missing, and say so. On GitHub, `.github/workflows/clean-audio.yml` runs everything except the model tests, on the server's
Ubuntu version. The media is generated: synthetic speech in which "banana" and other harmless words stand
in for the real list.

## Config

Copy `clean-audio.json.example` and `words.example.json` and edit the copies. The real word list never goes in
this repo. `python3 -m contract.config [FILE]` prints every point the owner still has to confirm, with its value.

Everything that replaces or removes files does a dry run unless told otherwise.

## Left for M3

Nothing here runs by itself yet. Whoever wires it up needs to know:

- Run `python3 -m jellyfin reconcile --apply` every minute, and at Jellyfin's start with `--wait 120`. Alert when `last_ok` in
  `STATE/jellyfin/heartbeat.json` gets old.
- Run `hide --apply` before every planned stop of Jellyfin, and check that it exits 0. It can fail when a pass holds the lock.
- After a restart, and each day: `run.py recover --apply` first, then `run.py finish --apply`.
- Retry titles that are `held` with a reason that starts with `judge unavailable since`, or have `needs_rejudge`. After 24 hours (config) the
  pipeline stops waiting for Claude by itself.
- Process a title again when a subtitle file appears or changes: the video's fingerprint doesn't change.
- `Busy` means later, not failed. `DriveTrouble` means stop everything until the owner has run `files clear --apply`.
- A new version starts with `eval replay --decide pipeline.judge:decide --judge pipeline.judge:ClaudeJudge`. `eval` names versions its own
  way (`version_for`), not with the pipeline's own `version`. Join those before the first tuning round.
- Kino and the Top 10 job have to put the ready tag on their collections.
