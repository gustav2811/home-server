#!/usr/bin/env bash
# Run as root on the Lenovo, after the documented tests and review.
set -euo pipefail
stage=${1:?provide the staged, verified source directory}
project=/opt/home-server-monitoring
envfile=/etc/home-server-monitoring/monitoring.env
agent_container() {
  docker compose -p home-server-monitoring -f "$project/compose.yaml" --env-file "$envfile" ps -q beszel-agent
}
baseline=3b7d544e65911b75b82940593d46a63385f936cf5dcbc9e62b61f9149f293e85
manifest_hash=712785fe273df6972a76512f9d1c123f5dfdcb65018cee8c0b3fb91a1bada61f
test "$(id -u)" = 0
test "$(sha256sum "$stage/beszel-smart-sha256sums.txt" | cut -d' ' -f1)" = "$manifest_hash"
(cd "$stage" && sha256sum -c beszel-smart-sha256sums.txt)
test "$(sha256sum "$project/compose.yaml" | cut -d' ' -f1)" = "$baseline"
test "$(findmnt -n -o UUID -M /srv/home-storage)" = 237acf70-f474-4a5e-af5e-da1e7bf9fed6
test -f "$envfile" && test -x /usr/bin/busybox
test ! -e /var/lib/home-server-monitoring/beszel-smart
for f in beszel-smartctl beszel_smart_snapshot.py; do test ! -e "$project/$f"; done
for kind in nvme wd; do
  for type in service timer; do test ! -e "/etc/systemd/system/home-server-beszel-smart-$kind.$type"; done
done
umask 077
release=$(mktemp -d /var/lib/home-server-monitoring/beszel-smart-release.XXXXXXXX)
cp -a "$project/compose.yaml" "$release/compose.yaml"
cp -a /etc/tmpfiles.d/home-server-monitoring.conf "$release/home-server-monitoring.conf"
compose_changed=0
rollback() {
  status=$?
  if (( status != 0 )); then
    echo 'SMART deployment failed; restoring the previous Beszel agent configuration' >&2
    restored=1
    systemctl disable --now home-server-beszel-smart-nvme.timer home-server-beszel-smart-wd.timer >/dev/null 2>&1 || true
    systemctl stop home-server-beszel-smart-nvme.service home-server-beszel-smart-wd.service >/dev/null 2>&1 || true
    cp -a "$release/home-server-monitoring.conf" /etc/tmpfiles.d/home-server-monitoring.conf
    if (( compose_changed )); then
      cp -a "$release/compose.yaml" "$project/compose.yaml"
      docker compose -p home-server-monitoring -f "$project/compose.yaml" --env-file "$envfile" up -d --no-deps beszel-agent || restored=0
      agent_id=$(agent_container || true)
      if [ -z "$agent_id" ] || [ "$(docker inspect -f '{{.State.Running}}' "$agent_id" 2>/dev/null || true)" != true ]; then
        restored=0
      fi
    fi
    if (( restored )); then
      rm -f "$project/beszel-smartctl" "$project/beszel_smart_snapshot.py"
      for kind in nvme wd; do
        for type in service timer; do rm -f "/etc/systemd/system/home-server-beszel-smart-$kind.$type"; done
      done
      rm -f /var/lib/home-server-monitoring/beszel-smart/nvme.json /var/lib/home-server-monitoring/beszel-smart/wd.json
      rmdir /var/lib/home-server-monitoring/beszel-smart 2>/dev/null || true
    else
      echo 'Agent rollback failed; preserving bridge files for recovery' >&2
    fi
    systemctl daemon-reload || true
  fi
  exit "$status"
}
trap rollback EXIT
install -o root -g root -m 0755 "$stage/beszel-smartctl" "$project/beszel-smartctl"
install -o root -g root -m 0644 "$stage/beszel_smart_snapshot.py" "$project/beszel_smart_snapshot.py"
install -o root -g root -m 0644 "$stage/home-server-monitoring.conf" /etc/tmpfiles.d/home-server-monitoring.conf
install -d -o root -g home-server-monitoring -m 0750 /var/lib/home-server-monitoring/beszel-smart
for kind in nvme wd; do
  for type in service timer; do
    f="home-server-beszel-smart-$kind.$type"
    install -o root -g root -m 0644 "$stage/$f" "/etc/systemd/system/$f"
  done
done
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/home-server-beszel-smart-{nvme,wd}.{service,timer}
systemctl start home-server-beszel-smart-nvme.service
systemctl start home-server-beszel-smart-wd.service
python3 - <<'PY'
import json, os, time
base='/var/lib/home-server-monitoring/beszel-smart'
for name in ('nvme', 'wd'):
 p=f'{base}/{name}.json'
 with open(p,encoding='utf-8') as f: d=json.load(f)
 assert time.time()-os.stat(p).st_mtime < 60
 assert isinstance(d.get('smart_status',{}).get('passed'),bool)
print('Both restricted probes produced fresh, valid snapshots')
PY
systemctl enable --now home-server-beszel-smart-nvme.timer home-server-beszel-smart-wd.timer
test "$(sha256sum "$project/compose.yaml" | cut -d' ' -f1)" = "$baseline"
install -o root -g root -m 0644 "$stage/compose.yaml" "$project/compose.yaml"
compose_changed=1
docker compose -p home-server-monitoring -f "$project/compose.yaml" --env-file "$envfile" config --quiet
docker compose -p home-server-monitoring -f "$project/compose.yaml" --env-file "$envfile" up -d --no-deps beszel-agent
agent_id=$(agent_container)
test -n "$agent_id"
test "$(docker inspect -f '{{.State.Running}}' "$agent_id")" = true
printf 'Beszel agent recreated with read-only SMART snapshots; backup: %s\n' "$release"
trap - EXIT
