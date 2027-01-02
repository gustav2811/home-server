# Jellyfin side of clean audio

Decides what people with clean audio on may see, and sets up their playback. Spec: section 5 of the PRD.

```bash
python3 -m jellyfin --config FILE reconcile [--wait 120] --apply   # tags, warning line, viewer settings, watch history
python3 -m jellyfin --config FILE set USER launch --apply          # switch on, or change the level
python3 -m jellyfin --config FILE remove USER --apply              # switch off; the old settings come back
python3 -m jellyfin --config FILE uninstall --apply                # take the tags, our locks and the warning line off again
python3 -m jellyfin --config FILE web --apply                      # the web pages and Seerr; once, see below
python3 -m jellyfin --config FILE subtitles --apply                # so that they're there at the first play
python3 -m jellyfin --config FILE hide --apply                     # just before stopping Jellyfin; see below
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
- **A season without a ready episode shows as an empty one,** because it inherits the series' tag. So it carries the
  blocking tag until its first episode is ready.
- **Jellyfin takes subtitles out of a file at the first play,** and reads the whole file for it. For a film of 6 GB that
  took over two minutes, in which the viewer had none. `subtitles` does it beforehand, one file at a time. Run it after
  the pass that shows new titles; what Jellyfin already has costs nothing.
- **Sonarr and Radarr remove the old file before they call the script,** not after. The script copes with either.
- **The import script can't do step 3,** because the file lands only after it has ended. It leaves a marker, and
  the reconciler finishes the job once Jellyfin has scanned the file.
- **In Chromium the web client doesn't direct-play the clean track.** It can't switch to a second audio track there,
  so the server streams it (HLS) instead; other browsers weren't tried. Wholphin and the phones are for M0.

## The web pages and Seerr

`web --apply` sets two things in plugins, once. `web --remove --apply` and `uninstall` take them out again.

- **JavaScript Injector** gets `web_page.js`. Without it, everyone reads "Tags: clean-pending" on the pages of films
  and episodes, and the subtitles are called "Clean - Uncoded languages". The metadata editor still shows the tags.
- **Jellyfin Enhanced** refuses everything from Seerr to someone who may only see titles with a certain tag. For a viewer
  that means no search results or requests, no "Report issue", no Delete button, and a red "HTTP 403" on every title.
  Its setting "Ignore matching allowed tags for Seerr" gets our ready tag. Blocked tags and rating limits still count
  there.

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
| Same-name upgrade while Jellyfin was down, after `hide` | Never |
| Same-name upgrade while Jellyfin was down after a crash or power cut (no `hide`) | **Yes, a gap that can't be closed here:** from the moment Jellyfin answers until the first pass has hidden it. Seconds (0.4 to 1.4 s in the test runs) if `reconcile --wait` starts together with Jellyfin; otherwise until the timer's next run |
| New file that Jellyfin is never told about | Never: its series stays hidden until Jellyfin has scanned it |
| New episode copied in by hand | Never, if passes are less than a minute apart: Jellyfin waits 60 s before it looks at a new file |
| File replaced by hand under its own name | Until the next pass |

So run it every minute. A pass over an unchanged library reads no media, only file dates and sizes.

If something can't be hidden, or a pass stops half-way for any reason, access is closed for every viewer: they see
nothing until a pass succeeds. That needs Jellyfin to answer; if it doesn't, the pass can only report it. Trouble with
housekeeping (a damaged history file, a marker that can't be deleted) is reported in the heartbeat and hides nothing.
A damaged history file is reported on every pass until someone removes it.

The pass stops at the first edit that Jellyfin doesn't answer, instead of waiting for each. Only one pass or command runs
at a time; another waits at most a minute, then fails and says so.

These are reported as problems on every pass until someone acts:

- **A viewer whose level isn't in the config any more, or whose file in `STATE/jellyfin/viewers` is damaged.** They see
  nothing; the others are unaffected. `set` or `remove` solves it. After damage, `remove` gives Jellyfin's default
  settings, because the earlier ones are lost.
- **A viewer who was taken out of the config.** That doesn't switch clean audio off: their limits, settings and level
  stay until `remove`.
- **Library scans that never complete:** from the second request, half an hour after the first.

### Before a planned stop

Run `hide --apply` before every update or restart of Jellyfin. It closes access for all viewers. The timer's passes leave
it closed for `--minutes` (5 by default), so that one of them doesn't open it before the stop. The first good
pass after that opens it. If the stop comes later than that, run it again. After a crash or a power cut nobody ran
it, and the gap in the table remains.

### Taking it all back

First stop whatever runs `reconcile`, empty "Import Using Script" in Sonarr and Radarr, and `remove` everyone who has clean audio
on; `uninstall` refuses while someone still does. It takes both tags off every item, also off the shelves that Kino or the
Top 10 job tagged, and the warning line off the descriptions. It unlocks the Tags field only where a pass locked it: that list is
in `STATE/jellyfin/locks.json`, written before each lock. If the file is lost or damaged, those locks stay, because nothing
tells them from the owner's. The clean tracks stay in the files; `python3 -m files strip` takes those out.

### Files that Jellyfin doesn't list yet

They keep their film or series hidden, and Jellyfin is asked to look at them again every two minutes (twice its own delay).
Not on every pass: each request restarts that delay, so asking once a minute can put the scan off for ever (tested).
After the import timeout (30 minutes) the reconciler asks for a scan of the whole library. A file that a complete
scan passes over is a sample or an extra, and stops counting. So on the first day, series with extras may take
half an hour and one library scan to appear.

## Known limits

- The tags decide what the apps show. They don't protect direct stream links; that is Jellyfin's own behaviour.
- Extras (making-of clips) don't get the tag, so viewers never see them, even under a ready title. The reconciler notes them.
- A collection needs the ready tag to be seen. Kino and the Top 10 job have to add it; the reconciler only takes it
  off when nothing inside is ready.
- One tag serves everyone. With several levels in use, a title waits until it has all of their tracks.
- Clean subtitles select themselves only with the subtitle mode "Always", so they're always on for these viewers.
- After `set` with a new level, that person sees nothing until the next good pass.
- `copy_history` raises until the copy is done, and is safe to repeat. Watch history of a title that is hidden from a viewer can't be read or written for them. It's retried for 14 days, then
  reported once as given up; what was read stays in `STATE/jellyfin/history`.
- Changing the wording of the warning line in the config leaves the old line in place until a metadata refresh.

## Tests

| File | What it uses |
| --- | --- |
| `test_releaser.py` | A fake Jellyfin |
| `test_import_script.py` | The script in the pinned Sonarr and Radarr images, against a server that misbehaves |
| `test_container_imports.py` | Pinned Jellyfin; imports under a constant watch on the viewer's lists |
| `test_container_outage.py` | Pinned Jellyfin stopped, hanging, or bypassed; prints the measured gaps |
| `test_container_metadata.py` | Pinned Jellyfin: refresh, edits, collections, versions, settings, history, uninstall |
| `test_container_viewers.py` | Pinned Jellyfin: failed passes, a second level, lost notifications |
| `test_container_web.py` | Pinned Jellyfin with its own web client in Chromium: `mis` and `qaa`, and `web_page.js` |
| `test_container_arr.py` | Pinned Sonarr, Radarr and Jellyfin: real imports, titles written into the apps' databases |

They skip, and say so, without Docker, Node or Playwright. Each file can run on its own, side by side with the others.

**Not tested:** Wholphin, Android, iPhone, casting, downloads in the apps, the plugins themselves (Jellyfin Enhanced, JavaScript Injector, SSO),
real internet metadata, a library of real size, and a download client handing files to Sonarr or Radarr.
