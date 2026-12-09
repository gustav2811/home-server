# Home server household storage

Status recorded 2026-11-07. The Lenovo's Western Digital WD40NMZW USB drive
provides one ext4 filesystem labelled `household`, mounted by filesystem UUID at
`/srv/home-storage`. The filesystem reported 3.6 TiB total, 770 GiB used and
approximately 2.8 TiB available after consolidation. Device names such as
`/dev/sda` can change; use the filesystem UUID in the live mount configuration
to identify it.

## Layout and use

```text
/srv/home-storage/
├── archive/
│   ├── gustavs-passport/  # Original older NTFS collection, copied to ext4
│   └── mac-storage/       # Original exFAT collection, copied to ext4
└── household/
    ├── app-data/
    ├── backups/
    ├── incoming/
    ├── movies/
    ├── personal-videos/
    ├── photos/
    └── series/
```

The household movie and series collections are organised in `movies/Library`
and `series/Library`. The deployed [Jellyfin runbook](../ops/home-server/jellyfin.md) records how they are served. On 2026-11-07
`incoming`, `movies`, `personal-videos`, `photos`, and `series` were made
writable by `gustav`; `app-data` and `backups` remain root-owned pending
service-specific access decisions. A copy and checksum comparison of the old
movie and series collections completed at 16:36 SAST; originals remain in the
archive. The job's status and comparison results are recorded under
`/home/gustav/.local/state/household-media/`. After organisation, the owner
authorised removal of the small remaining `Unsorted archive` staging folders;
they were deleted, leaving the organised libraries and original archive.
The archive retains the source folder structures. The original
NTFS files include permissive modes inherited from their prior mount: for
example `archive/gustavs-passport` is mode 0777. Review ownership and access
before exposing files to applications or network shares; do not recursively
change preserved files without a deliberate access plan.

## Mount and failure behavior

The host `/etc/fstab` mounts the ext4 filesystem by UUID using `noatime`,
`nofail`, and `x-systemd.device-timeout=10s`. The existing collector and Home
Assistant runtime remain on the internal SSD; neither was moved to the WD.
`nofail` means the host can continue booting if the drive is missing. This
behavior was checked in systemd's generated dependencies, **not by rebooting or
unplugging the drive**.

The underlying `/srv/home-storage` mountpoint was created root-owned mode 0555.
That discourages ordinary users from writing into the empty mountpoint, but
does not stop root or a privileged container. **Every future writer must first
check that `/srv/home-storage` is an actual mount with the expected UUID and
must fail closed when it is absent.** Do not rely only on directory existence,
Docker bind-mount creation, `nofail`, or the mountpoint permissions. Add and
test explicit systemd/service dependencies and runtime checks for each service.

```bash
# Check on the Lenovo; no secret files are involved.
findmnt -n -o TARGET,SOURCE,FSTYPE,UUID,OPTIONS -M /srv/home-storage
df -h /srv/home-storage
systemctl status srv-home\\x2dstorage.mount --no-pager
```

### Replug recovery

The drive is a bus-powered USB disk. On 2026-12-09 at 09:45 it dropped off USB
for about a second, 18 minutes after a planned reboot (its first drop since at
least 2026-11-01). The kernel aborted the ext4 journal, and the five stacks that
are `BindsTo=` the mount (`immich`, `media-arr`, `jellyfin`, `ebooks`,
`bookkeep`) stopped, which is correct. But nothing brought them back:
`nofail` means a returning drive is not mounted by itself. A timer job happened
to remount it three minutes later, and the stacks stayed down until they were
started by hand (about 6 minutes in all). The filesystem came back `clean`.

[`ops/home-server/storage/install-replug-recovery.sh`](../ops/home-server/storage/install-replug-recovery.sh)
adds two systemd `wants` links so recovery is automatic:

- the drive's device unit (`/dev/disk/by-uuid/...`) wants the mount, so the
  mount starts as soon as the drive reappears. The fstab mount runs
  `systemd-fsck` first; a damaged filesystem fails that check and nothing mounts;
- the mount wants the five stacks, so they start once it is mounted.

A stack stopped on purpose stays stopped until the next replug or reboot. More
than one drop points at power or the cable: note it and consider a powered hub.

Compare the reported UUID with the `UUID=` entry for `/srv/home-storage` in
`/etc/fstab`. Before making a service or configuration change, follow the
[collector operations record](home-collector/README.md) and preserve the
collector's identity and SQLite spool. The fstab backup is root-only at
`/var/lib/home-storage-migration/fstab-before-household-20261107`.

