# Beszel SMART snapshot bridge

Status: **deployed and verified on 2026-11-07**. The original C1 deployment
deliberately disabled SMART in its unprivileged, host-networked Beszel agent.
Directly exposing disks and `CAP_SYS_ADMIN`/`CAP_SYS_RAWIO` to that general
agent would change the reviewed isolation boundary. This feature instead uses
two separate, read-only host probes and an unprivileged snapshot adapter.

The native Hub database recorded both the Samsung NVMe SSD and the 4 TB WD
drive with SMART status `PASSED` after deployment. Both refresh timers were
active, and the agent had no added capabilities or device mappings. The
previous configuration is preserved in the root-only release directory
`/var/lib/home-server-monitoring/beszel-smart-release.A9z8tsjX`. The separate
browser session required sign-in, so the rendered page was not verified.

## Design and limitations

- Two root oneshot systemd services run every five minutes. Each has a closed
  device policy, one read-only device allowlist entry, no network access, and
  only its required capability: `CAP_SYS_ADMIN` for `/dev/nvme0` or
  `CAP_SYS_RAWIO` for the WD (read-only on SCSI disks, `block-sd`). The existing C2 NVMe health probe remains
  independent and unchanged.
- The NVMe probe verifies `/dev/nvme0` is the controller backing `/`. The WD
  probe checks that `/srv/home-storage` is mounted with the expected filesystem
  UUID and follows it to whichever `/dev/sdX` holds it, since a USB reset
  renames it (it moved from `sda` to `sdb` in November 2026 and SMART went
  dark until December). A changed UUID or a non-SCSI parent fails closed. The
  WD service is skipped when the mount is absent. Beszel still labels the WD
  `/dev/sda`; that name is only the adapter's label for `wd.json`.
- The WD query uses `smartctl -n standby,3` and does not intentionally wake a
  sleeping drive. Whether this particular USB bridge always honours standby
  without waking has not been independently tested; monitor behavior. Initial
  deployment requires the WD to already be awake: if no fresh WD snapshot is
  available, deployment rolls back rather than waking it or reporting success.
- The probes atomically write real smartctl JSON under a root-owned directory on
  the internal SSD. It includes hardware identifiers; never commit or print
  those files. The agent mounts the snapshots and adapter read-only, plus the
  host's statically linked BusyBox as `/bin/busybox`. It has no raw device
  mappings, added capabilities, Docker socket, or inbound listener.
- The adapter accepts only fixed scan/query arguments and two device names.
  Fresh snapshots are served for at most **15 minutes**. If the WD goes to
  sleep or disappears immediately after a snapshot, Beszel can report that
  snapshot as freshly updated during this grace window. Afterwards the adapter
  refuses it; Beszel retains the prior row with its old update time. An active
  probe failure removes its snapshot. The Hub refresh interval is 10 minutes.
- The native SMART page shows drive health/attributes, not a WD capacity-usage
  chart. This change does not mount WD contents into the agent or configure an
  additional filesystem chart. Alert delivery must be configured and tested
  separately; existing C2/Sentry/Healthchecks work is not replaced.

## Mandatory test gate

Use a local Docker context. The pinned-agent integration needs an x86-64 static
Linux BusyBox binary; obtain the non-secret binary from the Lenovo or a trusted
reproducible build and verify its checksum against the source. Set
`BESZEL_TEST_BUSYBOX` to that local executable, then run:

```bash
BESZEL_TEST_BUSYBOX=/absolute/path/to/static-busybox \
  bash ops/home-server/monitoring/tests/run-smart-tests.sh
```

This enables both the adapter test and the pinned Hub+agent integration test,
including a native SMART refresh and expired-snapshot behavior. It also runs the
ordinary C2 and protected-configuration suite. The ordinary test command alone
does not exercise the full SMART integration.

## Installation and rollback outline

The deployed Compose file is `/opt/home-server-monitoring/compose.yaml`; its
root-only environment stays at `/etc/home-server-monitoring/monitoring.env`.
Never print, replace or commit those credentials. Before modifying it, record
and preserve the current Compose file and confirm other monitoring work is not
concurrently deploying. Keep the Hub, Docker proxy, Tailscale routes, Home
Assistant, collector, C2 timers and WD contents unchanged.

Stage the eight files listed in `beszel-smart-sha256sums.txt` and the manifest
itself, plus `deploy-beszel-smart.sh`, in a private host directory. The
deployment script verifies the pinned manifest hash, verifies each staged
file against it, and checks the deployed C1 Compose hash before installing.
The deployment script itself is not in that manifest: separately verify its
staged SHA-256 against the reviewed source before executing it as root.
Run the staged script with `sudo -n` only after source review and the mandatory
test gate. It keeps the previous files in a new root-only release directory and
restores the prior agent if its activation fails. If restoration itself fails,
it leaves the bridge files in place for recovery rather than deleting them.

Install `beszel_smart_snapshot.py` and executable `beszel-smartctl` under
`/opt/home-server-monitoring`, the two `home-server-beszel-smart-*.service`
and `.timer` files under `/etc/systemd/system`, and the updated tmpfiles entry.
Create `/var/lib/home-server-monitoring/beszel-smart` root-owned mode 0750 with
group `home-server-monitoring`. Verify systemd units, run each probe once and
confirm both snapshots are valid **without printing their contents**, then
enable only the new timers. Update only the reviewed monitoring Compose file
and recreate only `beszel-agent` with `--no-deps`; retain the same image
digest, Hub, network, token, proxy and security options. Verify the native Hub
actually records both devices, fresh updates, no device mappings/capabilities
in the agent, collector/cloud progress, and unchanged other services.

To roll back, restore the preserved Compose file and recreate only
`beszel-agent`, disable only the two new timers, and verify the prior agent,
Hub and collector remain healthy. Preserve all data and credentials. Snapshot
files are not independent backups. A read-only mount of the WD for the agent
is intentionally not part of this change.

WD filesystem capacity was added separately. See [WD usage in Beszel](beszel-wd-usage.md).
