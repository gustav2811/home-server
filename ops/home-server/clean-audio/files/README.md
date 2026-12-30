# Replacing files safely

Adds the clean track to a library file, or takes it out again, without ever being without a complete copy.
Spec: `docs/clean-audio-prd.md`, section 5. `SafeReplacer` in `replacer.py` implements `Replacer`, and
`QBittorrent` in `downloads.py` implements `Downloads`.

```bash
python3 -m files --config clean-audio.json drive                          # is the drive fine?
python3 -m files --config clean-audio.json add FILE --audio CLEAN.m4a --srt CLEAN.srt
python3 -m files --config clean-audio.json strip FILE                     # undo
python3 -m files --config clean-audio.json --downloads qb.json finish     # a day later
python3 -m files --config clean-audio.json recover                        # after a crash
python3 -m files --config clean-audio.json clear                          # the drive has been checked
python3 -m files verify ORIGINAL NEW
```

Without `--apply`, nothing in the library changes. A dry `add` or `strip` does write and check the whole new file, in
the holding folder, and then deletes it. `--apply` needs `files.drive_uuid` in the config.

`qb.json`: `{"url": "http://127.0.0.1:8080", "path_map": {"/media": "/srv/home-storage/household"}, "username": "...",
"password_file": "..."}`. Without `--downloads`, every original is linked into the holding folder and no torrent is removed.

## What it needs

- `ffmpeg` 5.1 or newer, and `mkvtoolnix`. mkvmerge writes the MKVs, because ffmpeg gives tracks and the file new IDs,
  and moves every track once the added one starts before time 0. A missing tool is a refusal, never a fallback.
- `holding_dir` on the library's drive, outside the library.
- Write access to the files themselves, not only their folders. With `fs.protected_hardlinks`, the usual setting,
  Linux refuses a link to another user's file otherwise.

## How it decides

- **Timing.** The clean track's encoder priming is left out, so its first packet plays at time 0 on every player. The
  first 21 ms fade in.
- **Comparison.** `HARMLESS` in `compare.py` lists every difference that is accepted, with the reason. Anything else
  refuses the swap, so some valid files will be refused: MP4s with timecode tracks, chapter pictures or unusual tags.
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
  | A newer file that reads well | The original goes, as it would have after any upgrade. Its torrent is left alone |
  | A newer file that doesn't | Reported, the original stays |
  | Nothing | Reported, the original stays. The title may have been deleted on purpose |

- **Torrents** are removed only through qBittorrent, once it has stopped them itself, and only when every video in them
  was rewritten and checked, or has nothing to remove. One episode that the library never had keeps the whole torrent.
- **Drive trouble** is remembered in `drive-stop.json`. A full drive counts as trouble too.

## Tests

`python -m unittest discover -s files -t . -p 'test_*.py'`, or each `test_*.py` in its own process, which is faster.

| | |
| --- | --- |
| For real | SIGKILL at every step, at random moments, and before and after every link, rename, delete and folder made. A real ext4 filesystem on a loop device that fills up, loses its power, or is unmounted at each step (root only). Comparison of generated MKV, MP4, M4V and AVI files |
| With stand-ins | qBittorrent (a small local server). SCSI error counters and kernel log lines. Damage to a file |
| Not tested | A real USB drive or its cable, a real qBittorrent, real films, files over a few MB, the job's own unprivileged user, and playback on any device |

Known gaps:

- An upgrade that lands in the microseconds between the last check and the rename would be lost.
- MKV block additions, such as some HDR10+ data, aren't compared. mkvmerge copies them.
- If a crash comes after an AVI's record was saved, `recover` finishes the swap, but `contract/job.py` doesn't then
  copy the watch history or delete the old record.
- Hidden temporary names (`.clean-audio-*.tmp`) should be ignored by Jellyfin, Sonarr and Radarr. Check that in M0.
