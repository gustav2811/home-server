# WD local service backup — preparation

**Not deployed.** This directory is a draft, not an active backup or alert.
The existing R2 jobs remain the authoritative off-site jobs.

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
The prepared monitor uses a separate Sentry cron slug and must be checked for
actual issue creation and delivery. Its 10:00 check follows the proposed 07:00
backup. No new monitor or timer has been installed.

Before installation: independently review the final scripts, verify the staged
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
in `docs/home-server-recovery.md`. Only then enable the timer. A separate WD
backup freshness monitor is prepared as a separate daily Sentry cron check;
it needs isolated tests and end-to-end delivery verification before it can be
relied on. It must not overwrite the collector's R2 diagnostic.
