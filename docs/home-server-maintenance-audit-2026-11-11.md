# Home server maintenance audit

11 November 2026, approximately 08:46–08:49 SAST. The Lenovo was inspected over Tailscale SSH using the existing `home-server` alias and `sudo -n`. The host audit used read-only inventory, status queries and bounded application probes. No service, configuration, image, backup job or storage mount was changed.

## Compose inventory

All 13 containers were running, with zero Docker-recorded restarts on the current instances. Five reported `healthy`. The other eight had no Docker health check. Nine use `unless-stopped`. The four `media-arr` services intentionally use `restart: "no"` because systemd supervises the project and gates startup on the WD mount.

| Compose project | Services | Docker health | Startup and dependencies |
| --- | --- | --- | --- |
| `home-collector` | `collector` | Healthy | Docker restart policy and separate watchdog. Published GHCR digest and persistent SQLite spool. |
| `home-server-monitoring` | `beszel-hub`, `beszel-agent` | Hub healthy, agent unchecked | Docker restart policies. Agent uses host networking, connects outbound and reads container stats through the local Docker API proxy. Live Compose uses a WD-usage overlay. |
| `home-server-network` | `adguard-home`, `caddy` | Both unchecked | Docker restart policies and enabled project unit with a firewall dependency. Existing external DNS check covers AdGuard. |
| `homeassistant` | `homeassistant` | Unchecked | Docker restart policy. Daily encrypted backup briefly stops Home Assistant. C2 already probes its HTTP API. |
| `jellyfin` | `jellyfin` | Healthy | Docker restart policy. Read-only media mounts on WD, config and cache on SSD, Intel render device passed through. No dedicated mount-aware service unit. |
| `media-arr` | `sonarr`, `radarr`, `bazarr`, `qbittorrent` | All unchecked | `media-arr.service` binds to Docker and the WD mount. An application exit causes a project restart. |
| `prowlarr` | `prowlarr` | Healthy | Docker restart policy. Joins `media-arr_default` as an external network. |
| `seerr` | `seerr` | Healthy | Docker restart policy. Also joins `media-arr_default`. |

The current names come from two mechanisms. The five network, monitoring and Home Assistant containers have explicit names. The other eight use Compose-generated `project-service-1` names. Use Compose project and service labels as the operational identity. Standardize on generated names as services are recreated, starting with the media projects. Audit backup scripts, monitoring, rollout tooling and application DNS aliases before changing explicit names. The Beszel SMART deployment script already references `home-server-beszel-agent` by name. Keep the `media-arr_default` network stable unless Sonarr, Radarr, Prowlarr and Seerr are migrated together. Eight projects can share conventions while retaining their own deployment and rollback boundaries.

## Health coverage

| Missing Docker check | Observed | Proposed signal |
| --- | --- | --- |
| AdGuard Home | Direct UDP and TCP queries succeeded. The scheduled DNS check succeeded and covers upstream answers, filtering and local rewrites. | Use a bounded local DNS query for Docker health if the image has suitable tooling. Keep the existing external functional check. |
| Caddy | Caddy listens on LAN TCP 443. The host-local probe timed out, consistent with the documented ingress rules that permit this listener from the LAN interface. | Use a verified HTTPS request from a LAN client with the expected hostname and trusted CA for end-to-end coverage. Add an in-container check only if it can test serving without widening access or relying on the admin API. |
| Beszel agent | Current per-container metrics were visible in the supplied Beszel snapshot. | Check last sample or agent connection freshness from the Hub. The outbound-only agent has no expected local HTTP listener. |
| Home Assistant | Local UI returned HTTP 200 and unauthenticated `/api/` returned the expected 401. The Tailscale UI returned 200. | Use the bounded API response for local readiness. Keep backup downtime suppression in the existing external monitor. |
| Sonarr and Radarr | Both loopback `/ping` endpoints returned 200. | Test the same endpoints from inside the pinned images before adding Docker checks. |
| Bazarr and qBittorrent | Both loopback UIs returned 200. | Validate a cheap, stable readiness endpoint for each image. A login page verifies the web server response only. |

