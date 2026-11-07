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
and `series/Library`; Jellyfin has not yet been configured. On 2026-11-07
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
- The first full post-expansion SHA-256 pass was intentionally stopped at the
  owner's request. Five small archive files were spot-checked successfully
  after the permanent mount. A new low-priority pass started on 2026-11-07 at
  22:01 SAST as `home-server-wd-archive-verify-20261107.service`; inspect its
  systemd status and journal for the result before claiming a complete pass.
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
  2026-11-07; their first recovery points decrypted and both SQLite databases
  passed integrity checks. The collector identity matched. The Home Assistant
  application was not started from this new recovery point. The WD timer is
  enabled. Its separate Healthchecks/ntfy monitor passed a failure and
  recovery notification test. See [WD backup operations](../ops/home-server/wd-backup/README.md).
- Confirm physical missing-drive and startup behavior in a controlled
  maintenance window, establish actionable storage and backup alerts, and
  decide how to protect irreplaceable media. R2 backups remain separate and do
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
