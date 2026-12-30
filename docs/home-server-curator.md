# The curator: Jellyfin programming by Marvin

Status: **deployed 2026-12-08** on the Lenovo; nightly timers on (00:30 run, 07:35 cards). Code in `ops/home-server/devops-agent/` (`curator.py`, `curate`, `CURATOR.md`, `91-home-server-curator`, `home-server-curator*.{service,timer}`), tests in `test_curator.py`.

## What it does
Every night at 00:30 the curator programmes the Jellyfin library like a repertory cinema and a film magazine:

| Job | Where it shows | Who decides |
| --- | --- | --- |
| **Covers** from [Mediux](https://mediux.io): up to 6 titles a night, new arrivals first | Beside the media files (`poster`, `backdrop`, `logo`, season posters, episode title cards) | Curator, full freedom. Your covers are never replaced |
| **Editorial shelves**: themed and era shelves ("Class of 1999", "Heists With Heart"), 1 or 2 rotated a week | Jellyfin collections | Curator |
| **Franchise shelves**: TMDB film franchises as seeds; the curator can rename, merge, add series, or create its own (Game of Thrones and A Knight of the Seven Kingdoms make "Westeros") | Jellyfin collections, with Mediux collection art when built from a TMDB franchise | Curator |
| **Top 10 Films / Top 10 Series**: what the house watched in the last 30 days plus TMDB trending titles on disk, rebuilt by a fixed rule before Kino starts (`curator.py top-ten` runs it now), with house-style covers. Shown as Home rows with rank numerals | Jellyfin collections | Automatic (Kino can't change them) |
| **Staff Picks**: three Home rows, each showing one shelf Kino chooses (its own, or one of yours, featured but never edited), at most one swap a night. A retired pick falls back to your Staff Picks collections | Collection Sections rows KinoStaffPick1-3 | Curator |
| **Picked for You**: 8 to 15 unwatched titles per viewer, from their history and favourites. The first few open that viewer's Home billboard | A private playlist per Jellyfin user (house-style cover added automatically), shown as a Home row | Curator |
| **Clear-out**: series nobody has opened in 120 days (or ever, once 60 days old), largest first, at most 3 a day | Card in the curator's Telegram chat: **Delete files** / **Keep** | **You.** Delete is permanent, after a "Delete for good?" message with its own **Delete** button |
| **Requests**: trending films not on disk, at most 2 a day | Card in the curator's chat: **Request** / **Skip** | **You.** Request adds the film to Radarr and starts a search |
| **Household requests** from Seerr (via Jellyfin Enhanced): one card per request, posted seconds after Seerr's webhook fires and edited in place as it moves on (approved → in Jellyfin, or declined or failed) | Card in the curator's chat; **Approve** / **Decline** only on a request waiting for approval | Seerr's rules (family requests are auto-approved). **You** for anything that waits |
| **Delete requests**: in Jellyfin, the **Delete** button on a film or series page (one tap and a confirm), or **Report issue** → type **Other**, with "delete" (or "remove") in the message. From anyone Seerr lets auto-approve (the family default), it goes ahead 24 hours later; at most 5 a day go ahead on their own. Only a message that says nothing else ("please delete this") gets that timer: "please remove the swearing" waits for you. A season-only ask, a user without auto-approve, or one over the cap waits for you. Seerr does the delete (Radarr or Sonarr remove the title and its files, no import exclusion, so it can be requested again) and the issue is resolved with a comment the reporter sees | Card in the curator's chat: **Keep** / **Delete now** (edited when it's done, withdrawn or kept) | The household, with your **Keep** as the veto. **You** for anything that waits |

Household request cards are not held; between 22:00 and 07:00 they arrive silently. The cards from the night run are held until **07:35** (Marvin's quiet hours). They arrive in the curator's own Telegram chat (a separate bot from Marvin). Only you see it; viewers only see Jellyfin.

## Kino's eyes
Kino reads images. Besides MediUX previews and its own cover drafts, `look <id>`, `look-shelf <shelf>` and `look-home <viewer>` put a picture of what is actually live on its desk (contact sheets from `contact_sheets.py`): a title's poster and billboard slide, a shelf with its cover and members, a viewer's Home. It must `look` after every `art` and report only what it verified. For choosing art it has an editor's lightbox: `look-sets <id>` (every MediUX set for a title side by side), `look-franchise <collection>` (each creator's collection set as a row of posters across the films, under what is on the server now) and `look-creator <name>` (a creator's recent work). MediUX images are cached on disk (`/var/lib/home-server-curator/mediux-img/`), each fetched once. Why: on 10 Dec it applied a MediUX set that held only a backdrop to Chamber of Secrets and told the owner the film had a new matching cover. `preview` now warns about sets without a poster, `art` names what it placed and what it left alone, and a backdrop-only set no longer counts as a cover on the agenda.

**Franchise sets (30 Dec):** MediUX files most franchise art as *collection sets* (one creator's posters for every film), not as sets for each film. Kino's tools only read the per-film sets, so for weeks it reported "MediUX has no artwork" for films like Home Alone, Spider-Man and Licence to Kill. `sets`, `look-sets`, `preview`, `art`, `creator` and `new-sets` now include the collection sets that cover a film, and `art` places only that film's part. Installed 30 Dec: 10 of the 15 films without art now have sets to choose from; the other 5 have none on MediUX. The previous files are in `/var/backups/home-server-devops/pre-franchise-sets.kluahv`. Kino uses MediUX's public API only. It doesn't browse mediux.io: the site's `robots.txt` turns AI crawlers away.

The owner can put a poster in place by hand (a `poster.jpg` beside the media; Kino never replaces it), then `sudo curator.py refresh-art <itemId>` makes Jellyfin show it.

## The feedback loop
The curator keeps a taste profile in `/var/lib/home-server-curator/curator.db` and gives it to the editor every night:
- **Revert** on a cover in the programme card restores what was there before and counts against that Mediux creator.
- **Replacing a cover yourself** (a new `poster.*` file, or a new image in Jellyfin) is noticed the next night: the curator marks it as yours, never touches it again, and counts it against that creator.
- **Your words**: talk to Kino in its chat (or start a message to Marvin with `curator`). Kino answers as a conversation. When you tell it something lasting ("no horror for Ron") it remembers it, and when you ask for changes ("less neon, more noir") it starts a programme run with your words (at most 3 extra runs a day; after that, at the next nightly run). A plain "hello" changes nothing.
- **Keep / Delete / Request / Skip** taps are remembered. A kept series is not suggested again for 6 months.
- The editor writes short taste notes each night from all of the above.

## What Kino remembers
Kino uses the shared agent memory (`agent_memory.py`, also Marvin's) with its own store; nothing is shared between them. Notes about **viewers**, **titles**, **creators** and **the house**, in `curator.db` (`memory` table):
- 📌 **Your notes:** what you tell Kino in chat, kept in your words and tied to a viewer or title ("no horror for Ron"). They never fade. Kino follows them wherever they apply, for example in that viewer's picks.
- 👀 **Kino's observations:** things it verified in the data, each with its evidence ("Cara finishes romcoms within two days", "no English subtitles on this file"). They fade after 30 days unless the data shows them again. Kino can retire its own observations but never yours.
- **Where notes appear:** at the point of use (a viewer's history, a title's details, a creator's sets), not in every prompt. `curate recall` lists everything.
- **Your control:**
  - Every new observation appears on the morning card with a **Forget** button.
  - `/memory` in Kino's chat lists everything it keeps, each with **Forget**.
  - Kino is told about anything you make it forget, so it doesn't learn it again.
- **Not claude-mem:** that is session memory for coding. It records every tool call through an extra model call, has no notion of people or titles, and writes memory from raw tool output with no evidence or owner check.

## Chatting with Kino
Kino's Telegram chat is a conversation as well as a card feed.
- **Instant acknowledgement**: the gateway reacts 👀 to your message the moment it arrives, and shows "typing…" until the answer lands (at most 2 minutes). Marvin's chat works the same way.
- **Ask anything**: "something light for tonight?", "what did Ron ask for?", "why that shelf?". Kino looks things up with its read tools before answering, and never invents a title.
- **Picks** come as cards with an **▶️ Open in Jellyfin** button (`jellyfin_public_url` in `curator.json`). Films we don't have come as **Request / Skip** cards; only your tap requests them (at most 5 a day from chat, separate from the nightly 2).
- **Menu**: `/pick` (a film for tonight, answered by Kino), `/requests` (the household's latest Seerr requests and where each is) and `/new` (what arrived lately). `/requests` and `/new` answer instantly, with no AI involved.
- **How it runs**: `chat_root` queues your words in `curator.db` and starts `home-server-curator-chat.service` (`curator.py chat`, root). It takes the curator lock (a programme run waits for a chat, and a chat waits for a programme run and tells you so), opens a **chat-mode run** and resumes Kino's ongoing Claude session (fresh after 3 days or 40 messages, with a recap of the last exchanges). In chat mode the only writes are `suggest`, `propose-request`, `remember` and `rework`. Every shelf, playlist or cover change is refused until a programme run. At most 40 messages a day.

## How it is built
The curator is an **agent loop**, built like Marvin. Rules are enforced in the tool, not by limiting what the agent is shown.
- `curator.py run` (root, timer or your feedback) opens a run: it records the run's limits in `run.json`, clears a desk folder, and starts Claude (Opus) as the unprivileged `home-server-curator` user with `CURATOR.md` as its runbook.
- The agent has two tools: **Bash**, limited to `sudo -n /opt/home-server-devops/bin/curate <tool>` (sudoers `91-home-server-curator`) and to `web read`, `web links` and `web status` ([the shared browser](home-server-agent-web.md): seven film sites, 15 pages a day), and **Read**, limited to its desk, where `curate preview` puts Mediux posters and backdrops for it to look at.
- **Read tools** (output marked untrusted):
  - The basics: `library`, `item`, `collections` (yours and its own), `collection`, `viewers`, `history`, `trending`, `franchise`, `sets`, `preview`, `taste`, `clear-out-candidates`, `shelves`.
  - Whether its work lands: `shelf-stats` (titles watched on each shelf since it went up), `pick-stats` (Picked for You finished, started or ignored), `abandoned`.
  - Real themes: `keywords`, `keyword-search` (TMDB plot keywords), `people`, `filmography` (director retrospectives), `similar`.
  - Timing: `calendar` (SA public holidays, the southern-hemisphere season, round-number film anniversaries, birthdays of directors and stars in our films), `weather` (Open-Meteo; needs `location` in `curator.json`), `upcoming` (Sonarr/Radarr calendars).
  - The library and household: `gaps` (missing franchise parts and episodes), `media` (HDR, runtime, audio and subtitle languages), `disk` (free space trend, GB per viewer who finished), `requests` and `recently-added` (Seerr requests per viewer, and whether they watched them), `creator` and `new-sets` (MediUX creator pages and the daily feed for our titles).
  - TMDB facts are cached 7 to 90 days in `curator.db`; people's birthdays are cached 90 days.
- **Write tools**, each validated and capped per run in `curate`:
  - `shelf` / `retire`: its own shelves only.
  - `collection-add` / `collection-remove` / `rename`: any collection, yours included, at most 10 edits a run. Each one is reported in the morning card, and it can never delete yours.
  - `playlist`: a viewer's Picked for You.
  - `art`: covers. Refused on your covers and on any it was told to leave.
  - `propose-clear-out` / `propose-request`: send a card to you; they never act.
  - `taste-notes`, `note`.

  Outside a run, every write is refused. In a dry run, every write is refused and recorded as "would".
- **Deletion and requests happen only on your tap.** A button tap goes gateway → inbox → `chat_root.py` → `curator.decide()`, the same owner-checked path as Marvin's other buttons. Before deleting, it re-reads the series from Sonarr and refuses if its ID or path changed. Proposals expire after 14 days, and a second tap does nothing. Deletion is `DELETE /api/v3/series/{id}?deleteFiles=true&addImportListExclusion=true`.
- Covers are written atomically, owned by the media owner, and only inside `/srv/home-storage/household/{movies,series}/Library`. An older file of the same name is moved to `/var/lib/home-server-curator/art-backups/` first, so **Revert** can restore it.
- The Arr API keys are read from their own `config.xml` at run time; nothing is copied. Mediux etiquette: ETag revalidation, no polling, back off on 429/503, the creator named on every card.

## Setup (once)
1. **Jellyfin API key**: Dashboard → API Keys → **+**, name it `curator`. On the server:
   ```bash
   ssh -t home-server 'sudo install -d -m 0700 /etc/home-server-devops/curator && sudo sh -c "umask 077; cat > /etc/home-server-devops/curator/jellyfin.token"'
   ```
   Paste the key, press Enter, then Ctrl-D.
2. **TMDB read token** (optional; enables the trending part of Top 10, requests and franchise seeds): themoviedb.org → Settings → API → *API Read Access Token*. Same command, file `tmdb.token`.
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
| Household requests | Seerr's webhook agent posts to `seerr_hook.py` (`home-server-seerr-hook.service`, its own unprivileged user, listening only on the `media-arr_default` gateway, port 8791). It checks the shared secret (`/etc/home-server-devops/seerr-hook.secret`, passed in as a systemd credential), ignores the payload and touches `/var/spool/home-server-seerr-hook/kick`. `home-server-curator-requests.path` then starts `curator.py requests` as root, which re-reads Seerr's API. A 15-minute timer catches anything a webhook missed. The first poll only notes requests that already exist. Re-point the webhook with `curator.py seerr-webhook <url>` (`install-chat.sh` does it). Pause with `sudo -n systemctl disable --now home-server-curator-requests.path home-server-curator-requests.timer` |
| Delete requests | The same doorbell and `curator.py requests` run (Seerr's webhook also fires on issue created and resolved; re-run `curator.py seerr-webhook <url>` after deploying, which `install-chat.sh` does). It reads open Seerr issues, and on every run checks open delete cards: past their due time it re-reads the issue and refuses if it was closed or now points at a different title, then calls Seerr's `DELETE /api/v1/media/{id}/file`. Tune with `issue_delete_grace_hours` and `issue_deletes_per_day` in `curator.json`. Needs Jellyfin Enhanced's **Show 'Report Issue' Button** on |
| Try a tool | `sudo -n /opt/home-server-devops/bin/curate help` (reads work any time; writes only inside a run) |
| Log | `/var/log/home-server-devops/curator.log`, `journalctl -u home-server-curator` |
| Pause | `sudo -n systemctl disable --now home-server-curator.timer home-server-curator-post.timer` |
| Tune | `/etc/home-server-devops/curator.json` (caps, idle days, playlist name, Radarr root and profile) |

Removing the curator leaves your library intact: delete its collections and the "Picked for You" playlists in Jellyfin, and revert covers from the backups folder if you want the old ones back.

## Deployment record (2026-12-08)
- Installed with `install-chat.sh`. Marvin's previous files are in `/var/backups/home-server-devops/pre-curator.Uknmot`. The 180-plus devops tests pass on the server.
- Verified live:
  - The curator user can run `curate` through sudo, and nothing else (`sudo ls` is refused).
  - Dry run: every write was refused and recorded. A shell variable in a command was blocked by Claude Code's permissions.
  - Two real runs: 8 shelves (Westeros, Bond After the Classic Years, Class of 2002, ...), Picked for You for 6 viewers, 10 covers, 2 request cards in Slack.
  - Jellyfin uses the curator's cover files in place, so override detection holds.
- Found and fixed on the live server:
  - Jellyfin hides films that are in a collection unless asked not to (`CollapseBoxSetItems=false`): 22 of 111 films were visible.
  - `GET /Items/{id}` and collection members need a named user; reads go as the first administrator.
  - The installed Claude Code (2.1.218) refuses Opus 5.5, so the curator runs on Sonnet 5.5 (`model` in `curator.json`).
  - An API error had passed as an empty programme; it now fails the run.
- Not yet seen: a clear-out card and its Delete confirm dialog in Slack (there are no candidates yet), and `weather` (no location set).

## Deployment record (2026-12-09): agenda, Stop hook, shared memory
- **Backups:** code, sudoers and both databases are in `/var/backups/home-server-devops/pre-memory.PakgJr`.
- **Tests:** 290 of 291 passed on the server. The exception was `test_engineer.Media.test_refuses_what_it_should`, which failed the same way on `main`. On Linux the test root sits under `/tmp`, which `send-image` allows, so the test's "outside" file wasn't outside. Fixed the same day: the scratch folder is now `ops.SCRATCH`, and the test gives it its own folder; all 292 tests pass on the server.
- **Marvin's migration:** the one owner preference (no Home Assistant restarts 18:00–22:00) is now an owner note, and the one kept house note (flaresolverr has no healthcheck) is now a fact. Nothing is left to review, and `/memory` shows both with Forget.
- **Kino's dry run:** the agenda was met. 6 covers in 6, picks for a viewer who had none, and a calendar hook (Judi Dench's birthday, Diamonds Are Forever at 55). The Stop hook fired (`done_check allowed`).
- **Stop hook check:** a separate live test confirmed that a Stop hook block is honoured under `claude -p`. The hook blocked once, Claude carried out the instruction, then finished.
- **`skip_viewers`:** set to `["gustav-admin"]` (an admin account, not a viewer).
