# Jellyfin side of clean audio

Decides what people with clean audio on may see, and sets up their playback. Spec: section 5 of the PRD.

```bash
python3 -m jellyfin --config FILE reconcile [--wait 120] --apply   # tags, warning line, viewer settings, watch history
python3 -m jellyfin --config FILE set USER launch --apply          # switch on, or change the level
python3 -m jellyfin --config FILE remove USER --apply              # switch off; the old settings come back
python3 -m jellyfin --config FILE release TITLE --apply            # show a held title as it is
python3 -m jellyfin --config FILE last-watched USER --minutes 30   # what they played, and where they were
```

Also `viewers`, `ready TITLE` and `copy-history OLD NEW`. Without `--apply` nothing changes. `TITLE` is the path
inside the library. `reconcile` exits 1 when it has problems, and writes `STATE/jellyfin/heartbeat.json`:
alert when `last_ok` is old.

## Differences from the PRD, found in the real server

- **"Every finished episode carries its own tag, so those stay visible" is not true by itself.** When a tag is added
  to or taken off a series through the API, Jellyfin does the same to all its seasons and episodes. So the
  reconciler locks the Tags field of every episode and season. The lock also keeps both tags through "Replace all
  metadata", so an unready episode's blocking tag no longer disappears there. The price: Jellyfin doesn't update
  other tags on episodes any more. Films and series aren't locked.
- **Sonarr and Radarr remove the old file before they call the script,** not after. The script copes with either.
- **The import script can't do step 3,** because the file lands only after it has ended. It leaves a marker, and
  the reconciler finishes the job once Jellyfin has scanned the file.
- **In Chromium the web client doesn't direct-play the clean track.** It can't switch to a second audio track there,
  so the server streams it (HLS) instead; other browsers weren't tried. Wholphin and the phones are for M0.

## The import script

`arr/clean-audio-import.sh` runs inside the Sonarr and Radarr containers (bash, curl and jq are there; Python isn't).
Both containers need one extra folder, `/clean-audio`, with the script, `clean-audio-import.conf` (see the example),
the API key and `imports/`. That last one is `STATE/imports` on the host, writable for uid 1000. Then set
Media Management > Import Using Script to `/clean-audio/clean-audio-import.sh`.

- The script always hands the move back and exits 0. But **if the file itself is missing or not executable,
  Sonarr and Radarr refuse every import** (tested). Switch the setting off before moving it.
- Jellyfin and the apps must see the library at the same paths, as they do today.
- A Jellyfin API key has full admin rights, and these containers would hold one.

## What is guaranteed

| Situation | Unready titles visible to viewers |
| --- | --- |
| Import through the script, Jellyfin up | Never |
| "Replace all metadata" | Never |
| New episode imported while Jellyfin was down | Never, if a pass runs before Jellyfin's next scan |
| Same-name upgrade while Jellyfin was down | From the moment Jellyfin answers until the first pass has hidden it. Seconds (1.4 s in the last test run), if `reconcile --wait` starts together with Jellyfin; otherwise until the timer's next run |
| New episode copied in by hand | Never, if passes are less than a minute apart: Jellyfin waits 60 s before it looks at a new file |
| File replaced by hand under its own name | Until the next pass |

So run it every minute. A pass over an unchanged library reads no media, only file dates and sizes.

If something can't be hidden, or the library can't be read, the ready tag itself is blocked for every viewer: they see
nothing until a pass succeeds.

## Known limits

- `/Videos/{id}/stream` needs no sign-in at all in Jellyfin, for anyone who knows a title's id. Apps don't offer it.
- Extras (making-of clips) don't get the tag, so viewers never see them, even under a ready title. The reconciler notes them.
- A collection needs the ready tag to be seen. Kino and the Top 10 job have to add it; the reconciler only takes it
  off when nothing inside is ready.
- One tag serves everyone. With several levels in use, a title waits until it has all of their tracks.
- Clean subtitles select themselves only with the subtitle mode "Always", so they're always on for these viewers.
- Watch history of a title that is hidden from a viewer can't be read or written for them. It's retried for 14 days.
- Changing the wording of the warning line in the config leaves the old line in place until a metadata refresh.

## Tests

| File | What it uses |
| --- | --- |
| `test_releaser.py` | A fake Jellyfin |
| `test_import_script.py` | The script in the pinned Sonarr and Radarr images, against a server that misbehaves |
| `test_container_imports.py` | Pinned Jellyfin; imports under a constant watch on the viewer's lists |
| `test_container_outage.py` | Pinned Jellyfin stopped, hanging, or bypassed; prints the measured gaps |
| `test_container_metadata.py` | Pinned Jellyfin: refresh, edits, collections, versions, settings, history |
| `test_container_web.py` | Pinned Jellyfin with its own web client in Chromium: `mis` and `qaa` |
| `test_container_arr.py` | Pinned Sonarr, Radarr and Jellyfin: real imports, titles written into the apps' databases |

They skip, and say so, without Docker, Node or Playwright. Each file can run on its own, side by side with the others.

**Not tested:** Wholphin, Android, iPhone, casting, downloads in the apps, other plugins (Jellyfin Enhanced, SSO),
real internet metadata, a library of real size, and a download client handing files to Sonarr or Radarr.
