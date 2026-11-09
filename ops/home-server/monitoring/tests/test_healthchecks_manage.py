from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('healthchecks_manage', ROOT / 'healthchecks_manage.py')
assert spec and spec.loader
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


class ManagementTests(unittest.TestCase):
    def test_request_hides_http_errors_timeouts_and_response_body(self):
        class Response:
            status = 403
            def read(self, limit): return b'secret-from-server'
        class Conn:
            def request(self, *args, **kwargs): pass
            def getresponse(self): return Response()
            def close(self): pass
        for factory in (lambda *a, **k: Conn(), lambda *a, **k: (_ for _ in ()).throw(TimeoutError('key-secret'))):
            with self.assertRaises(manager.ManagementError) as error:
                manager.request('key-secret', 'GET', '/api/v3/checks/', connection_factory=factory)
            self.assertNotIn('secret', str(error.exception))

    def test_create_uses_explicit_timing_notification_and_sanitizes_response(self):
        requests = []
        channel = 'badd3a62-91c6-4cf5-9477-b27fdd203ad9'
        def api(key, method, path, body=None):
            requests.append((method, path, body))
            if path.endswith('/channels/'):
                return {'channels': [{'kind': 'ntfy', 'id': channel, 'name': 'secret-topic'}]}
            if method == 'GET': return {'checks': []}
            return {'slug': body['slug'], 'status': 'new', 'timeout': body['timeout'], 'grace': body['grace'], 'ping_url': 'secret-ping', 'channels': channel}
        with patch.object(manager, 'request', side_effect=api):
            result = manager.ensure('test-key', 'home-server-test', 300, 420, ['ntfy'])
        self.assertEqual(result, {'slug': 'home-server-test', 'status': 'new', 'timeout': 300, 'grace': 420})
        self.assertEqual(requests[-1][2]['channels'], channel)
        self.assertNotIn('secret', str(result))

    def test_duplicate_slugs_and_ambiguous_channels_fail_closed(self):
        with patch.object(manager, 'checks', return_value=[{'slug': 'x'}, {'slug': 'x'}]):
            with self.assertRaises(manager.ManagementError): manager.ensure('k', 'x', 300, 420, ['ntfy'])
        with patch.object(manager, 'checks', return_value=[]), patch.object(manager, 'request', return_value={'channels': []}):
            with self.assertRaises(manager.ManagementError): manager.ensure('k', 'x', 300, 420, ['ntfy'])

    def test_existing_check_updates_only_matching_uuid(self):
        check_id = 'badd3a62-91c6-4cf5-9477-b27fdd203ad9'
        channel = '5fefdbde-8b9d-4d3d-903e-eb7d595d9c68'
        def api(key, method, path, body=None):
            if path.endswith('/channels/'): return {'channels': [{'kind': 'ntfy', 'id': channel}]}
            self.assertEqual(path, '/api/v3/checks/' + check_id)
            self.assertNotIn('channels', body)
            return {'slug': 'x', 'status': 'up', 'timeout': 300, 'grace': 420}
        with patch.object(manager, 'checks', return_value=[{'slug': 'x', 'uuid': check_id, 'channels': channel + ',11111111-1111-4111-8111-111111111111'}]), patch.object(manager, 'request', side_effect=api):
            self.assertEqual(manager.ensure('key', 'x', 300, 420, ['ntfy'])['status'], 'up')

    def test_existing_missing_route_requires_explicit_replacement(self):
        check_id = 'badd3a62-91c6-4cf5-9477-b27fdd203ad9'
        channel = '5fefdbde-8b9d-4d3d-903e-eb7d595d9c68'
        with patch.object(manager, 'checks', return_value=[{'slug': 'x', 'uuid': check_id, 'channels': ''}]), patch.object(manager, 'request', return_value={'channels': [{'kind': 'ntfy', 'id': channel}]}) as request:
            with self.assertRaises(manager.ManagementError) as error: manager.ensure('key', 'x', 300, 420, ['ntfy'])
            self.assertEqual(str(error.exception), 'management_notification_change_requires_explicit_replace')
            self.assertEqual(request.call_count, 1)

    def test_cutover_guard_requires_same_key_and_unique_project_slugs(self):
        slugs = ('home-server-heartbeat', 'home-server-applications', 'home-server-data-freshness', 'home-server-backups', 'home-server-storage', 'home-server-maintenance')
        urls = {slug: f'https://hc-ping.com/private-key/{slug}' for slug in slugs}
        checks = [{'slug': slug} for slug in slugs]
        manager.verify_migration('private-key', urls, checks)
        urls[slugs[0]] = 'https://hc-ping.com/wrong/private'
        with self.assertRaises(manager.ManagementError) as error: manager.verify_migration('private-key', urls, checks)
        self.assertNotIn('private', str(error.exception))
        with self.assertRaises(manager.ManagementError): manager.verify_migration('private-key', {s: f'https://hc-ping.com/private-key/{s}' for s in slugs}, checks + checks[:1])

    def test_management_command_requires_root(self):
        with patch.object(manager.os, 'geteuid', return_value=1234), patch.object(manager.sys, 'argv', ['tool', 'list']), patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.assertEqual(manager.main(), 1)
            self.assertEqual(stderr.getvalue().strip(), 'management_root_required')

    def test_invalid_configuration_never_calls_api(self):
        with patch.object(manager, 'request') as api:
            for slug, period, kinds in [('../x', 300, ['ntfy']), ('x', 1, ['ntfy']), ('x', 300, [])]:
                with self.assertRaises(manager.ManagementError): manager.ensure('key', slug, period, 420, kinds)
            api.assert_not_called()


class CredentialSetupTests(unittest.TestCase):
    def test_slug_url_parses_key_without_accepting_queries_or_other_paths(self):
        spec = importlib.util.spec_from_file_location('setup', ROOT / 'setup_healthchecks_credentials.py')
        assert spec and spec.loader
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        self.assertEqual(setup.ping_key_from_url('https://hc-ping.com/secret-key/home-server-heartbeat'), 'secret-key')
        for url in ('https://hc-ping.com/secret-key/home-server-heartbeat?x=1', 'https://evil.invalid/secret-key/home-server-heartbeat', 'https://hc-ping.com/secret-key/other'):
            with self.assertRaises(ValueError) as error: setup.ping_key_from_url(url)
            self.assertNotIn('secret-key', str(error.exception))


if __name__ == '__main__': unittest.main()
