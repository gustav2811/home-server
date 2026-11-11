# Section D: Controlled maintenance

The live baseline was audited on 9 November 2026 over Tailscale using the
owner-provided LAN host key alias with strict checking. Ubuntu 26.04 already
refreshes package lists and runs unattended upgrades daily. Both APT timers
are enabled and their service results were successful. The effective origin
list includes the Ubuntu release pocket, the security pocket and both ESM
security pockets. There was no explicit automatic reboot setting, no pending
reboot marker and no output from the package database audit.

Docker and Tailscale are active and enabled at boot. SSH uses an enabled and
active socket. Home Assistant, the collector and both Beszel containers use
`unless-stopped`. The independent heartbeat timer was active. The installed
unattended-upgrade policy passed a dry run. Ubuntu APT parsed the candidate
as a temporary override and reported daily updates, security origins only,
and automatic reboot disabled. A second validation staged the full live drop-in order
with the candidate at its intended destination name. The dry run selected
only resolute-security and the two ESM security pockets. It found no
eligible packages or pending automatic removals, so this run did not
exercise package restart behavior.

## Reviewed rollout and rollback

Record the reviewed commit, the host, and the UTC start time. Stage the
files below from that commit in the unprivileged account. Compare each
staged SHA-256 hash with the reviewed source. Inspect existing targets
before changing them and save a root-owned backup of each replaced file
under a new directory in `/var/backups`. Record the paths of targets that
did not exist so rollback can remove those targets explicitly. Keep the
staged directory and backup free of credentials.

| Source from repository root | Lenovo destination | Mode |
| --- | --- | --- |
| `ops/home-server/maintenance/90-home-server-security.conf` | `/etc/apt/apt.conf.d/90-home-server-security` | 0644 |
| `ops/homeassistant/backup-r2.sh` | `/opt/homeassistant/backup-r2.sh` | 0750 |
| `ops/home-server/monitoring/home_server_monitor.py` | `/opt/home-server-monitoring/home_server_monitor.py` | 0644 |
| `ops/home-server/monitoring/systemd/home-server-maintenance-preflight.service` | `/etc/systemd/system/home-server-maintenance-preflight.service` | 0644 |
| `ops/home-server/monitoring/systemd/home-server-maintenance-post-reboot@.service` | `/etc/systemd/system/home-server-maintenance-post-reboot@.service` | 0644 |
| `ops/home-server/maintenance/reboot-if-required.sh` | `/opt/home-server-maintenance/reboot-if-required.sh` | 0750 |
| `ops/home-server/maintenance/check-image-update.py` | `/opt/home-server-maintenance/check-image-update.py` | 0644 |
| `ops/home-server/maintenance/home-server-image-review.{service,timer}` | Same basenames under `/etc/systemd/system/` | 0644 |

Install files as root:root with the modes above. Apply the APT drop-in
after its staged dry run and restart-policy review. Update the HA backup
script and monitor while their jobs are idle. Run `systemd-analyze verify`
for the new units, reload systemd, and compare installed hashes with the
staged files. Preflight and post-reboot are operator-started oneshots.
Enable the image review timer after the phone delivery check below.

If rollback is needed, disable the image review timer if enabled. Restore
the saved targets and remove only the new targets listed in the rollout
record. Reload systemd and verify the pre-existing backup, health,
heartbeat, and APT timers. Preserve maintenance state and backup evidence
for diagnosis. Rollback of files does not reverse package changes.

Record the following acceptance evidence against the reviewed commit:

- Effective APT security origins, automatic reboot disabled, and the
  first successful daily run under the installed policy.
- Preflight refusal and reason, including a failed backup or health gate.
  Confirm the boot ID stayed unchanged for the skipped run.
- Supervised reboot with changed boot ID, remote SSH/Tailscale and Home
  Assistant response, fresh collector observation and cloud acknowledgement,
  fresh verified backups, and a successful C2 completion.
- External heartbeat Down/Up evidence and maintenance failure/recovery
  notifications accepted on the owner's phone.
- Image-review ntfy delivery, matching journal outcome and next timer
  elapse.

## Daily security updates

1. Read the effective APT periodic, origin and reboot settings with
   `apt-config dump`. Check `apt-daily.timer`, `apt-daily-upgrade.timer`, their
   last results and local overrides, Ubuntu release and support status,
   `dpkg --audit`, and the reboot marker. Read only selected config fields.
   Compare Docker restart policies (inspect only that field) and enabled boot
   units with the infrastructure baseline.
2. Review package restart behavior, including needrestart and maintainer
   scripts. Disabling host reboot does not prevent service restarts. If a
   security transaction can disrupt remote access or critical services, handle
   that transaction in a supervised window until a safe policy is reviewed.
