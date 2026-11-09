#!/usr/bin/env python3
"""Privately provision the shared ping key and management API key."""
from __future__ import annotations

import getpass
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

DIRECTORY = Path('/etc/home-server-monitoring')
PING_PATH = DIRECTORY / 'healthchecks-ping-key'
API_PATH = DIRECTORY / 'healthchecks-management-api-key'
KEY = re.compile(r'[A-Za-z0-9_-]{1,512}\Z')


def ping_key_from_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        parts = parsed.path.split('/')
        if (url != url.strip() or parsed.scheme != 'https' or parsed.hostname != 'hc-ping.com'
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.query or parsed.fragment
                or len(parts) != 3 or parts[2] != 'home-server-heartbeat' or not KEY.fullmatch(parts[1])):
            raise ValueError
        return parts[1]
    except ValueError:
        raise ValueError('invalid_heartbeat_slug_url') from None


def main() -> int:
    if os.geteuid() != 0 or not sys.stdin.isatty():
        print('Run with sudo -n from an interactive terminal.')
        return 1
    if any(path.exists() or path.is_symlink() for path in (PING_PATH, API_PATH)):
        print('A destination exists; no files changed.')
        return 1
    try:
        ping_key = ping_key_from_url(getpass.getpass('Paste heartbeat slug URL, then press Enter: '))
        api_key = getpass.getpass('Paste read-write Management API key, then press Enter: ')
        if not KEY.fullmatch(api_key):
            raise ValueError('invalid_management_api_key')
    except (ValueError, EOFError, KeyboardInterrupt) as exc:
        print('\nInvalid input or cancelled; no files changed.')
        return 1
    created: list[Path] = []
    try:
        for path, secret in ((PING_PATH, ping_key), (API_PATH, api_key)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, 'w', encoding='ascii') as file:
                file.write(secret + '\n')
        print('Both credentials saved as root-owned mode 0600 files.')
        return 0
    except (OSError, KeyboardInterrupt):
        for path in created:
            try:
                path.unlink()
            except OSError:
                pass
        print('Credential setup failed; stop and check file presence without reading contents.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
