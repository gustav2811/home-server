#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
root=$(mktemp -d /tmp/media-backup-test.XXXXXX)
trap 'rm -rf -- "$root"' EXIT
mkdir -p "$root/opt/prowlarr" "$root/var/lib/prowlarr" "$root/bin" "$root/backup" "$root/run/lock"
printf 'services:\n  prowlarr:\n    image: test\n' > "$root/opt/prowlarr/compose.yaml"
printf 'SQLite format 3\000' > "$root/var/lib/prowlarr/test.sqlite3"
printf '#!/usr/bin/env bash\nset -Eeuo pipefail\nif [[ " $* " == *" config --services "* ]]; then printf "prowlarr\\n"; elif [[ " $* " == *" ps "* ]]; then printf "prowlarr\\n"; elif [[ " $* " == *" stop "* ]]; then printf "stop\\n" >> "$TEST_LOG"; [[ "${FAIL_STOP:-0}" != 1 ]]; elif [[ " $* " == *" start "* ]]; then printf "start\\n" >> "$TEST_LOG"; fi\n' > "$root/bin/docker"
printf '#!/usr/bin/env bash\nset -Eeuo pipefail\nout=\nwhile (($#)); do [[ $1 == -o ]] && { out=$2; shift 2; continue; }; shift; done\ncat > "$out"\n' > "$root/bin/age"
printf '#!/usr/bin/env bash\nset -Eeuo pipefail\nif [[ $1 == is-active ]]; then exit 1; fi\n' > "$root/bin/systemctl"
printf '#!/usr/bin/env bash\nexit 0\n' > "$root/bin/flock"
chmod 0755 "$root/bin"/*
test_script="$root/backup.sh"
sed -e "s#/opt/prowlarr#$root/opt/prowlarr#g" \
    -e "s#/var/lib/prowlarr#$root/var/lib/prowlarr#g" \
    -e "s#/var/backups/home-server-media#$root/backup#g" \
    -e "s#/run/lock/home-server-media-backup.lock#$root/run/lock/backup.lock#g" \
    -e 's/-o root -g root/-o "$(id -un)" -g "$(id -gn)"/g' \
    -e "s#/usr/bin/age#$root/bin/age#g" -e "s#/usr/bin/docker#$root/bin/docker#g" \
    -e "s#/usr/bin/flock#$root/bin/flock#g" \
    -e 's#/usr/bin/date#date#g' \
    -e 's/mv -T/mv/g' \
    -e "s#/usr/bin/systemctl#$root/bin/systemctl#g" ops/home-server/media-backup/backup.sh > "$test_script"
chmod 0755 "$test_script"
export TEST_LOG="$root/log"
"$test_script" prowlarr age1test
grep -Fxq start "$TEST_LOG"
test -s "$root/backup"/*.tar.gz.age
: > "$TEST_LOG"
if FAIL_STOP=1 "$test_script" prowlarr age1test; then exit 1; fi
grep -Fxq start "$TEST_LOG"
printf 'backup mock tests passed\n'
