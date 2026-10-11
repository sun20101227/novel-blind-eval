"""Real HTTP desktop authorization and bounded release synchronization.

Temporary identities and synthetic release fixtures only; no live Drive/models.
"""
import concurrent.futures
import hashlib
import http.client
import json
import secrets
import time
import unittest
from unittest.mock import patch

import test_account_management_complete as fixtures
from novel_blind_eval import auth, client_auth, client_prompts, cloud, config, db, server

ROOT = '/api/client/v1/'


def seed_release(c, name='正式提示词', status='active', previous=None, internal=0):
    candidate = c.execute("INSERT INTO evolution_candidates(name,strategy_json,status,created_at,updated_at) "
                          "VALUES(?,'{\"secret\":\"candidate-secret\"}','published',?,?)",
                          (name, db.now(), db.now())).lastrowid
    variant = c.execute("INSERT INTO variants(kind,name,status,internal,system_prompt,pre_steps,post_steps,final_prefix,model_snapshot,created_at) "
                        "VALUES('prompt',?,'approved',?,'中文与换行\n引号\"', '[\"构思\"]','[\"润色\"]','正文',?,?)",
                        (name, internal, '{"key":"model-secret","base_url":"https://secret.invalid"}', db.now())).lastrowid
    release = c.execute('INSERT INTO evolution_releases(candidate_id,variant_id,version,status,released_by,released_at,previous_release_id) '
                        'VALUES(?,?,?,?,1,?,?)', (candidate, variant, 'test-v-' + str(candidate), status, db.now(), previous)).lastrowid
    return release, variant


