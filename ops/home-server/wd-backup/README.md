# WD local service backup

**Deployed 2026-11-07.** The WD backup timer is enabled for 07:00 SAST
(up to five minutes randomized delay), and the freshness check for 10:00. The
existing R2 jobs remain the authoritative off-site jobs. Two collector recovery
points and one Home Assistant recovery point were created successfully. One
collector archive and the Home Assistant archive were decrypted on the owner's
Mac; their SQLite databases passed integrity checks. A collector snapshot was
also restored to a fresh SQLite file and its identity matched. The Home
Assistant database was initially checked in isolation. On 2026-11-09 the WD
recovery point `homeassistant-20261109T041649Z.tar.gz.age` was decrypted on the
owner's Mac into a private temporary directory. Using Home Assistant 2026.10.4,
`check_config` passed and a disposable restored instance, attached to Docker
`--network none`, reached its loopback API with HTTP 401. The temporary
instance and restored files were removed; the live Home Assistant instance was
not changed. This verifies application startup from that recovery point, not a
replacement-host recovery. Earlier restore evidence is documented in
`docs/home-server-recovery.md`.

**External alerting:** the WD freshness service uses its own Healthchecks.io
check `home-server-wd-backup`, scheduled for 10:00 SAST with a one-hour grace
period and the owner's ntfy integration. On 2026-11-07 a deliberate failure
ping and recovery ping both received successful responses, and the owner
confirmed that both ntfy notifications arrived. This check is independent of
the separate host heartbeat. The original home-server Sentry cron monitors
remain disabled and are not used for this WD check. On 2026-11-09 the scheduled
WD backup job succeeded at 07:03 SAST, but the 10:00 freshness monitor exited
before sending its ping. The unit provides a full URL through
`HEALTHCHECKS_HEARTBEAT_URL_FILE`; the deployed shared loader instead looks for
`HEALTHCHECKS_PING_KEY_FILE`, which is not set for this service. The latest
monitor run therefore did not verify backup freshness externally. The mismatch
followed deployment of shared loader commit `b71e13c` at 09:16 SAST; the WD unit
still used its 7 November credential-file interface. On 2026-11-09 the helper
and WD monitor caller were fixed and deployed. The monitor ran successfully at
11:23 SAST, Healthchecks accepted the heartbeat, and the owner confirmed receipt
of the UP notification. The pre-fix files are preserved in the root-only
rollback directory `/var/backups/home-server-wd-monitor-sync.h99qLV`. Never
expose the private URL while diagnosing this check.

The intended daily job keeps an encrypted copy of the latest successful Home
Assistant archive and creates a separate online SQLite snapshot of the collector
using its deployed `backup.py`. The archive includes collector configuration
and release metadata, so the WD destination is root-only mode 0700 and files
are mode 0600. The WD UUID is checked before writes and retention. A missing,
shadowed, wrong, read-only or full drive must fail the job without changing
the R2 diagnostics or live collector. Fourteen matching recovery points are
retained per service; points require a valid SHA-256 sidecar before
they are counted for retention. Unrecognised and incomplete files are not
pruned. All recovery points are on one WD and do not protect WD media against
drive failure.

Current preparation checks:

```sh
python3 -m unittest discover -s ops/home-server/wd-backup -p 'test_*.py' -v
docker run --rm --network none --platform linux/amd64 --user 0 \
  -v "$PWD/ops/home-server/wd-backup:/test:ro" --entrypoint /bin/bash \
  home-collector:sentry-20261022 /test/test_integration.sh
docker run --rm --network none --platform linux/amd64 --user 0 \
  -v "$PWD/ops/home-server/wd-backup:/test:ro" --entrypoint /bin/bash \
  home-collector:sentry-20261022 /test/test_deployment.sh
```

The container test uses synthetic data, an isolated network and mocks; it does
not validate the real host, real encryption, crash recovery, or alert delivery.
Never deploy that local collector image: it is a disposable test environment
only, not a collector release.

The freshness monitor depends on the existing C2
`/opt/home-server-monitoring/home_server_monitor.py` and its Python environment;
the source is tracked on `origin/master` under `ops/home-server/monitoring`.
The monitor reads a root-owned persistent status on the SSD because systemd can
unload the oneshot unit and discard its timestamps. Its private Healthchecks
URL is supplied through the root-only systemd credential file
`/etc/home-server-monitoring/healthchecks-wd-backup-url`; never print or commit
that URL. Prior files are retained for rollback in
`/var/lib/home-server-wd-healthchecks-release.oGMy5qTW`.

For a future first installation: independently review the final scripts, verify the staged
`prepare-deployment.sh` hash separately against reviewed source and stage the
manifest and all seven files it names. The first-install-only preparation
script verifies its pinned manifest, WD UUID, empty destination, and monitoring
API, sets `household/backups` to root:root 0700, installs the scripts and units,
and rolls back on preparation errors. It does not enable timers or run backups.
Run one manual job, verify both encrypted outputs, and test
their decryption and restore on the Mac using the existing private age identity
without printing or copying the key or extracted secrets. Restore the collector
into a new isolated SQLite file, check integrity and identity without starting a
second collector; exercise Home Assistant restoration in isolation as described
in `docs/home-server-recovery.md`. The WD check must not overwrite the
collector's R2 diagnostic. The 2026-11-09 mount-namespace failure simulation
passed, but physical unplug/reconnect and reboot tests remain outstanding.
