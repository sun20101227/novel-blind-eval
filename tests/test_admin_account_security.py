"""Adversarial account administration checks using local HTTP and fake Drive only."""
import http.client
import json
import threading
import unittest
from collections import defaultdict
from urllib.parse import urlsplit
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, admin_keys, auth, config, db, maintenance, server, user_keys, account_management


class AccountSecurityChecks:
    """Run the same authorization contract against both identity stores."""

    def identity(self):
        return accounts.connect() if self.cloud_mode else db.connect()

    def prepare(self):
        quota = patch.object(server, '_rate', defaultdict(list))
        quota.start(); self.addCleanup(quota.stop)
        with self.identity() as c:
            self.reader_id = auth.create_user(c, 'security-reader', 'reader@example.test',
                                              'reader-password', verified=True)
            self.operator_id = auth.create_user(c, 'security-operator', 'operator@example.test',
                                                'operator-password', role='admin', verified=True)
            self.primary_id = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        self.primary = self.client()
        self.assertEqual(self.primary.login('admin', self.primary_password)[0], 200)
        self.reader = self.client()
        self.assertEqual(self.reader.login('security-reader', 'reader-password')[0], 200)
        self.operator = self.client()
        self.assertEqual(self.operator.login('security-operator', 'operator-password')[0], 200)
        self.target = '/api/admin/users/' + str(self.reader_id)

    def client(self):
        return test_auth.Client(self.base)

    def row(self, uid):
        with self.identity() as c:
            return dict(c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone())

    def state(self):
        with self.identity() as c:
            return {t: [dict(r) for r in c.execute('SELECT * FROM ' + t + ' ORDER BY 1')]
                    for t in ('users', 'sessions', 'email_codes', 'recovery_codes')}

    def role(self, role, client=None, headers=None, path=None):
        return (client or self.primary).manage_user(path or self.target, {'role': role}, headers)

    def assert_rejected(self, result):
        self.assertIn(result[0], (400, 401, 403, 404, 409), result)

    def test_credentials_cannot_grant_or_revoke_roles_even_with_primary_cookie(self):
        key = admin_keys.regenerate()['key']
        personal = user_keys.regenerate(self.row(self.primary_id))['key']
        # The administrator API key alone acts as the primary administrator
        # (see test_admin_api_key_manages_roles_as_primary_admin); combined with
        # another credential, or any other credential, it never does.
        credentials = [
            (self.client(), {}), (self.reader, {}), (self.operator, {}),
            (self.client(), {'X-Admin-Token': config.ADMIN_TOKEN}),
            (self.primary, {'X-Admin-Token': config.ADMIN_TOKEN}),
            (self.primary, {'X-API-Key': key, 'X-Admin-Token': config.ADMIN_TOKEN}),
            (self.primary, {'X-API-Key': 'invalid', 'X-Admin-Token': config.ADMIN_TOKEN}),
            (self.primary, {'X-API-Key': personal}),
        ]
        for target, role in ((self.reader_id, 'admin'), (self.operator_id, 'reader')):
            for client, headers in credentials:
                with self.subTest(target=target, credential=tuple(headers), client=client is self.primary):
                    before = self.state()
                    self.assert_rejected(self.role(role, client, headers, '/api/admin/users/' + str(target)))
                    self.assertEqual(self.state(), before, 'Rejected authority must not mutate identities')

    def test_admin_api_key_manages_roles_as_primary_admin(self):
        key = admin_keys.regenerate()['key']
        second = self.client()
        self.assertEqual(second.login('security-reader', 'reader-password')[0], 200)
        code, listing = self.client().call('GET', '/api/admin/users', headers={'X-API-Key': key})
        self.assertEqual(code, 200, listing)
        self.assertTrue(listing['can_manage_roles'])
        self.assertEqual(self.role('admin', self.client(), {'X-API-Key': key})[0], 200)
        self.assertEqual(self.row(self.reader_id)['role'], 'admin')
        self.assertIsNone(second.call('GET', '/api/auth/me')[1]['user'], 'role changes revoke the target sessions')
        self.assertEqual(self.role('reader', self.client(), {'X-API-Key': key})[0], 200)
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')
        # The primary account itself is never a target, and a revoked key stops working.
        before = self.state()
        self.assert_rejected(self.role('reader', self.client(), {'X-API-Key': key}, '/api/admin/users/' + str(self.primary_id)))
        admin_keys.revoke()
        self.assert_rejected(self.role('admin', self.client(), {'X-API-Key': key}))
        self.assertEqual(self.state(), before)

    def test_primary_session_changes_roles_and_revokes_every_target_session(self):
        second = self.client()
        self.assertEqual(second.login('security-reader', 'reader-password')[0], 200)
        cookies = [self.reader.cookie, second.cookie]
        personal = user_keys.regenerate(self.row(self.reader_id))['key']
        self.assertEqual(self.role('admin')[0], 200)
        self.assertEqual(self.row(self.reader_id)['role'], 'admin')
        for client, cookie in zip((self.reader, second), cookies):
            self.assertEqual(client.cookie, cookie)
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
            self.assert_rejected(client.call('GET', '/api/admin/users'))
        self.assertEqual(self.primary.call('GET', '/api/admin/users')[0], 200)
        # Personal upload keys never inherit the newly promoted user's authority.
        self.assert_rejected(self.client().call('GET', '/api/admin/users', headers={'X-API-Key': personal}))
        self.assertEqual(self.reader.login('security-reader', 'reader-password')[0], 200)
        self.assertEqual(self.reader.call('GET', '/api/admin/users')[0], 200)
        self.assertEqual(self.role('reader')[0], 200)
        self.assertIsNone(self.reader.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.reader.login('security-reader', 'reader-password')[0], 200)
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')
        self.assertEqual(self.reader.call('GET', '/api/admin/users')[0], 403)

    def test_csrf_origin_expired_and_revoked_sessions_cannot_change_role(self):
        for headers in ({'X-CSRF-Token': ''}, {'X-CSRF-Token': self.reader.csrf},
                        {'Origin': 'https://foreign.example.invalid'}):
            with self.subTest(headers=tuple(headers)):
                before = self.state()
                self.assertEqual(self.role('admin', headers=headers)[0], 403)
                self.assertEqual(self.state(), before)
        with self.identity() as c:
            c.execute('UPDATE sessions SET expires=0 WHERE user_id=?', (self.primary_id,))
        self.assert_rejected(self.role('admin'))
        self.assertEqual(self.primary.login('admin', self.primary_password)[0], 200)
        with self.identity() as c:
            c.execute('DELETE FROM sessions WHERE user_id=?', (self.primary_id,))
        self.assert_rejected(self.role('admin'))
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')

    def test_account_management_rejects_path_aliases(self):
        uid = str(self.reader_id)
        for tail in ('+' + uid, '0' + uid, uid + '.0', uid + 'e0', '0', '-1', uid + '%2frole', uid + '/role',
                     uid + '/../1', uid + '%00', uid + ';role=admin', uid + '%20OR%201=1', '%D9%A2',
                     '9223372036854775808', '9' * 100):
            with self.subTest(path=tail):
                before = self.state()
                path = '/api/admin/users/' + tail
                self.assert_rejected(self.role('admin', path=path))
                self.assert_rejected(self.primary.call('PUT', path, {'disabled': True}))
                self.assertEqual(self.state(), before)

    def test_account_management_rejects_field_injection_atomically(self):
        for body in ({'role': 'owner'}, {'role': 'ADMIN'}, {'role': None}, {'role': True},
                     {'role': ['admin']}, {'role': {'value': 'admin'}},
                     {'role': 'admin', 'username': 'admin'},
                     {'role': 'admin', 'password_hash': 'injected'},
                     {'role': 'admin', 'id': self.primary_id},
                     {'role': 'admin', 'participant_id': self.row(self.primary_id)['participant_id']},
                     {'role': 'admin', 'verified': True},
                     {'role': 'admin', 'can_manage_roles': True},
                     {'disabled': True, 'id': self.primary_id},
                     {'disabled': True, 'username': 'admin'},
                     {'disabled': True, 'role': 'owner'}):
            with self.subTest(fields=tuple(body)):
                before = self.state()
                self.assert_rejected(self.primary.call('PUT', self.target, body))
                self.assertEqual(self.state(), before)

    def test_primary_account_cannot_be_demoted_disabled_deleted_or_renamed(self):
        path = '/api/admin/users/' + str(self.primary_id)
        for method, body in [('PUT', {'role': 'reader'}), ('PUT', {'disabled': True}),
                             ('PUT', {'username': 'renamed'}), ('PUT', {'verified': False}),
                             ('PUT', {'password': 'overwritten'}), ('DELETE', {})]:
            with self.subTest(method=method, fields=tuple(body)):
                before = self.state()
                self.assert_rejected(self.primary.call(method, path, body))
                self.assertEqual(self.state(), before)
        self.assert_rejected(self.primary.call('POST', '/api/auth/username', {'username': 'renamed'}))
        self.assertEqual(self.row(self.primary_id)['username'], 'admin')
        self.assertEqual(self.row(self.primary_id)['role'], 'admin')
        self.assertEqual(self.row(self.primary_id)['disabled'], 0)

    def test_primary_identity_survives_case_change_and_never_trusts_request_flags(self):
        with self.identity() as c:
            c.execute("UPDATE users SET username='Admin' WHERE id=?", (self.primary_id,))
        before = self.state()
        self.assert_rejected(self.primary.call('PUT', self.target, {
            'role': 'admin', 'actor': 'admin', 'is_primary_admin': True, 'can_manage_roles': True}))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.role('admin')[0], 200)
        with self.identity() as c:
            c.execute("UPDATE users SET username='admin',role='reader' WHERE id=?", (self.primary_id,))
        self.assert_rejected(self.role('admin'))

    def test_role_authorization_rechecks_session_before_mutation(self):
        original = account_management.change
        primary_id = self.primary_id
        def revoke(c, token, csrf, uid, body):
            c.execute('DELETE FROM sessions WHERE user_id=?', (primary_id,))
            c.commit()
            return original(c, token, csrf, uid, body)
        with patch.object(account_management, 'change', revoke):
            self.assert_rejected(self.role('admin'))
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')

    def test_required_password_change_cannot_manage_roles(self):
        with self.identity() as c:
            c.execute('UPDATE users SET must_change_password=1 WHERE id=?', (self.primary_id,))
        self.assertEqual(self.role('admin')[0], 403)
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')

    def test_session_revoked_while_waiting_for_write_lock_cannot_change_roles(self):
        # In local mode initial authentication happens before acquiring the
        # writer lock. A password change may revoke that session meanwhile.
        original = account_management.actor
        checked = []
        def revoke_before_mutation(c, token, csrf=None):
            if c.in_transaction and csrf is not None:
                checked.append(True)
                c.execute('DELETE FROM sessions WHERE user_id=?', (self.primary_id,))
            return original(c, token, csrf)
        with patch.object(account_management, 'actor', revoke_before_mutation):
            self.assert_rejected(self.role('admin'))
        self.assertEqual(checked, [True])
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')

    def test_duplicate_api_credentials_never_fall_back_to_primary_session(self):
        key = admin_keys.regenerate()['key']
        before = self.state()
        address = urlsplit(self.base)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=5)
        self.addCleanup(connection.close)
        payload = json.dumps({'role': 'admin'}).encode()
        connection.putrequest('PUT', self.target)
        for name, value in [('Content-Type', 'application/json'), ('Content-Length', str(len(payload))),
                            ('Cookie', self.primary.cookie), ('X-CSRF-Token', self.primary.csrf),
                            ('X-API-Key', key), ('X-API-Key', key),
                            ('X-Admin-Token', config.ADMIN_TOKEN)]:
            connection.putheader(name, value)
        connection.endheaders(payload)
        response = connection.getresponse()
        self.assertIn(response.status, (401, 403))
        self.assertNotIn(key.encode(), response.read())
        self.assertEqual(self.state(), before)

    def test_user_list_exposes_capabilities_without_passwords_or_sessions(self):
        code, listing = self.primary.call('GET', '/api/admin/users')
        self.assertEqual(code, 200)
        self.assertTrue(listing['can_manage_roles'])
        self.assertTrue(next(u for u in listing['users'] if u['id'] == self.primary_id)['is_primary_admin'])
        for user in listing['users']:
            self.assertFalse(set(user) & {'password_hash', 'password', 'csrf', 'token_hash', 'api_key', 'digest'})
        for client, headers in ((self.operator, {}),
                                (self.client(), {'X-Admin-Token': config.ADMIN_TOKEN})):
            code, result = client.call('GET', '/api/admin/users', headers=headers)
            if code == 200:
                self.assertFalse(result['can_manage_roles'])
            else:
                self.assertIn(code, (401, 403))

    def test_revocation_failure_rolls_back_role_and_all_sessions(self):
        # Simulate a storage failure within the mutation, after authorization.
        with self.identity() as c:
            c.execute("CREATE TRIGGER deny_session_delete BEFORE DELETE ON sessions "
                      "BEGIN SELECT RAISE(ABORT, 'synthetic revocation failure'); END")
        before = self.state()
        self.assertIn(self.role('admin')[0], (400, 409, 500, 503))
        self.assertEqual(self.state(), before, 'A role must never commit without session revocation')

    def test_legacy_users_migrate_idempotently_without_resetting_identity(self):
        # Simulate the pre-must_change_password schema while preserving strong
        # primary/reader passwords, participant references and active sessions.
        if self.cloud_mode:
            with self.identity() as c:
                c.execute('UPDATE users SET password_hash=? WHERE id=?',
                          (auth.password_hash('strong-legacy-password'), self.primary_id))
        with self.identity() as c:
            # A genuinely pre-column database cannot have the new update trigger.
            c.execute('DROP TRIGGER IF EXISTS account_management_update')
            c.execute('ALTER TABLE users DROP COLUMN must_change_password')
            before = {t: [dict(r) for r in c.execute('SELECT * FROM ' + t + ' ORDER BY 1')]
                      for t in ('users', 'sessions')}
            auth.init(c)
            auth.init(c)
            self.assertEqual([dict(r) for r in c.execute('SELECT * FROM sessions ORDER BY 1')], before['sessions'])
            after = [dict(r) for r in c.execute('SELECT * FROM users ORDER BY 1')]
            for row in after:
                self.assertEqual(row.pop('must_change_password'), 0)
            self.assertEqual(after, before['users'])

    def test_startup_does_not_promote_reader_and_keeps_original_identity_after_rename(self):
        with self.identity() as c:
            c.execute("UPDATE users SET role='reader' WHERE id=?", (self.primary_id,))
            auth.init(c)
        self.assertEqual(self.row(self.primary_id)['role'], 'reader')
        self.assert_rejected(self.role('admin'))
        with self.identity() as c:
            c.execute("UPDATE users SET role='admin',username='Admin' WHERE id=?", (self.primary_id,))
            auth.init(c)
        self.assertEqual(self.row(self.primary_id)['username'], 'Admin')
        self.assertEqual(self.role('admin')[0], 200)

    def test_reassigned_admin_name_never_transfers_original_authority(self):
        with self.identity() as c:
            c.execute("UPDATE users SET username='original-owner',username_key='original-owner' WHERE id=?", (self.primary_id,))
            c.execute("UPDATE users SET username='admin',username_key='admin' WHERE id=?", (self.operator_id,))
            auth.init(c)
        impostor = self.client()
        code, info = impostor.login('admin', 'operator-password')
        self.assertEqual(code, 200)
        self.assertFalse(info['user']['is_primary_admin'])
        self.assertFalse(impostor.call('GET', '/api/auth/me')[1]['user']['can_manage_roles'])
        self.assertEqual(self.role('admin', impostor)[0], 403)
        self.assertEqual(impostor.call('POST', '/api/admin/evolution/candidates', {})[0], 403)
        self.assertEqual(self.role('admin')[0], 200)
        listing = self.primary.call('GET', '/api/admin/users')[1]
        self.assertTrue(listing['can_manage_roles'])
        self.assertTrue(next(u for u in listing['users'] if u['id'] == self.primary_id)['is_primary_admin'])
        self.assertFalse(next(u for u in listing['users'] if u['id'] == self.operator_id)['is_primary_admin'])
        self.assert_rejected(self.role('reader', path='/api/admin/users/' + str(self.primary_id)))
        self.assert_rejected(impostor.call('PUT', '/api/admin/users/' + str(self.primary_id), {'disabled': True}))
        with self.identity() as c:
            audit = c.execute('SELECT actor_user_id,actor_username FROM account_audit ORDER BY id DESC LIMIT 1').fetchone()
            self.assertEqual(tuple(audit), (self.primary_id, 'original-owner'))

    def test_matching_numeric_id_with_different_participant_is_not_primary(self):
        with self.identity() as c:
            c.execute("INSERT INTO participants(id,nickname,created_at,last_seen) VALUES('replacement-identity','replacement','now','now')")
            c.execute("UPDATE users SET participant_id='replacement-identity' WHERE id=?", (self.primary_id,))
        self.assertEqual(self.role('admin')[0], 403)
        self.assertFalse(self.primary.call('GET', '/api/auth/me')[1]['user']['can_manage_roles'])

    def test_legacy_primary_marker_migration_is_idempotent(self):
        with self.identity() as c:
            c.execute("DELETE FROM meta WHERE key='primary_admin_identity'")
            auth.ensure_account_schema(c)
            first = db.get_meta(c, 'primary_admin_identity')
            participant_id = c.execute('SELECT participant_id FROM users WHERE id=?', (self.primary_id,)).fetchone()[0]
            self.assertEqual(json.loads(first), [self.primary_id, participant_id])
            c.execute("UPDATE users SET username='owner-renamed',username_key='owner-renamed' WHERE id=?", (self.primary_id,))
            auth.ensure_account_schema(c)
            self.assertEqual(db.get_meta(c, 'primary_admin_identity'), first)
        self.assertEqual(self.role('admin')[0], 200)

    def test_invalid_primary_marker_fails_closed_without_rebinding_name(self):
        with self.identity() as c:
            db.set_meta(c, 'primary_admin_identity', 'broken-marker')
            auth.ensure_account_schema(c)
            self.assertEqual(db.get_meta(c, 'primary_admin_identity'), 'broken-marker')
        self.assertEqual(self.role('admin')[0], 403)
        self.assertFalse(self.primary.call('GET', '/api/auth/me')[1]['user']['can_manage_roles'])


