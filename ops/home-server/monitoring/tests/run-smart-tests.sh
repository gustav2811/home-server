#!/usr/bin/env bash
set -euo pipefail
: "${BESZEL_TEST_BUSYBOX:?provide an x86-64 statically linked Linux BusyBox binary}"
test -f "$BESZEL_TEST_BUSYBOX" && test -x "$BESZEL_TEST_BUSYBOX"
export RUN_BESZEL_AGENT_INTEGRATION=1 RUN_SMART_AGENT_INTEGRATION=1 RUN_SMART_ADAPTER_INTEGRATION=1
exec bash "$(dirname "$0")/run-tests.sh"
