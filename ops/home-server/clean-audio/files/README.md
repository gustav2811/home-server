# Replacing files safely

Adds the clean track to a library file, or takes it out again, without ever being without a complete copy.
Spec: `docs/clean-audio-prd.md`, section 5. `SafeReplacer` in `replacer.py` implements `Replacer`, and
`QBittorrent` in `downloads.py` implements `Downloads`.

```bash
python3 -m files --config clean-audio.json drive                          # is the drive fine?
python3 -m files --config clean-audio.json add FILE --audio CLEAN.m4a --srt CLEAN.srt
python3 -m files --config clean-audio.json strip FILE                     # undo
python3 -m files --config clean-audio.json recover                        # after a crash; always before finish
python3 -m files --config clean-audio.json finish                         # a day later
python3 -m files --config clean-audio.json restore ID                     # or discard ID, for what finish reports
python3 -m files --config clean-audio.json clear                          # the drive has been checked
python3 -m files verify ORIGINAL NEW [--trimmed]                          # --trimmed: subtitles were left out, see below
```

Without `--apply`, nothing in the library changes. A dry `add` or `strip` does write and check the whole new file, in
the holding folder, and then deletes it. `SafeReplacer` itself refuses a real run without `files.drive_uuid` (or
`drive_device`) in the config.

`downloads` in the config describes qBittorrent. Without a `url`, every original stays in the holding folder for the day and
no torrent is removed. If another job holds the lock, everything raises `Busy`.

## What it needs

- `ffmpeg` 5.1 or newer, and `mkvtoolnix`. mkvmerge writes the MKVs, because ffmpeg gives tracks and the file new IDs,
  and moves every track once the added one starts before time 0. A missing tool is a refusal, never a fallback.
- `holding_dir` on the library's drive, outside the library, and reached through the same mount: with a bind mount for
  each, a link can't go from one to the other. That is tried before anything is written.
- A filesystem that can exchange two names in one step (`renameat2`), such as ext4, XFS or Btrfs. Also tried first.
- Write access to the files themselves, not only their folders. With `fs.protected_hardlinks`, the usual setting,
  Linux refuses a link to another user's file otherwise.

## How it decides

- **Upgrades at the wrong moment.** Another program can put a newer file under the name between any check and the
  swap. So names are exchanged, not overwritten, and the file that comes out is looked at. If it isn't the original, it
  goes back. An AVI, and any other library name, is first moved to a hidden name and checked before it's deleted. A
  file that can't go back, because yet another took its name, stays in the holding folder until the title's file has
  been read a day later.
- **The original has a second name** in the holding folder before anything is written, also when a download shares its
  storage. If another file replaces the title during the rewrite, that name stays until the file has been read in full.
  It stays until the read a day later, also when a torrent still has the original. A dry run makes no such name.
- **Our own tracks** are known by code, flags and exact name: `Clean`, or `warning.text` with any number in it. After
  a change of `warning.text`, a redo of a very sweary title is refused until its old tracks are stripped with the old text.
- **Subtitles in other languages** are left out when a clean track goes in, if `files.keep_subtitles` (English) doesn't
  name them. All stay if the film has none in a language that is named, in an AVI, and when the setting is `null`. A track
  stays if its language is missing or unclear. Sound tracks and fonts aren't touched. The comparison is told which
  tracks went, and refuses a file that lacks any other. `strip` doesn't bring them back; until `finish` lets the original
  go, that still has them.
- **Timing.** The clean track's encoder priming is left out, so its first packet plays at time 0 on every player. The
  first 21 ms fade in. A clean track that starts more than 50 ms after 0, or ends more than 100 ms from the film's
  English sound, is refused.
- **Comparison.** `HARMLESS` in `compare.py` lists every difference that is accepted, with the reason. Anything else
  refuses the swap, so some valid files will be refused: MP4s with timecode tracks, chapter pictures or unusual tags.
  mkvmerge rewrites a few things inside the packets of an MKV that ffmpeg or HandBrake wrote. Then both files are read
  once more, and each packet that differs has to be the old one with exactly such a rewrite, byte by byte.