class LocalAccountSecurity(AccountSecurityChecks, unittest.TestCase):
    cloud_mode = False
    primary_password = 'admin'

    def setUp(self):
        local = patch.object(config, 'STORAGE_BACKEND', 'local')
        local.start(); self.addCleanup(local.stop)
        self.fx = test_auth.AccountTest(); self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.base = self.fx.base
        # Keep temporary API keys in the same isolated test directory.
        location = patch('novel_blind_eval.credentials.path', return_value=config.DB_PATH.with_name('credentials.json'))
        location.start(); self.addCleanup(location.stop)
        self.prepare()


class CloudAccountSecurity(AccountSecurityChecks, unittest.TestCase):
    cloud_mode = True
    primary_password = 'test-token'

    def setUp(self):
        self.fx = test_cloud.CloudTest(); self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        quota = patch.object(config, 'RATE_LIMIT_PER_MIN', 100000)
        quota.start(); self.addCleanup(quota.stop)
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.prepare()

    def test_offline_role_change_survives_old_business_restore_without_session_resurrection(self):
        # Confirm a backup that contains the original reader role.
        with db.connect() as c:
            db.set_meta(c, 'security-backup', 'before-role-change')
        backup = self.fx.remote.data
        version = self.fx.remote.version
        self.fx.remote.fail = True; self.fx.store.error = 'offline'
        self.assertEqual(self.role('admin')[0], 200)
        self.assertEqual(self.fx.remote.version, version)
        self.assertIsNone(self.reader.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.reader.login('security-reader', 'reader-password')[0], 200)
        self.assertEqual(self.role('reader')[0], 200)
        revoked = self.reader.cookie
        self.fx.remote.fail = False
        self.fx.attach()
        self.fx.store.restore(backup)
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')
        self.assertEqual(self.reader.cookie, revoked)
        self.assertIsNone(self.reader.call('GET', '/api/auth/me')[1]['user'])
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT role FROM users WHERE id=?', (self.reader_id,)).fetchone()[0], 'reader')
            self.assertFalse(c.execute('SELECT 1 FROM sessions').fetchone())

    def test_host_identity_loss_fails_closed_even_with_old_cloud_and_recovery_session(self):
        _, raw = maintenance.login({'mode': 'token', 'admin_token': config.ADMIN_TOKEN}, 'security-fixture')
        rescue = self.client(); rescue.cookie = 'novel-blind-eval_session=' + raw
        rescue.csrf = maintenance.session(raw)['csrf']
        self.assert_rejected(self.role('admin', client=rescue))
        with patch.object(accounts, 'path', return_value=accounts.path().with_name('missing.sqlite3')):
            self.assertEqual(self.role('admin')[0], 503)
            self.assertEqual(self.primary.call('GET', '/api/auth/me')[0], 503)
        self.assertEqual(self.row(self.reader_id)['role'], 'reader')

    def test_business_backup_cannot_replace_pinned_host_authority(self):
        with self.identity() as c:
            primary = db.get_meta(c, 'primary_admin_identity')
        # Confirming a business mutation cannot import a changed authority.
        with db.connect() as c:
            db.set_meta(c, 'primary_admin_identity', json.dumps([self.operator_id, self.row(self.operator_id)['participant_id']]))
        with self.identity() as c:
            self.assertEqual(db.get_meta(c, 'primary_admin_identity'), primary)
        backup = self.fx.remote.data
        self.fx.store.restore(backup)
        self.assertEqual(self.role('admin', self.operator)[0], 403)
        self.assertEqual(self.role('admin')[0], 200)
        with db.connect() as c:
            self.assertEqual(db.get_meta(c, 'primary_admin_identity'), primary)


if __name__ == '__main__':
    unittest.main()
