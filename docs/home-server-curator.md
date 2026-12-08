# The curator: Jellyfin programming by Marvin

Status: **built 2026-12-08, not yet deployed.** Code in `ops/home-server/devops-agent/` (`curator.py`, `CURATOR.md`, `home-server-curator*.{service,timer}`), tests in `test_curator.py`.

## What it does
Every night at 00:30 the curator programmes the Jellyfin library like a repertory cinema and a film magazine:

| Job | Where it shows | Who decides |
| --- | --- | --- |
| **Covers** from [Mediux](https://mediux.io): up to 6 titles a night, new arrivals first | Beside the media files (`poster`, `backdrop`, `logo`, season posters, episode title cards) | Curator, full freedom. Your covers are never replaced |
| **Editorial shelves**: themed and era shelves ("Class of 1999", "Heists With Heart"), 1 or 2 rotated a week | Jellyfin collections | Curator |
| **Franchise shelves**: TMDB film franchises as seeds; the curator can rename, merge, add series, or create its own (Game of Thrones and A Knight of the Seven Kingdoms make "Westeros") | Jellyfin collections, with Mediux collection art when built from a TMDB franchise | Curator |
| **Popular Now**: this week's TMDB trending films that are already on disk | Jellyfin collection | Automatic |
| **Picked for You**: 8 to 15 unwatched films per viewer, from their history and favourites | A private playlist per Jellyfin user | Curator |
| **Clear-out**: series nobody has opened in 120 days (or ever, once 60 days old), largest first, at most 3 a day | Slack card: **Delete files** / **Keep** | **You.** Delete is permanent, after Slack's "Delete for good?" confirm |
| **Requests**: trending films not on disk, at most 2 a day | Slack card: **Request** / **Skip** | **You.** Request adds the film to Radarr and starts a search |

The Slack cards from the night run are held until **07:35** (Marvin's quiet hours). Only you see Slack; viewers only see Jellyfin.

## The feedback loop
The curator keeps a taste profile in `/var/lib/home-server-curator/curator.db` and gives it to the editor every night:
- **Revert** on a cover in the programme card restores what was there before and counts against that Mediux creator.
- **Replacing a cover yourself** (a new `poster.*` file, or a new image in Jellyfin) is noticed the next night: the curator marks it as yours, never touches it again, and counts it against that creator.
- **Your words**: reply in the thread of any curator card, or start a message to Marvin with `curator` ("curator: less neon, more noir"). It is saved and the programme is reworked straight away (at most 3 extra runs a day; after that, at the next nightly run).
- **Keep / Delete / Request / Skip** taps are remembered. A kept series is not suggested again for 6 months.
- The editor writes short taste notes each night from all of the above.

## How it is built
- `curator.py` (root, a timer) gathers facts from Jellyfin, Sonarr, TMDB and the public Mediux API and does every write. The Arr API keys are read from their own `config.xml` at run time; nothing is copied.
- The **editor** is one Claude run (Opus, as the unprivileged `home-server-curator` user) with only the **Read** tool, limited to a desk folder of Mediux preview images. It gets the library digest and taste profile, and answers with one JSON plan. `validate()` drops every ID that is not in the digest, enforces the caps, and keeps watched films out of picks. Titles, overviews and Mediux set names are untrusted data; the brief (`CURATOR.md`) says so, and the validator makes it matter less.
- **Deletion and requests never happen in a run.** A run only creates proposals. A Slack button goes gateway → inbox → `chat_root.py` → `curator.decide()`, the same owner-checked path as Marvin's other buttons. Before deleting, it re-reads the series from Sonarr and refuses if its ID or path changed. Proposals expire after 14 days, and a second tap does nothing.
- Deletion is `DELETE /api/v3/series/{id}?deleteFiles=true&addImportListExclusion=true`, so Sonarr removes the files and will not fetch the series again.
- Covers are written atomically, owned by the media owner, and only inside `/srv/home-storage/household/{movies,series}/Library`. Any older file of the same name is moved to `/var/lib/home-server-curator/art-backups/` first, so **Revert** can restore it.
- Mediux etiquette (their API rules): ETag revalidation for every call, no polling, back off on 429/503, the creator named on every card.

## Setup (once)
1. **Jellyfin API key**: Dashboard → API Keys → **+**, name it `curator`. On the server:
   ```bash
   ssh -t home-server 'sudo install -d -m 0700 /etc/home-server-devops/curator && sudo sh -c "umask 077; cat > /etc/home-server-devops/curator/jellyfin.token"'
   ```
   Paste the key, press Enter, then Ctrl-D.
2. **TMDB read token** (optional; enables Popular Now, requests and franchise seeds): themoviedb.org → Settings → API → *API Read Access Token*. Same command, file `tmdb.token`.
3. **Install** from a staged copy of `ops/home-server/devops-agent/` (unlock sudo first): `sudo ./install-chat.sh`. It creates the `home-server-curator` user, installs the units, and enables both timers once `jellyfin.token` exists.
4. **Dry run** before the first night. It shows the plan and touches nothing in Jellyfin or on disk:
   ```bash
   ssh home-server 'sudo -n /usr/bin/python3 /opt/home-server-devops/bin/curator.py run --dry-run'
   ```

## Operations
| Task | Command (on the server) |
| --- | --- |
| What it manages | `sudo -n /usr/bin/python3 /opt/home-server-devops/bin/curator.py status` |
| Run now | `sudo -n systemctl start home-server-curator.service` |
| Log | `/var/log/home-server-devops/curator.log`, `journalctl -u home-server-curator` |
| Pause | `sudo -n systemctl disable --now home-server-curator.timer home-server-curator-post.timer` |
| Tune | `/etc/home-server-devops/curator.json` (caps, idle days, playlist name, Radarr root and profile) |

Removing the curator leaves your library intact: delete its collections and the "Picked for You" playlists in Jellyfin, and revert covers from the backups folder if you want the old ones back.

## Not verified yet (check on deploy)
- Jellyfin 12.4 endpoints used: `POST /Collections`, `POST /Playlists` (private, per user), `GET /Items/{id}/Images` (`Path`), `POST /Items/{id}/Refresh`, collection image upload.
- The `home-server-curator` user can run `/opt/home-server-devops/claude/claude`.
- Slack renders the Delete confirm dialog and in-place card updates for curator cards.