## Migration evidence and outstanding checks

- The old NTFS and exFAT collections were copied to a temporary ext4 partition.
  The NTFS source returned some duplicate directory entries with identical
  names and inode numbers; a path comparison found no missing unique paths.
- A second copy to a new ext4 partition passed structural comparison and a
  SHA-256 comparison of 30,339 archive files (826,312,697,581 bytes) on
  2026-11-07. The duplicate source partition was then removed and the new
  partition expanded to the drive's available size. Offline filesystem checks
  passed before and after expansion.
- The full post-expansion SHA-256 pass finished successfully on 2026-11-08 at
  00:33 SAST: all 30,339 regular files and 826,312,697,581 bytes in the saved
  archive inventory matched. It ran at low priority from 22:01 on November 7
  as `home-server-wd-archive-verify-20261107.service`. The result is in its
  journal. This covers the inventoried archive, not later organised copies.
- The one-time `wd-household-expand.service` remains in systemd's failed state
  from 2026-11-07 07:41 SAST. Its `resize2fs` step asked for `e2fsck -f` and
  exited; do not rerun this historical unit. Later offline checks and the full
  post-expansion archive checksum completed successfully. A read-only check on
  2026-11-09 13:18 SAST found the WD mounted as ext4 at its full 3.6 TiB
  capacity. Reconcile the stale failed-unit state before future WD maintenance.
- A protected SHA-256 inventory, copy/check logs and partition-layout records
  are on the SSD under `/var/lib/home-storage-migration/`. The old verification
  original helper refers to `/mnt/wd-next`. The overnight run uses the reviewed
  copy `verify-post-expansion-20261107.py` with the permanent mount and checks
  the filesystem UUID throughout. Its progress and result are in the service
  journal.
- On 2026-11-07, the owner authorised removal of the former Mac partition's
  temporary SSD copy after its restoration to `archive/mac-storage`; the
  migration logs and inventory remain on the SSD. The archive now has one
  complete physical copy: the WD. Folders on the same WD are not independent
  backups.
- Local encrypted Home Assistant and collector backups were installed on
  2026-11-07; both services' recovery points were decrypted and checked. On
  2026-11-09 the latest Home Assistant WD recovery point also passed an
  isolated application restore test, and the WD backup job succeeded at 07:03
  SAST. The separate Healthchecks/ntfy monitor passed a failure and recovery
  notification test on 2026-11-07, but its scheduled 10:00 run on 2026-11-09
  failed before sending a heartbeat. Its unit sets
  `HEALTHCHECKS_HEARTBEAT_URL_FILE` while the shared loader reads
  `HEALTHCHECKS_PING_KEY_FILE`. This followed deployment of monitoring commit
  `b71e13c` at 09:16 SAST; the WD unit remained on its 7 November credential-file
  interface. The helper and WD monitor caller were fixed and deployed, then the
  monitor completed successfully at 11:23 SAST. The owner confirmed receiving
  the UP notification. See
  [WD backup operations](../ops/home-server/wd-backup/README.md).
- On 2026-11-09, a private mount-namespace test obscured the WD mount and ran
  the installed backup script. It rejected the missing/obscured drive and
  wrote nothing beneath the mountpoint. The live drive stayed mounted and the
  live backup status stayed successful. This was a simulation: physical USB
  removal, reconnection and startup behavior remain untested. The owner plans to
  perform the physical reconnect and boot check on the evening of 2026-11-09;
  record the result after it is completed.
- Decide how to protect irreplaceable media. R2 backups remain separate and do
  not automatically include the media archive.

## Organisation and next steps

- Preserve the archive structure until individual collections have been
  identified and a reversible, collision-safe move is prepared. Existing
  `Movies` and `series` folders are obvious candidates; review sidecar
  subtitles and ambiguous files along with each collection. Do not infer
  Tintin episode names from disc numbers without checking the video contents.
- Place the Billy Jones school project with personal videos and photos; keep
  golf instruction in its own personal-video category. The owner identified
  the Bernstein and Karajan downloads as disposable, but do not confuse them
  with personal project footage.
- Establish application-specific mount guards before services use the working
  directories; avoid changing the preserved archive recursively. Personal
  videos include `golf` and `school-projects` collections.
- The existing Home Assistant and collector R2 jobs remain separate. The WD
  job uses a completed Home Assistant archive and an online collector snapshot,
  not a raw copy of a live SQLite database.
