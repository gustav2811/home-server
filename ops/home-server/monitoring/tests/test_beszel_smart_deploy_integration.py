"""Exercise deploy and rollback in disposable containers with mocked host services."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r'''set -euo pipefail
mkdir -p /mock /opt/home-server-monitoring /etc/home-server-monitoring /etc/tmpfiles.d /etc/systemd/system /var/lib/home-server-monitoring
cp /stage/original-compose.yaml /opt/home-server-monitoring/compose.yaml
printf 'original tmpfiles\n' >/etc/tmpfiles.d/home-server-monitoring.conf
touch /etc/home-server-monitoring/monitoring.env
cp /bin/true /usr/bin/busybox
getent group home-server-monitoring >/dev/null || groupadd home-server-monitoring
cat >/mock/findmnt <<'EOF'
#!/bin/sh
echo 237acf70-f474-4a5e-af5e-da1e7bf9fed6
EOF
cat >/mock/systemctl <<'EOF'
#!/bin/sh
if [ "$1" = start ]; then
 case "$2" in
  home-server-beszel-smart-nvme.service) n=nvme;;
  home-server-beszel-smart-wd.service) n=wd;;
  *) n=;;
 esac
 if [ -n "$n" ]; then printf '{"smart_status":{"passed":true}}\n' > "/var/lib/home-server-monitoring/beszel-smart/$n.json"; fi
fi
exit 0
EOF
cat >/mock/systemd-analyze <<'EOF'
#!/bin/sh
exit 0
EOF
cat >/mock/python3 <<'EOF'
#!/bin/sh
test -s /var/lib/home-server-monitoring/beszel-smart/nvme.json && test -s /var/lib/home-server-monitoring/beszel-smart/wd.json
EOF
cat >/mock/docker <<'EOF'
#!/bin/sh
if [ "$1" = inspect ]; then [ "${FAIL_NEW:-0}" = 2 ] && echo false || echo true; exit 0; fi
if [ "${FAIL_NEW:-0}" != 0 ] && printf '%s\n' "$*" | grep -q 'up -d' && grep -q 'SMART_INTERVAL' /opt/home-server-monitoring/compose.yaml; then exit 1; fi
exit 0
EOF
chmod +x /mock/*
export PATH=/mock:$PATH
if bash /stage/deploy-beszel-smart.sh /stage; then result=0; else result=$?; fi
if [ "${FAIL_NEW:-0}" = 1 ] || [ "${FAIL_NEW:-0}" = 2 ]; then
 test "$result" -ne 0
 cmp /stage/original-compose.yaml /opt/home-server-monitoring/compose.yaml
 grep -q '^original tmpfiles$' /etc/tmpfiles.d/home-server-monitoring.conf
 if [ "${FAIL_NEW:-0}" = 1 ]; then
  test ! -e /opt/home-server-monitoring/beszel-smartctl
  test ! -e /opt/home-server-monitoring/beszel_smart_snapshot.py
  test ! -e /etc/systemd/system/home-server-beszel-smart-nvme.service
  test ! -e /etc/systemd/system/home-server-beszel-smart-wd.timer
  test ! -e /var/lib/home-server-monitoring/beszel-smart
  echo 'Rollback restored baseline and removed new files'
 else
  test -e /opt/home-server-monitoring/beszel-smartctl
  test -e /etc/systemd/system/home-server-beszel-smart-nvme.service
  test -e /var/lib/home-server-monitoring/beszel-smart
  echo 'Rollback preserved bridge files because agent was not running'
 fi
else
 test "$result" -eq 0
 grep -q 'SMART_INTERVAL' /opt/home-server-monitoring/compose.yaml
 test -x /opt/home-server-monitoring/beszel-smartctl
 test -s /var/lib/home-server-monitoring/beszel-smart/nvme.json
 test -s /var/lib/home-server-monitoring/beszel-smart/wd.json
 echo 'Deploy installed both probes and the intended agent config'
fi
'''


@unittest.skipUnless(os.environ.get('RUN_SMART_ADAPTER_INTEGRATION') == '1', 'opt-in Docker integration')
class DeploymentIntegrationTests(unittest.TestCase):
    def test_deploy_and_failure_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix='beszel-smart-deploy-test-') as d:
            dest = Path(d)
            paths = [ROOT / 'compose.yaml', ROOT / 'beszel-smartctl', ROOT / 'beszel_smart_snapshot.py',
                     ROOT / 'beszel-smart-sha256sums.txt', ROOT / 'deploy-beszel-smart.sh',
                     ROOT / 'tmpfiles.d/home-server-monitoring.conf', *sorted((ROOT / 'systemd').glob('home-server-beszel-smart-*'))]
            for source in paths: shutil.copy2(source, dest / source.name)
            baseline = subprocess.run(['git', 'show', 'origin/master:ops/home-server/monitoring/compose.yaml'],
                                      cwd=ROOT, capture_output=True, text=True, check=True)
            (dest / 'original-compose.yaml').write_text(baseline.stdout)
            for failure in ('0', '1', '2'):
                result = subprocess.run(['docker', 'run', '--rm', '-i', '--network=none',
                                         '--mount', f'type=bind,src={dest},dst=/stage,readonly',
                                         '--env', f'FAIL_NEW={failure}', '--entrypoint', 'bash', 'postgres:16', '-s'],
                                        input=HARNESS, capture_output=True, text=True, timeout=45, check=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn({'0': 'Deploy installed', '1': 'Rollback restored', '2': 'Rollback preserved'}[failure], result.stdout)
