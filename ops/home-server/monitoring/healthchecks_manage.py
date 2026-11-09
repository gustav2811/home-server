#!/usr/bin/env python3
"""Manage Healthchecks checks with sanitized output and a root-only API key."""
from __future__ import annotations

import argparse
from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import re
import sys
import uuid
from typing import Any, Callable

API_KEY_FILE = Path('/etc/home-server-monitoring/healthchecks-management-api-key')
HOST = 'healthchecks.io'
MAX_RESPONSE = 1024 * 1024
SLUG = re.compile(r'[a-z0-9_-]{1,100}\Z')


class ManagementError(Exception):
    pass


def request(api_key: str, method: str, path: str, body: dict[str, Any] | None = None,
            connection_factory: Callable[..., Any] = http.client.HTTPSConnection) -> Any:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,512}', api_key):
        raise ManagementError('management_credential_invalid')
    connection = None
    try:
        connection = connection_factory(HOST, timeout=10)
        payload = json.dumps(body).encode() if body is not None else None
        connection.request(method, path, body=payload, headers={
            'X-Api-Key': api_key, 'Content-Type': 'application/json', 'Accept': 'application/json', 'Connection': 'close'})
        response = connection.getresponse()
        data = response.read(MAX_RESPONSE + 1)
        if response.status not in (200, 201) or len(data) > MAX_RESPONSE:
            raise ManagementError('management_request_rejected')
        return json.loads(data)
    except ManagementError:
        raise
    except Exception as exc:
        raise ManagementError('management_request_failed') from exc
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def checks(api_key: str) -> list[dict[str, Any]]:
    value = request(api_key, 'GET', '/api/v3/checks/')
    if not isinstance(value, dict) or not isinstance(value.get('checks'), list) or any(not isinstance(x, dict) for x in value['checks']):
        raise ManagementError('management_response_invalid')
    return value['checks']


def sanitized_check(check: dict[str, Any]) -> dict[str, Any]:
    slug = check.get('slug')
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ManagementError('management_slug_invalid')
    status = check.get('status')
    if status not in {'new', 'up', 'grace', 'down', 'paused'}:
        raise ManagementError('management_response_invalid')
    result: dict[str, Any] = {'slug': slug, 'status': status}
    last_ping = check.get('last_ping')
    if last_ping is not None:
        try:
            if not isinstance(last_ping, str) or len(last_ping) > 64:
                raise ValueError
            stamp = datetime.fromisoformat(last_ping.replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                raise ValueError
            result['last_ping'] = stamp.isoformat()
        except ValueError as exc:
            raise ManagementError('management_response_invalid') from exc
    for key in ('timeout', 'grace', 'n_pings'):
        value = check.get(key)
        if value is not None:
            if type(value) is not int or value < 0:
                raise ManagementError('management_response_invalid')
            result[key] = value
    return result


def ensure(api_key: str, slug: str, period: int, grace: int, notification_kinds: list[str], replace_notifications: bool = False) -> dict[str, Any]:
    if not SLUG.fullmatch(slug) or not 60 <= period <= 31536000 or not 60 <= grace <= 31536000:
        raise ManagementError('management_configuration_invalid')
    if not notification_kinds or len(set(notification_kinds)) != len(notification_kinds) or any(k not in {'ntfy', 'email'} for k in notification_kinds):
        raise ManagementError('management_configuration_invalid')
    existing = [c for c in checks(api_key) if c.get('slug') == slug]
    if len(existing) > 1:
        raise ManagementError('management_slug_ambiguous')
    channels = request(api_key, 'GET', '/api/v3/channels/')
    if not isinstance(channels, dict) or not isinstance(channels.get('channels'), list):
        raise ManagementError('management_response_invalid')
    ids = []
    for kind in notification_kinds:
        matches = [c for c in channels['channels'] if isinstance(c, dict) and c.get('kind') == kind]
        if len(matches) != 1:
            raise ManagementError('management_integration_ambiguous')
        try:
            ids.append(str(uuid.UUID(matches[0]['id'])))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ManagementError('management_response_invalid') from exc
    payload = {'name': slug, 'slug': slug, 'timeout': period, 'grace': grace}
    if existing and not replace_notifications:
        current = existing[0].get('channels')
        if not isinstance(current, str) or not set(ids).issubset(set(current.split(','))):
            raise ManagementError('management_notification_change_requires_explicit_replace')
    else:
        payload['channels'] = ','.join(ids)
    if existing:
        try:
            check_id = str(uuid.UUID(existing[0]['uuid']))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ManagementError('management_response_invalid') from exc
        path = '/api/v3/checks/' + check_id
    else:
        path = '/api/v3/checks/'
    result = request(api_key, 'POST', path, payload)
    if not isinstance(result, dict) or result.get('slug') != slug or result.get('timeout') != period or result.get('grace') != grace:
        raise ManagementError('management_response_invalid')
    if 'channels' in payload:
        current = result.get('channels')
        if not isinstance(current, str) or set(current.split(',')) != set(ids):
            raise ManagementError('management_notification_verification_failed')
    return sanitized_check(result)


def verify_migration(key: str, old_urls: dict[str, str], project_checks: list[dict[str, Any]]) -> None:
    slugs = ('home-server-heartbeat', 'home-server-applications', 'home-server-data-freshness',
             'home-server-backups', 'home-server-storage', 'home-server-maintenance')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,512}', key) or set(old_urls) != set(slugs):
        raise ManagementError('migration_credentials_invalid')
    for slug in slugs:
        if old_urls[slug] != f'https://hc-ping.com/{key}/{slug}' or sum(c.get('slug') == slug for c in project_checks) != 1:
            raise ManagementError('migration_check_mismatch')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('list')
    sub.add_parser('verify-migration')
    create = sub.add_parser('ensure')
    create.add_argument('slug')
    create.add_argument('--period', type=int, required=True, help='period in seconds')
    create.add_argument('--grace', type=int, required=True, help='grace in seconds')
    create.add_argument('--notify', choices=('ntfy', 'email'), action='append', required=True)
    create.add_argument('--replace-notifications', action='store_true')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise ManagementError('management_root_required')
        key = API_KEY_FILE.read_text(encoding='ascii').rstrip('\n')
        if args.action == 'list':
            result = [sanitized_check(c) for c in checks(key)]
        elif args.action == 'verify-migration':
            base = Path('/etc/home-server-monitoring')
            ping_path = base / 'healthchecks-ping-key'
            for path in (API_KEY_FILE, ping_path):
                meta = path.lstat()
                if not path.is_file() or path.is_symlink() or meta.st_uid != 0 or meta.st_mode & 0o777 != 0o600:
                    raise ManagementError('migration_credential_permissions_invalid')
            ping_key = ping_path.read_text(encoding='ascii').rstrip('\n')
            slugs = ('home-server-heartbeat', 'home-server-applications', 'home-server-data-freshness', 'home-server-backups', 'home-server-storage', 'home-server-maintenance')
            old_urls = {slug: (base / ('healthchecks-' + slug.removeprefix('home-server-') + '-url')).read_text(encoding='ascii').rstrip('\n') for slug in slugs}
            verify_migration(ping_key, old_urls, checks(key))
            result = {'migration': 'verified'}
        else:
            result = ensure(key, args.slug, args.period, args.grace, args.notify, args.replace_notifications)
        print(json.dumps(result, separators=(',', ':')))
        return 0
    except (ManagementError, OSError, UnicodeError) as exc:
        print(str(exc) if isinstance(exc, ManagementError) else 'management_credential_unavailable', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