- **Read-back.** The file is synced, dropped from memory and read with `O_DIRECT`. That proves what the drive returns,
  not what is on its platters: a drive may still answer from its own memory. The second read, a day later, covers that.
- **Modified time** is new, because Jellyfin uses it to notice that a file's tracks changed. Owner, group, mode and
  access list are kept as far as the user may set them.
- **AVI.** An AVI has no real timestamps, so the packets, their order, the picture's decode times and the codec
  settings are compared exactly, and the sound's estimated times within 30 ms.
- **After a day**, by what is found under the title's name:

  | Found | Done |
  | --- | --- |
  | Our file, correct in full | The original goes |
  | Our file, damaged | The original is put back and everything stops |
  | Our file, changed by someone | Reported. The original stays until `restore` or `discard` |
  | A newer file that decodes in full and is at least 97% as long | The original goes, as it would have after any upgrade |
  | A newer file that doesn't | Reported, the original stays |
  | Nothing | Reported, the original stays. The title may have been deleted on purpose, or have a newer file under another name |

  The file must still be the one that was read when the original goes. If it was deleted or replaced meanwhile, the title
  is judged again.
- **`restore ID`** puts the original back from the copy that `finish` names, or, if there is none, a newer file that was
  pushed aside. **`discard ID`** deletes the kept copies. If the only original is with its torrent, it just closes the
  entry and leaves the torrent alone.

- **Torrents** are removed only through qBittorrent, once it has stopped them itself, and only when every video in them
  was rewritten and checked, or has nothing to remove. One episode that is missing, unreadable or was never in the
  library keeps the whole torrent, and so does a file list that doesn't match the disk. Only a small file called
  `sample`, or in a `Sample` folder, is ignored. If newer files replaced all titles, the torrent is left alone.
- **The day** is counted by the uptime too, so setting a wrong clock right doesn't end it early. After a restart only
  the clock is left. If that went back, the wait starts again.
- **A journal entry that can't be read** is reported by every `recover` and `finish`, and its title is left as it is.
  Its ID is in the message: look at the title, move back what you need from `holding_dir/ID-*`, then
  `discard ID --apply` deletes the entry and those files.
- **Drive trouble** is remembered in `drive-stop.json`. A full drive counts as trouble too. The first check looks two
  weeks back in the kernel log (`schedule.drive_quiet_days_before_backlog`), later ones as far as the last good check,
  across restarts. `clear --apply` starts from now. Two things aren't trouble, though Linux counts them as errors: a trim
  that the USB adapter refuses, and a rise of the SCSI error counter alone, which every SMART check causes.

## Tests

`python -m unittest discover -s files -t . -p 'test_*.py'`, or each `test_*.py` in its own process, which is faster.

| | |
| --- | --- |
| For real | SIGKILL at every step, at random moments, and before and after every link, exchange, rename, delete and folder made. Newer files landing at each weak spot. A real ext4 filesystem on a loop device that fills up, loses its power, or is unmounted at each step (root only). Comparison of generated MKV, MP4, M4V and AVI files |
| With stand-ins | qBittorrent (a small local server). SCSI error counters and kernel log lines. Damage to a file |
| Not tested | A real USB drive or its cable, a real qBittorrent, real films, files over a few MB, the job's own unprivileged user, and playback on any device |

Known gaps:

- Before the held original is deleted, the title's file is looked at once more: in `_release` after the day-later read,
  in `_put_back` after the original is back, and in `_undo` when nothing was swapped. Between that look and the delete
  are microseconds. A title that is deleted, or replaced by a bad file, just then has no other copy left, as if it had
  happened a moment later.
- For microseconds, an upgrade that lands during the swap is under a hidden name and ours is under the title's. A
  program that opens the title just then sees our file.
- Reading a newer file means decoding all of it, which can take an hour or more for a 4K film. A newer file with any
  decoding error is reported instead of accepted. With ffmpeg 8 that includes every newer file with Opus sound, because
  it ends with a harmless message.
- MKV block additions, such as some HDR10+ data, aren't compared. mkvmerge copies them.
- A file name that isn't valid UTF-8 is refused.
- Hidden temporary names (`.clean-audio-*.tmp`) should be ignored by Jellyfin, Sonarr and Radarr. Check that in M0.
