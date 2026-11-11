# Media application recovery points

This helper creates one root-owned, age-encrypted recovery point for a
Jellyfin, media-arr, Prowlarr or Seerr configuration. It lives on the
internal SSD under `/var/backups/home-server-media`. The operator supplies the
public age recipient. The private identity stays on the owner's Mac.

Run as root during a maintenance window. The helper requires every service in
the selected Compose project to be running, then stops the selected app
through its active systemd owner or Compose project, archives its state and
deployed manifest, and starts the existing containers again. It never uses
`up`, so a capture does not silently recreate a container. Temporary files are
removed on success and on interruption. A lock prevents overlapping captures.
Existing services, media and download directories are not included.

```sh
sudo -n /opt/home-server-media-backup/backup.sh media-arr AGE_RECIPIENT
sudo -n /opt/home-server-media-backup/backup.sh jellyfin AGE_RECIPIENT
```

Replace `AGE_RECIPIENT` with the public value from the root-only backup
configuration. Do not paste a private identity or service secret into the
server. Save the printed archive path and its `.sha256` sidecar.

Copy an archive and sidecar to the owner's Mac, then verify it offline.

```sh
./verify-recovery.sh /private/path/identity.txt /private/path/media-arr-*.tar.gz.age
```

Verification checks the checksum, decrypts into a 0700 temporary directory,
checks every discovered SQLite database with `PRAGMA integrity_check`, and
validates restored Compose syntax. It does not start an application or expose
restored credentials. A real replacement-host restore still needs the
application's pinned image and a reviewed, isolated startup test.

Before replacing a live manifest, preserve it under `/var/backups` and verify
the post-capture service state. Jellyfin uses its systemd owner automatically
once `jellyfin.service` is active. Before that migration, the helper falls
back to stopping and starting the existing Jellyfin Compose container. For
`media-arr`, its systemd unit keeps the WD mount gate in force. Prowlarr and
Seerr are captured through their Compose projects and restarted with the same
digest-pinned containers.

Keep an encrypted copy and its SHA-256 sidecar on the owner's Mac as well as
the Lenovo SSD. Take a new recovery point before changing a pinned image or
changing a service's configuration or library state substantially. Make the
capture during a maintenance window because it briefly stops the application.

## WD media recovery scope

Keep an independent copy of household originals, including personal photos
and video, and media files that cannot be replaced from their source. Include
custom artwork and metadata sidecars (`poster.*`, `backdrop.*`, episode
thumbnails, `.nfo` files and manually curated subtitles) with their relative
paths so they can be put back alongside the media. Replaceable film and series
files and incomplete downloads can be reacquired. Record any exceptions for
edits or releases that are difficult to recreate. Keep this copy off the WD.
The encrypted application archives above cover service configuration and
databases on the SSD. They do not contain the WD library or its sidecars.
