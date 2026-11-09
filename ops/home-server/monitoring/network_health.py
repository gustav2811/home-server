#!/usr/bin/env python3
"""Probe the home-server AdGuard DNS path and report a sanitized heartbeat."""
from __future__ import annotations

import ipaddress
import subprocess
import sys
from typing import Callable

import home_server_monitor as monitor

RESOLVER = "192.168.10.78"
LAN_ADDRESS = "192.168.10.78"
BLOCKED_NAME = "home-server-network-probe.invalid"
MONITOR_SLUG = "home-server-network"


def dns_answers(name: str, tcp: bool, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> set[str]:
    command = ["/usr/bin/dig", f"@{RESOLVER}", "-p", "53", "+time=2", "+tries=1", "+short"]
    if tcp:
        command.append("+tcp")
    command.extend((name, "A"))
    try:
        result = runner(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode != 0:
        return set()
    answers = set()
    for line in result.stdout.splitlines():
        try:
            address = ipaddress.ip_address(line.strip())
        except ValueError:
            continue
        if address.version == 4:
            answers.add(str(address))
    return answers


def probe_dns(runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> list[str]:
    failures = []
    if not dns_answers("example.com", tcp=False, runner=runner):
        failures.append("dns_udp_upstream_failed")
    if not dns_answers("example.com", tcp=True, runner=runner):
        failures.append("dns_tcp_upstream_failed")
    if dns_answers(BLOCKED_NAME, tcp=False, runner=runner) != {"0.0.0.0"}:
        failures.append("dns_block_filter_failed")
    for name in ("ha.home.arpa", "beszel.home.arpa"):
        if dns_answers(name, tcp=False, runner=runner) != {LAN_ADDRESS}:
            failures.append("dns_local_rewrite_failed")
    return failures


def main() -> int:
    failures = probe_dns()
    try:
        url = monitor.load_healthchecks_url(MONITOR_SLUG)
        monitor.send_healthchecks_heartbeat(url, failure_codes=failures if failures else None)
    except monitor.CheckFailure as exc:
        print(f"{MONITOR_SLUG}: {exc.code}", file=sys.stderr)
        return 1
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