3. Stage the candidate APT drop-in from the reviewed commit. Check the merged
   config and dry-run unattended-upgrades with that effective configuration.
   On the Lenovo, run `sudo -n bash validate-apt-policy.sh 90-home-server-security.conf`
   from the staged maintenance directory. The script preserves the live
   config and may download eligible packages during the dry run.
   Confirm it selects only the intended Ubuntu security origin and that no
   later file re-enables reboot or extends the origin list. Review dependencies
   and restart effects. The candidate preserves both existing ESM security
   origins and removes the base release pocket from unattended selection.
   See [Ubuntu security update documentation](https://documentation.ubuntu.com/security/security-updates/).
4. Preserve any replaced file and the current timer enablement state before
   installing. Check the effective settings again after installation. Observe
   the next scheduled run and its result; do not force a production update
   to prove scheduling. To roll back the policy, restore the prior drop-in and
   timer state; this does not undo package transactions.

## Supervised weekly window

The owner selected Sunday at 07:00 SAST. The WD backup is also scheduled
at 07:00 with up to five minutes of jitter. Start the weekly review at 07:00.
Before any disruptive work, the preflight requires the WD backup to have
succeeded and exited after that Sunday's 07:00 start. A backup that is
still waiting for the timer, an active backup, and an absent completion
timestamp all block the window. Check the timers and keep other operators
from starting manual jobs during the window.

The candidate `home-server-maintenance-preflight.service` runs the C2 checks
without sending check-ins. Its nonzero exit blocks maintenance and its journal
records the reason. Install it alongside the reviewed monitor and backup
writer. Run the existing Home Assistant backup in an approved window or wait
for its next scheduled run to create
`/var/lib/homeassistant-backup/verified-at`. The writer removes the previous
marker when starting a new backup and records UTC completion only after the
R2 byte comparison. C2 uses the durable timestamp after reboot. To roll back,
restore the previous script and monitor together and remove the new unit.

```bash
sudo -n systemctl start home-server-maintenance-preflight.service
```

- **Before disruption:** confirm a trusted remote session and console fallback,
  an advancing independent external heartbeat, tested service recovery,
  working Docker and Home Assistant, fresh collector observations and cloud
  acknowledgements, and fresh verified off-device backups for both services.
  Check storage health and capacity, AC power, package manager health and active
  jobs. Defer for an active backup, media copy or verification, or competing APT
  transaction. Use a single operator for the entire window.
- **Back up and review:** record maintenance start with the existing C2 start
  service. If refreshing backups, run the existing jobs to completion and
  verify the recovery points. Home Assistant backup briefly stops the service.
  Simulate the intended APT transaction; review package versions, dependencies,
  removals and restart effects. Apply only the approved transaction.
- **Recheck immediately before reboot:** if the reboot marker is absent, skip
  reboot and verify services. If present, require the preflight to pass again
  and confirm the owner or operator is present. On any missing, stale or failed
  check, skip the reboot, record the reason and use C2 maintenance abort if a
  window was started. Do not kill jobs, remove locks or reset monitoring
  baselines to make a gate pass. Install `reboot-if-required.sh` in the
  root-owned maintenance directory. From the supervised session run
  `sudo -n bash /opt/home-server-maintenance/reboot-if-required.sh --check`
  to rehearse the gate, then use `--reboot` when the operator checks pass
  and the reboot is approved. The script checks the Ubuntu reboot marker,
  C2 state, preflight and queued jobs before requesting a reboot. In reboot
  mode it temporarily stops the enabled APT and backup timers before the
  final check, leaving their enablement intact. It restores the timers if
  the reboot is declined, and boot restarts them after a successful request.
  The operator must keep manual backup and APT jobs out of this window.
  Save the printed previous boot ID in the operator's local notes.
  If no reboot was required, use the normal C2 completion service after
  verifying recovery from the package transaction.
- **Verify recovery:** reconnect from the Mac, confirm the boot ID changed and
  the expected kernel is running. Check SSH/Tailscale access, Docker and Home
  Assistant HTTP, and confirm durable observations and cloud acknowledgements
  advanced after the boot. Check spool/backlog, storage and backup evidence.
  Verify that C2 accepts the verified backup timestamp from before the reboot
  with no current-boot backup exit timestamp. After those operator checks,
  run `sudo -n systemctl start "home-server-maintenance-post-reboot@${previous_boot_id}.service"`
  with the boot ID saved before the reboot. The unit requires a changed boot
  ID and a durable observation and cloud acknowledgement later than the
  new boot time, then runs the normal C2 completion gates. A failed check
  marks the window aborted so the scheduled C2 check reports failure. After
  diagnosis and recovery, retry the unit with the same previous boot ID.
  Verify the external maintenance signal after completion.
  If the host cannot be reached, rely on the independent heartbeat outage
  alert and use the recovery runbook.
- **Keep the signals distinct:** the independent host heartbeat reports that
  the host can reach Healthchecks. It must continue independently of Docker
  and is not evidence that post-boot checks passed. The C2 maintenance signal
  reports the maintenance outcome; verify both at the external service.

The Section B reboot established that the host and services can return, but
the backup and NVMe checks initially failed. It does not establish acceptance
of the Section D skip path, automatic conditional reboot, or external failure
notification. Test the skip path without disrupting production, confirm the
external Down/Up delivery for the maintenance signal, then review a supervised
reboot before proposing any unattended reboot timer.

## Application images

Use the read-only registry checker during the weekly review. Obtain the
running container's registry digest and platform from `docker image inspect`
using its actual image ID. Then pass the pinned reference and upstream
candidate to the checker. Buildx reads registry metadata directly.
See [Docker Buildx registry inspection](https://docs.docker.com/reference/cli/docker/buildx/imagetools/inspect/).

```bash
python3 ops/home-server/maintenance/check-image-update.py \
  ghcr.io/home-assistant/home-assistant@sha256:23f4dfbb69ce76315dbc4de7915504f1c2dcecd7ca2648113a493a385972e133 \
  ghcr.io/home-assistant/home-assistant:stable
```

The example uses the digest observed on the Lenovo on 9 November 2026.
It reported a candidate image change. The script compares linux/amd64
manifests and prints the immutable candidate digest for review. A registry
error exits nonzero and leaves update status unknown.

Track Home Assistant stable and the chosen Beszel hub and agent release
together. For the collector, supply the digest recorded by a successful
`tapo-v*` release workflow. Review release notes, the backup and rollback
before deploying any candidate. The registry checker needs no Docker socket
and makes no image or container changes. Scheduled delivery still needs live verification.

The owner chose a dedicated long, randomly named topic on free ntfy.sh.
Anyone who learns the topic name can read or publish to it. Subscribe on
the phone and keep the topic name out of logs and Git. The phone alert is
generic and image details stay in the Lenovo journal. Provision a dedicated publisher token directly
on the host as a root-owned 0600 JSON credential at
`/etc/home-server-maintenance/ntfy-publisher.json` with keys `topic` and
`token`. See [ntfy publishing authentication](https://docs.ntfy.sh/publish/#authentication).

Install the checker at `/opt/home-server-maintenance/check-image-update.py`
and the adjacent service and timer under `/etc/systemd/system`. Install a
root-owned, readable `/etc/home-server-maintenance/images.json` inventory.
Its top-level value is a list of objects with keys `name`, `deployed` and
`candidate`. Use the registry digest from the running image for `deployed`.
Update this inventory after each reviewed deployment. Public registry
references work from the service's empty Docker config. A private image
requires separate scoped registry credentials before adding it.

Start the service once during the approved rollout with a known candidate
change and confirm phone receipt. Check its journal for successful comparisons
and verify the next timer elapse. Then enable the timer. It publishes a
weekly digest when it finds differences or a registry query fails. Roll back
by disabling the timer and removing the service, checker and credentials.

On 9 November 2026 the owner confirmed phone delivery from the Lenovo.
The generic alert succeeded after the free-topic change. The deployed
checker matched the repository file by SHA-256, and systemd showed the
first scheduled run on 15 November at 07:00 SAST. The installed inventory
currently covers Home Assistant. The previous checker is saved in
`/var/backups/home-server-image-review.1NVr7nUR`.

On 9 November 2026 at 18:36 SAST, the Lenovo installed the APT policy,
backup writer, monitor, reboot gate and maintenance units from merged
commit `9e2d16f`. The effective APT configuration enabled daily security
updates from Ubuntu and ESM with automatic reboot disabled. The staged
dry run found no eligible packages. The next scheduled upgrade was
10 November at 06:18 SAST. The rollback copies of the previous backup
writer and monitor are in `/var/backups/home-server-section-d.xDWgYnB7`.
The APT drop-in and maintenance units were new targets.

The live reboot check skipped because Ubuntu had no reboot marker. The
live preflight refused maintenance because the updated backup writer had
yet to produce its first verified timestamp. Confirm the next successful
scheduled backup, repeat preflight, and record a supervised reboot and
external alert acceptance when a reboot is required.

On 11 November 2026, maintenance preflight passed after the verified Home
Assistant backup marker was available. The image review inventory expanded
to 12 upstream channels in [images.json](images.json). A read-only registry
comparison completed for every channel. Home Assistant and Bazarr had newer
candidates for review. Home Assistant was recreated using its existing image
digest. Tapo collector releases remain tracked through the repository's
published GHCR workflow. The next weekly report remains 15 November at
07:00 SAST.