Jellyfin, Beszel Hub and Home Assistant all returned HTTP 200 over their current Tailscale HTTPS routes from the Mac. Jellyfin, Beszel Hub, Prowlarr and Seerr responded on local health or status endpoints. The collector reported a fresh durable observation and cloud acknowledgement, no pending or quarantined batches, synchronized time and verified off-device backup health.

Use a consistent starting probe cadence of 30–60 seconds, a short timeout, three failures and a startup grace period tuned to each service. Validate probe binaries and expected responses against the pinned images. Docker health status is a readiness signal, and restart policies respond to process exits. Use the existing host-level checks for alerts about stale data, missing backups and failure to recover. [Compose health check reference](https://docs.docker.com/reference/compose-file/services/#healthcheck) · [Docker restart policy reference](https://docs.docker.com/engine/containers/start-containers-automatically/)

## Capacity and performance

| Signal | Observed |
| --- | --- |
| CPU and memory | Eight logical CPUs. CPU was 80–98% idle in short live samples and 96% idle across 10 November. About 4.5 GiB of 7 GiB RAM was available, and container working sets totaled about 1.8 GiB. About 365 MiB of swap was occupied, with no sustained swapping or memory pressure in the live samples. |
| Internal SSD | Root was 5% used with 423 GiB free. Peak recorded NVMe utilization was 3.4% across the available 9–11 November samples. SMART reported no critical warning or media errors, and the error-log count of 13,566 matched the documented baseline. |
| WD USB disk | 31% used with 2.5 TiB free. The 9 November 16:30 interval recorded 95.4% utilization with 32.7 ms average request wait. The 10 November peak was 31.9%. SMART passed with zero reallocated, pending or offline-uncorrectable sectors. |
| Docker storage and logs | 18 images, about 10 GB total and 240 MB reported reclaimable. No stopped containers, local Docker volumes or build cache. Journals used about 314 MB. The four `media-arr` `json-file` logs had no size or file-count limits, and their active files totaled about 414 KiB. Other projects use explicit rotation or Docker's rotating `local` driver. |
| Network and playback | The host's LAN uplink is Wi-Fi. Jellyfin's Intel render device is mapped, and the deployment record has a previous successful hardware transcode. This audit checked reachability and the device mapping. It did not measure throughput during playback or trigger a transcode. |

The WD is the first place to measure if playback stalls. Its high-utilization interval shows intermittent contention, but the samples do not identify the workload. Compare direct play and one hardware transcode during normal use, then check whether download verification, imports, scans or backup jobs coincide with stalls. Capture disk utilization and latency, host CPU and the client's playback mode. The current evidence supports leaving memory limits, swap policy and CPU tuning alone. Broad image pruning would recover little space.

### Beszel 24-hour follow-up

Queried the Hub's SQLite database in read-only mode over Tailscale. Each series had 72 consecutive 20-minute records. The host window ended at 09:10 SAST on 11 November and the container window ended at 09:00. Container means use the records in which each service appeared. The network column combines receive and transmit. Beszel does not attribute traffic to the individual host-network containers in these records.

| Container | Samples | Mean CPU | Highest 20-minute CPU | Mean memory (MiB) | Mean traffic (kB/s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Jellyfin | 72 | 0.17% | 2.48% | 438 | 35.15 |
| Seerr | 50 | 0.07% | 0.17% | 190 | 1.14 |
| Radarr | 72 | 0.06% | 0.54% | 187 | 4.54 |
| Bazarr | 72 | 0.07% | 1.07% | 185 | 0.64 |
| Home Assistant | 72 | 0.10% | 0.15% | 183 | — |
| Sonarr | 72 | 0.05% | 0.15% | 164 | 0.98 |
| Prowlarr | 65 | 0.05% | 0.22% | 157 | 0.89 |
| qBittorrent | 57 | 0.76% | 4.25% | 82 | 1,306.45 |
| AdGuard Home | 72 | 0.01% | 0.01% | 43 | — |
| Collector | 72 | 0.71% | 0.80% | 36 | 0.34 |
| Beszel Hub | 72 | 0.02% | 0.02% | 24 | 0.16 |
| Beszel agent | 72 | 0.01% | 0.01% | 13 | — |
| Caddy | 72 | 0.00% | 0.00% | 13 | — |

- Host CPU averaged 3.7%. Its highest 20-minute average was 12.4%, and Beszel stored a shorter CPU peak of 58.2% in the interval ending at 18:30 SAST. Host memory averaged 2.35 GiB, with a stored peak of 3.05 GiB against 6.98 GiB total. Container memory totaled 1.59 GiB on average and 1.85 GiB in the highest 20-minute bucket.
- qBittorrent had the highest recorded container traffic, averaging 1.31 MB/s across its 57 recorded buckets and reaching 8.67 MB/s in its busiest bucket. Jellyfin was the largest memory user and reached 668 MiB in the separate one-minute data for the hour ending 09:10 SAST. The 20-minute container records smooth short spikes.
- Beszel's WD counters increased by about 31 GiB read and 60 GiB written between the first and last stored bucket timestamps, a span of 23 hours 40 minutes. Independently, sysstat's 24-hour window ending 09:03 SAST showed 2.8% average WD utilization and a 31.9% peak at 21:20. The earlier 95.4% spike fell outside both 24-hour windows. The database does not attribute the WD traffic to a particular service.

## Maintenance and recovery

- The last collector R2, Home Assistant R2 and WD backups succeeded at 06:02, 06:15 and 07:01 SAST respectively. C2, the independent heartbeat, AdGuard DNS monitoring and the NVMe probe showed successful recent runs. The existing WD backup covers Home Assistant and the collector. No scheduled backup or restore evidence was found in the inspected runbooks for Jellyfin, the four `media-arr` apps, Prowlarr or Seerr. Their configuration directories together occupy about 1 GiB on the SSD, excluding Jellyfin cache.
- `home-server-maintenance-preflight.service` was the only failed unit. It last ran on 9 November and refused maintenance because the new Home Assistant verification marker had not been written. The marker now exists with today's backup completion time and is readable by the monitoring service account. This audit did not rerun the full preflight or test a reboot.
- Daily unattended upgrades are enabled, automatic reboot is disabled, and there was no reboot-required marker. Weekly image review is enabled for 15 November at 07:00 SAST. Its inventory contains only Home Assistant, the sole running service configured with a mutable image tag. The other 12 are digest-pinned. The product map still describes parts of the network and maintenance rollout as pending that are now live.
- Jellyfin's Compose configuration uses `create_host_path: false` for its media binds. A directory existence check cannot verify the expected filesystem is mounted. Adopt the same mount-aware ownership pattern as `media-arr` after checking the existing Docker boot ordering and testing the missing-drive case. Keep the current read-only mounts, Intel render mapping, state paths and Tailscale route during this change.
- The live `home_server_network` firewall has two additional non-loopback DNS drop rules compared with the workspace copy. Reconcile the deployed rules into the versioned baseline before using the workspace copy for a redeploy.

## Proposed change order

1. **Prove recovery and startup.** Rerun maintenance preflight after a verified backup. Add app-consistent backup and isolated restore coverage for the media app configurations. Define which WD media and sidecars warrant a separate recovery copy. Stage a mount-aware Jellyfin service and test missing-drive and normal startup before a supervised reboot.
2. **Clean up the media Compose projects first.** Set bounded log rotation for `media-arr` and add validated probes. Commit sanitized deployment manifests and systemd units. Recreate one project at a time with the same image digests, state paths and network aliases. Check application readiness, Jellyfin playback, and the Sonarr/Radarr/Prowlarr/Seerr connections. Keep the prior manifests and record the rollback commands.
3. **Complete monitoring and naming during planned recreates.** Add Home Assistant readiness, verify AdGuard and Caddy from their real client paths, and track Beszel agent freshness. Update scripts that use literal container names before changing those names. Expand the existing image review inventory by approved upstream channel and pin Home Assistant on its next reviewed rollout.
4. **Tune only against a measured workload.** Use a normal playback session and concurrent disk activity to determine whether scheduling imports or scans would help. Compare Wi-Fi and wired throughput if a remote or LAN playback problem persists after checking disk and transcode behavior.

Related records: [Product map](home-server-product-map.md), [controlled maintenance](../ops/home-server/maintenance/README.md), [Jellyfin deployment](../ops/home-server/jellyfin.md), [media stack](../ops/home-server/media-arr/README.md), [LAN services](../ops/home-server/network/README.md) and [WD backup scope](../ops/home-server/wd-backup/README.md).

## Deployment record

11 November 2026. The maintenance preflight passed before and after rollout. The 13 running containers use Compose-generated names and digest-pinned images and all reported healthy. No systemd units were failed. The staged changes preserved the media network and service aliases, existing state paths, application images, and Tailscale routes.

| Component | Verification | Rollback directory on the Lenovo |
| --- | --- | --- |
| `media-arr` | Four healthy HTTP probes and `json-file` logging at `10m` × 3. Sonarr reached Prowlarr and Seerr on `media-arr_default`, and Prowlarr reached Sonarr and Radarr. | `/var/backups/media-arr-maintenance.GEo1zV4q` |
| Jellyfin | Enabled and active systemd owner. The mount guard passed with the correct WD and rejected an absent mount and a substitute filesystem in a private namespace. LAN and loopback health requests from the host and Tailscale health from the Mac returned 200. | `/var/backups/jellyfin-maintenance.peGpaGVQ` |
| Home Assistant | Generated name, same digest, existing capability restrictions and working readiness check. The updated Compose-aware backup stopped and restarted the app, verified the R2 round trip and wrote a new marker at 09:33 SAST. | `/var/backups/homeassistant-maintenance.UW8h8lTI` |
| AdGuard Home and Caddy | Both healthy. Caddy listens on the same LAN HTTPS address plus a loopback-only readiness endpoint. The existing external DNS check passed. The versioned firewall now matches the live DNS drop rules. A LAN client was unavailable for a live HTTPS check. | `/var/backups/home-server-network-maintenance.UNv9nJ0Z` |
| Beszel | Both containers healthy, with new system and container samples received after recreation. The enabled freshness timer passed against the live read-only database. | `/var/backups/beszel-maintenance.HegTkVFN` |
| Weekly image review | Twelve upstream candidates resolve and match the intended registry/platform. Home Assistant and Bazarr have newer candidates for review. Tapo keeps its separate GHCR release workflow. | `/var/backups/home-server-image-review-maintenance.WjM0IcK2` |

The [media recovery helper](../ops/home-server/media-backup/README.md) created four encrypted archives on the Lenovo. The copies on the owner's Mac passed SHA-256 verification and were extracted into private temporary directories. SQLite integrity passed for two Prowlarr databases, one Seerr database, five media-stack databases and one Jellyfin database. All four recovered Compose files validated. The restore checks did not start the recovered apps. The same runbook defines separate recovery coverage for originals and custom WD sidecars.

The new encrypted AdGuard and Caddy recovery point was copied to the Mac and verified in isolation. The restored AdGuard and Caddy configurations validated, and both Caddy certificate chains verified against the restored CA for their respective names.

The performance check used the licensed Big Buck Bunny fixture at playback pace. A 15-second direct stream-copy pass completed at 1.03×, with WD utilization averaging 3.9% and reaching 55.2% in one one-second sample. A 15-second Intel VA-API H.264 encode then completed at 1.01×. The second pass could reuse cached reads. These tests verify the local media and GPU path at playback pace.

The owner also played a video over Tailscale. From 09:48 to 09:49 SAST, Jellyfin sent 44.31 MB in 60.9 seconds, with a peak five-second rate of 18.39 Mb/s. Host CPU averaged 19.6% and peaked at 22.3%. WD utilization ranged from 43.7% to 68.7%. Jellyfin's FFmpeg process copied the video stream and encoded audio with `libfdk_aac`. No active import was observed during the measurement. No performance tuning was applied. There was no reboot-required marker, so the controlled reboot remains for a future maintenance window.
