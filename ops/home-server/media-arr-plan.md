# Sonarr, Radarr and Bazarr rollout plan

Draft for the Lenovo home server. This phase catalogs the movies and shows
already in Jellyfin, fills gaps in English subtitle coverage, and selects
English subtitles automatically on the household viewer's Jellyfin profile.
Seerr, qBittorrent and Prowlarr are deferred to a later phase.

## 1. Confirm access and storage

- SSH over the tailnet using the existing SSH configuration and host key.

  ```sh
  ssh -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 home-server
  ```

- Read-only preflight on 10 November 2026 confirmed the WD ext4 filesystem
  at `/srv/home-storage`, both library roots owned by UID/GID 1000, a healthy
  Jellyfin loopback endpoint, and no TCP listeners on 8989, 7878 or 6767.
  The host reported 427 GiB available on the SSD and 2.4 TiB on the WD disk.
- Recheck the mount and ports before deployment, use `sudo -n` for privileged
  checks, and verify permissions on representative movie and episode files.
  Record the pilot filenames and artwork before import. See the
  [Jellyfin runbook](jellyfin.md).

## 2. Stage the Compose project

- Create a separate project at `/opt/media-arr/compose.yaml` with a dedicated
  bridge network for the three services. Use stable LinuxServer images for
  [Sonarr](https://docs.linuxserver.io/images/docker-sonarr/),
  [Radarr](https://docs.linuxserver.io/images/docker-radarr/), and
  [Bazarr](https://docs.linuxserver.io/images/docker-bazarr/). Resolve and
  record linux/amd64 digests before deployment. Give each service its own
  persistent `/config` directory on the internal SSD.
- Publish the admin UIs to loopback on ports 8989, 7878 and 6767 respectively.
  Enable application authentication and use SSH forwarding over the tailnet
  during this rollout. Direct private tailnet URLs for the full Jellyfin
  stack, including the three admin UIs, are the long-term access plan.
  Before that follow-up, review existing routes and restrict access to the
  intended tailnet users or devices.
  Store admin credentials, provider credentials and API keys outside Git.
- Mount only the relevant library roots. Confirm the application UID/GID
  against live permissions and make any access adjustment as narrow as
  possible. Sonarr and Radarr need writable roots for supported library
  setup. Bazarr needs write access to save sidecars. Jellyfin reads the
  sidecars through its existing read-only mounts.

| Host path | Container path | Services |
| --- | --- | --- |
| `/srv/home-storage/household/series/Library` | `/media/series/Library` | Sonarr and Bazarr |
| `/srv/home-storage/household/movies/Library` | `/media/movies/Library` | Radarr and Bazarr |

- Use bind mounts with `create_host_path: false`. Make startup require the
  WD mount and verify that the chosen restart policy cannot start the stack
  against an unmounted library. Validate Compose and permissions before
  importing.

## 3. Register the existing library

- Disable renaming and metadata or artwork writers. Leave download clients
  and indexers empty. Use Library Import to register existing files in place,
  with titles initially unmonitored.
- Start with one movie and one series. Review the matched movie and series
  IDs and check episode mappings, including a multi-episode file if present.
  Confirm Jellyfin playback and the pilot filenames and artwork before
  reviewing the remaining candidates. Record ambiguous or unsupported matches
  for manual review before altering any folder. See the
  [Sonarr import guide](https://wiki.servarr.com/sonarr/quick-start-guide)
  and [Radarr library guide](https://wiki.servarr.com/radarr/library).

## 4. Pilot English subtitles, then expand

- Connect Bazarr to `sonarr:8989` and `radarr:7878` using their API keys.
  The container paths match, so leave path mappings empty. Include
  unmonitored items in Bazarr sync and subtitle searches for both libraries.
  Confirm they appear in Bazarr after a sync.
  [Bazarr library settings](https://wiki.bazarr.media/Additional-Configuration/Settings/Library/)
- Start with full English subtitles for every audio language, counting
  suitable existing English tracks, including embedded tracks, and preserving
  existing sidecars. Use English language codes in sidecar names
  (`<video stem>.en.srt`). Start with the free
  [OpenSubtitles.com](https://www.opensubtitles.com/) provider in Bazarr.
  The owner creates the account and enters its credentials directly in
  Bazarr over the SSH tunnel. Verify an English match for both pilot titles
  and check the account's actual download allowance before scheduling the
  backlog. Assign the profile to the pilot titles and set it as the
  default for newly added movies and series.
  [Bazarr setup guide](https://wiki.bazarr.media/Getting-Started/Setup-Guide/)
  [Bazarr language settings](https://wiki.bazarr.media/Additional-Configuration/Settings/Languages/)
- Test one movie and one episode that need subtitles and one title with a
  suitable embedded English track. Confirm the new sidecars are readable by
  Jellyfin after a library scan. On the household viewer's account, set
  English as the preferred subtitle language and verify automatic selection
  during playback on the usual device, including with English audio.
  Check subtitle timing and verify the embedded track avoids a duplicate
  download.
- Apply the English profile to the rest of the reviewed library and schedule
  the backlog within provider limits. Record unmatched imports, missing
  subtitles and timing issues for manual follow-up.

## 5. Verify and document recovery

- Confirm all three services restart with their settings intact, the WD
  mount check works, only the intended admin access works, and Jellyfin
  still plays the pilot files. Record import totals and the remaining Bazarr
  backlog.
- Record the Compose location, image digests, access routes and app-state
  backup method. Before upgrades, take an app-consistent backup of each
  config and test restoring it. To roll back the rollout, stop the new
  Compose project, remove any new access routes, and retain the configs.
  Keep generated subtitles by default. Use Bazarr history to identify any
  pilot sidecars that need individual removal.