class ClientChecks:
    def setUp(self):
        self.fx = self.fixture('runTest')
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.base = self.fx.base
        p = patch.object(config, 'PUBLIC_URL', self.base)
        p.start(); self.addCleanup(p.stop)

    def call(self, method, path, data=None, token=None, headers=None):
        connection = http.client.HTTPConnection(self.base.removeprefix('http://'), timeout=5)
        try:
            hdrs = {'Content-Type': 'application/json', **(headers or {})}
            if token:
                hdrs['Authorization'] = 'Bearer ' + token
            connection.request(method, path if path.startswith('/') else ROOT + path,
                               body=json.dumps(data) if data is not None else None, headers=hdrs)
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if 'application/json' in response.getheader('Content-Type', '') else raw.decode()
        finally:
            connection.close()

    def device(self):
        verifier = secrets.token_urlsafe(32)
        status, data = self.call('POST', 'auth/device', dict(client_name='Fanqie 测试', code_challenge=client_auth.proof(verifier), code_challenge_method='S256'))
        self.assertEqual(status, 200, data)
        self.assertEqual(data['verification_uri'], self.base + '/desktop-connect')
        return data, verifier

    def approve(self, device, approve=True, client=None, headers=None):
        return (client or self.fx.reader).call('POST', ROOT + 'auth/approve',
                                              dict(user_code=device['user_code'], approve=approve), headers)

    def exchange(self, device, verifier):
        return self.call('POST', 'auth/token', dict(device_code=device['device_code'], code_verifier=verifier))

    def grant(self, client=None):
        device, verifier = self.device()
        self.assertEqual(self.approve(device, client=client)[0], 200)
        status, data = self.exchange(device, verifier)
        self.assertEqual(status, 200, data)
        return data['access_token']

    def test_device_pkce_pending_slow_down_denial_expiry_and_once(self):
        device, verifier = self.device()
        self.assertEqual(self.exchange(device, secrets.token_urlsafe(32)), (400, {'error': 'invalid_grant'}))
        self.assertEqual(self.exchange(device, verifier), (400, {'error': 'authorization_pending'}))
        self.assertEqual(self.exchange(device, verifier), (400, {'error': 'slow_down'}))
        with client_auth.identity() as c:
            self.assertEqual(c.execute('SELECT poll_interval FROM client_devices').fetchone()[0], 10)
            c.execute('UPDATE client_devices SET next_poll=0')
        self.assertEqual(self.approve(device, False)[0], 200)
        self.assertEqual(self.exchange(device, verifier), (400, {'error': 'access_denied'}))
        with client_auth.identity() as c:
            c.execute('UPDATE client_devices SET expires=0')
        self.assertEqual(self.exchange(device, verifier), (400, {'error': 'expired_token'}))
        device, verifier = self.device()
        self.assertEqual(self.approve(device)[0], 200)
        self.assertEqual(self.approve(device)[0], 400)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.exchange(device, verifier), range(2)))
        self.assertEqual(sorted(status for status, _ in results), [200, 400])
        self.assertEqual(next(data for status, data in results if status == 400), {'error': 'expired_token'})
        accepted = next(data for status, data in results if status == 200)
        self.assertEqual(accepted['scope'], 'prompts:read')
        self.assertLessEqual(accepted['expires_in'], 30 * 86400)
        with client_auth.identity() as c:
            stored = json.dumps([dict(row) for row in c.execute('SELECT * FROM client_grants')])
            self.assertNotIn(accepted['access_token'], stored)
            self.assertNotIn(device['device_code'], stored)

    def test_browser_csrf_origin_account_ownership_and_no_cookie_fallback(self):
        device, verifier = self.device()
        self.assertEqual(self.approve(device, headers={'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.approve(device, headers={'Origin': 'https://attacker.invalid'})[0], 403)
        for header in ('X-API-Key', 'X-Admin-Token', 'Authorization'):
            self.assertEqual(self.approve(device, headers={header: 'explicit'})[0], 403)
        token = self.grant()
        status, grants = self.fx.reader.call('GET', ROOT + 'grants')
        self.assertEqual(status, 200)
        self.assertEqual(len(grants['grants']), 1)
        self.assertEqual(self.fx.operator.call('GET', ROOT + 'grants')[1]['grants'], [])
        gid = grants['grants'][0]['id']
        self.assertEqual(self.fx.operator.call('POST', ROOT + 'grants/revoke', {'id': gid})[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token)[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token, headers={'Cookie': self.fx.primary.cookie})[0], 403)
        self.assertEqual(self.fx.reader.call('POST', ROOT + 'grants/revoke', {'id': gid})[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token), (401, {'error': 'invalid_token'}))

    def test_disabled_password_force_verification_and_session_revocation(self):
        token = self.grant()
        with self.fx.identity() as c:
            # The policy is site-configurable; do not inherit a previous test's
            # process-wide default when asserting verification is required.
            c.execute("INSERT OR REPLACE INTO integration_settings(key,value) VALUES(?,?)",
                      ('EMAIL_VERIFICATION_REQUIRED', '1'))
            self.assertTrue(auth.verification_required(c))
            original = dict(c.execute('SELECT * FROM users WHERE id=?', (self.fx.reader_id,)).fetchone())
        for field, value in (('disabled', 1), ('password_hash', 'changed-hash'), ('must_change_password', 1), ('verified', 0)):
            with self.subTest(field=field):
                with self.fx.identity() as c:
                    c.execute(f'UPDATE users SET {field}=? WHERE id=?', (value, self.fx.reader_id))
                self.assertEqual(self.call('GET', 'me', token=token), (401, {'error': 'invalid_token'}))
                with self.fx.identity() as c:
                    c.execute(f'UPDATE users SET {field}=? WHERE id=?', (original[field], self.fx.reader_id))
        self.assertEqual(self.fx.change('revoke_sessions')[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token), (401, {'error': 'invalid_token'}))

    def test_unverified_client_follows_persisted_site_verification_policy(self):
        token = self.grant()
        with self.fx.identity() as c:
            c.execute('UPDATE users SET verified=0 WHERE id=?', (self.fx.reader_id,))
        for required in (False, True, False):
            with self.subTest(required=required):
                with self.fx.identity() as c:
                    c.execute("INSERT OR REPLACE INTO integration_settings(key,value) VALUES(?,?)",
                              ('EMAIL_VERIFICATION_REQUIRED', str(int(required))))
                    self.assertEqual(auth.verification_required(c), required)
                    self.assertEqual(auth.session(c, self.fx.reader.cookie.split('=', 1)[1]) is None, required)
                status, result = self.call('GET', 'me', token=token)
                if required:
                    self.assertEqual((status, result), (401, {'error': 'invalid_token'}))
                else:
                    self.assertEqual(status, 200)
                    self.assertEqual(result['account']['id'], self.fx.reader_id)
                    self.assertEqual(result['scope'], 'prompts:read')

    def test_token_expiry_revoke_and_scope_on_admin_business_routes(self):
        token = self.grant(self.fx.primary)
        for path in ('/api/admin/overview', '/api/admin/accounts', '/api/variants', '/api/user/books', '/api/auth/me'):
            with self.subTest(path=path):
                self.assertEqual(self.call('GET', path, token=token, headers={'Cookie': self.fx.primary.cookie})[0], 403)
        for name in ('X-API-Key', 'X-Admin-Token'):
            self.assertEqual(self.call('GET', '/api/admin/overview', headers={name: token, 'Cookie': self.fx.primary.cookie})[0], 403)
        self.assertEqual(self.call('POST', 'auth/revoke', {}, token=token), (200, {'ok': True}))
        self.assertEqual(self.call('GET', 'me', token=token)[0], 401)
        token = self.grant()
        with client_auth.identity() as c:
            c.execute('UPDATE client_grants SET expires=0')
        self.assertEqual(self.call('GET', 'me', token=token), (401, {'error': 'invalid_token'}))

    def test_real_disable_reset_and_logout_invalidate_desktop_access(self):
        token = self.grant()
        self.assertEqual(self.fx.change('disabled', value=True)[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token)[0], 401)
        self.assertEqual(self.fx.change('disabled', value=False)[0], 200)
        self.assertEqual(self.call('GET', 'me', token=token)[0], 401)
        self.fx.reader = self.fx.login('target-reader', 'old-reader-password')
        token = self.grant()
        self.fx.ticket()
        self.assertEqual(self.call('GET', 'me', token=token)[0], 401)
        device, verifier = self.device()
        self.assertEqual(self.approve(device, client=self.fx.operator)[0], 200)
        self.assertEqual(self.fx.operator.call('POST', '/api/auth/logout')[0], 200)
        self.assertEqual(self.exchange(device, verifier), (401, {'error': 'invalid_token'}))

    def test_snapshot_hash_privacy_unchanged_rollbacks_and_disable(self):
        token = self.grant()
        with db.connect() as c:
            first, variant = seed_release(c)
            seed_release(c, 'hidden-secret', internal=1)
            seed_release(c, 'withdrawn-secret', status='rolled_back')
            c.execute("INSERT INTO variants(kind,name,status,system_prompt) VALUES('prompt','not-published','approved','unreleased-secret')")
        status, initial = self.call('GET', 'prompts', token=token)
        self.assertEqual(status, 200, initial)
        self.assertEqual(initial['account_id'], self.fx.reader_id)
        self.assertEqual(len(initial['items']), 1)
        item = initial['items'][0]
        self.assertEqual(hashlib.sha256(item['content'].encode('utf-8')).hexdigest(), item['content_sha256'])
        self.assertEqual(set(json.loads(item['content'])), set(client_prompts.FIELDS))
        self.assertNotIn('secret', json.dumps(initial))
        status, unchanged = self.call('GET', 'prompts?revision=' + initial['revision'], token=token)
        self.assertEqual(status, 200, unchanged)
        self.assertTrue(unchanged['unchanged']); self.assertEqual(unchanged['items'], [])
        with db.connect() as c:
            c.execute("UPDATE evolution_releases SET status='superseded' WHERE id=?", (first,))
            second, _ = seed_release(c, '新版', previous=first)
        replacement = self.call('GET', 'prompts?revision=' + initial['revision'], token=token)[1]
        self.assertFalse(replacement['unchanged'])
        self.assertEqual([v['id'] for v in replacement['items']], ['evolution-release:' + str(second)])
        with db.connect() as c:
            c.execute("UPDATE evolution_releases SET status='rolled_back',rolled_back_at=? WHERE id=?", (db.now(), second))
            c.execute("UPDATE evolution_releases SET status='active' WHERE id=?", (first,))
        restored = self.call('GET', 'prompts?revision=' + replacement['revision'], token=token)[1]
        self.assertEqual(restored['items'][0]['id'], item['id'])
        with db.connect() as c:
            c.execute("UPDATE variants SET status='rejected' WHERE id=?", (variant,))
        empty = self.call('GET', 'prompts?revision=' + restored['revision'], token=token)[1]
        self.assertFalse(empty['unchanged']); self.assertEqual(empty['items'], [])

    def test_response_bounds_and_private_invitation_are_fail_closed(self):
        token = self.grant(self.fx.primary)
        with patch.object(config, 'PRIVATE', True), patch.object(config, 'ACCESS_TOKEN', 'reader-invitation'):
            self.assertEqual(self.call('GET', 'prompts', token=token), (403, {'error': 'access_denied'}))
            self.assertEqual(self.call('GET', 'prompts', token=token, headers={'X-Access-Token': 'reader-invitation'})[0], 200)
        with db.connect() as c:
            _, variant = seed_release(c)
        with patch.object(client_prompts, 'MAX_ITEMS', 0):
            self.assertEqual(self.call('GET', 'prompts', token=token), (503, {'error': 'sync_unavailable'}))
        with patch.object(client_prompts, 'MAX_RESPONSE', 1):
            self.assertEqual(self.call('GET', 'prompts', token=token), (503, {'error': 'sync_unavailable'}))
        with db.connect() as c:
            c.execute('UPDATE variants SET system_prompt=? WHERE id=?', ('x' * 65537, variant))
        self.assertEqual(self.call('GET', 'prompts', token=token), (503, {'error': 'sync_unavailable'}))

    def test_rate_limits_explicit_headers_and_body_are_bounded(self):
        device, verifier = self.device()
        self.assertEqual(self.call('POST', 'auth/device', dict(client_name='test', code_challenge=client_auth.proof(verifier),
                                                             code_challenge_method='plain'))[0], 400)
        with client_auth.identity() as c:
            for _ in range(10):
                c.execute('INSERT INTO auth_limits VALUES(?,?)', ('client-device:127.0.0.1', time.time()))
        self.assertEqual(self.call('POST', 'auth/device', dict(client_name='test', code_challenge=client_auth.proof(verifier), code_challenge_method='S256'))[0], 429)
        self.assertEqual(self.call('POST', 'auth/token', {'oversize': 'x' * 5000})[0], 413)
        self.assertEqual(self.call('POST', 'auth/token', {}, headers={'Authorization': 'Bearer unknown'})[0], 403)
        self.assertEqual(self.call('GET', 'prompts?revision=a&revision=b')[0], 400)
        self.assertEqual(self.call('GET', 'unknown')[0], 404)
        self.assertEqual(self.call('GET', '/desktop-connect')[0], 200)

    def test_duplicate_bearer_and_invalid_large_body_never_reach_business(self):
        token = self.grant()
        with patch.object(server.Handler, 'read_body') as read, patch.object(server.Handler, 'admin') as admin:
            connection = http.client.HTTPConnection(self.base.removeprefix('http://'), timeout=2)
            try:
                started = time.monotonic()
                connection.putrequest('POST', ROOT + 'auth/revoke')
                connection.putheader('Content-Type', 'application/json')
                connection.putheader('Content-Length', str(1024 ** 3))
                connection.putheader('Authorization', 'Bearer ' + token)
                connection.putheader('Authorization', 'Bearer ' + token)
                connection.endheaders()
                response = connection.getresponse()
                self.assertEqual(response.status, 401)
                self.assertEqual(json.loads(response.read()), {'error': 'invalid_token'})
                self.assertTrue(response.will_close)
                self.assertLess(time.monotonic() - started, 1)
            finally:
                connection.close()
            read.assert_not_called(); admin.assert_not_called()

    def test_account_outage_and_revocation_during_snapshot(self):
        token = self.grant()
        with patch.object(client_auth, 'identity', side_effect=auth.AuthError('busy', 503)):
            self.assertEqual(self.call('GET', 'me', token=token)[0], 503)
        self.assertEqual(self.call('GET', 'me', token=token)[0], 200)
        snapshot = client_prompts.snapshot
        def revoked(c, uid, revision):
            result = snapshot(c, uid, revision)
            with self.fx.identity() as identity:
                identity.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
            return result
        with patch.object(client_prompts, 'snapshot', side_effect=revoked):
            self.assertEqual(self.call('GET', 'prompts', token=token), (401, {'error': 'invalid_token'}))


class LocalClient(ClientChecks, unittest.TestCase):
    fixture = fixtures.LocalManagement


class CloudClient(ClientChecks, unittest.TestCase):
    fixture = fixtures.CloudManagement

    def test_drive_failure_keeps_host_authorization_but_never_serves_stale_prompts(self):
        token = self.grant()
        with patch.object(db, 'read', side_effect=cloud.Unavailable('offline')):
            self.assertEqual(self.call('GET', 'prompts', token=token)[0], 503)
            self.assertEqual(self.call('GET', 'me', token=token)[0], 200)
        self.assertEqual(self.call('GET', 'prompts', token=token)[0], 200)
        with db.read() as c:
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='client_grants'").fetchone())


if __name__ == '__main__':
    unittest.main()
