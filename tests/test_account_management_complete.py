"""Real server dispatch with synthetic identities and simulated Drive only."""
import concurrent.futures
import json
import re
import threading
import time
import unittest
from collections import defaultdict
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, auth, config, db, server, user_keys
from novel_blind_eval import account_management as management
from novel_blind_eval import account_management_http as http


class ManagementChecks:
    cloud_mode = False

    def prepare(self):
        patches = [patch.object(server, '_rate', defaultdict(list)),
                   patch.object(config, 'RATE_LIMIT_PER_MIN', 100000),
                   patch.object(config, 'PUBLIC_URL', 'https://accounts.example.test')]
        for item in patches:
            item.start(); self.addCleanup(item.stop)
        with self.identity() as c:
            self.reader_id = auth.create_user(c, 'target-reader', 'reader@example.test', 'old-reader-password', verified=True)
            self.operator_id = auth.create_user(c, 'operator-user', 'operator@example.test', 'operator-password', role='admin', verified=True)
            self.other_id = auth.create_user(c, 'other-admin', 'other@example.test', 'other-password', role='admin', verified=True)
            self.primary_id = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        self.primary = self.login('admin', 'test-token' if self.cloud_mode else 'admin')
        self.operator = self.login('operator-user', 'operator-password')
        self.reader = self.login('target-reader', 'old-reader-password')
        self.path = '/api/admin/accounts/' + str(self.reader_id)
        self.assertEqual(self.primary.call('GET', '/api/admin/accounts')[0], 200)

    def identity(self):
        return accounts.connect() if self.cloud_mode else db.connect()

    def login(self, name, password):
        client = test_auth.Client(self.base)
        self.assertEqual(client.login(name, password)[0], 200)
        return client

    def target(self, uid=None):
        code, result = self.primary.call('GET', '/api/admin/accounts/' + str(uid or self.reader_id))
        self.assertEqual(code, 200, result)
        return result['user']

    def change(self, action, client=None, uid=None, **extra):
        uid = uid or self.reader_id
        body = dict(action=action, revision=self.target(uid)['revision'], confirm=True, **extra)
        return (client or self.primary).call('PUT', '/api/admin/accounts/' + str(uid), body)

    def ticket(self, client=None):
        code, result = self.change('reset_password', client, delivery='manual')
        self.assertEqual(code, 200, result)
        return result['reset_url'].split('#token=')[1]

    def redeem(self, token, **extra):
        return test_auth.Client(self.base).call('POST', '/api/auth/admin-reset',
                                               dict(token=token, password='new-reader-password', **extra))

    def test_manual_reset_is_single_use_and_revokes_all_old_credentials(self):
        second = self.login('target-reader', 'old-reader-password')
        with self.identity() as c:
            row = dict(c.execute('SELECT * FROM users WHERE id=?', (self.reader_id,)).fetchone())
            key = user_keys.regenerate(row)['key']
            c.execute('INSERT INTO email_codes VALUES(?,?,?,?,?)', (self.reader_id, 'old-email-code', time.time()+99, 0, 0))
            c.execute('INSERT INTO recovery_codes VALUES(?,?,?,?,?,?,?)',
                      (self.reader_id, 'reset', row['email'], 'old-recovery-code', time.time()+99, 0, 0))
        token = self.ticket(self.operator)
        self.assertTrue(self.target()['must_change_password'])
        for client in (self.reader, second):
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.reader.login('target-reader', 'old-reader-password')[0], 401)
        with self.identity() as c:
            self.assertIsNone(user_keys.authenticate(c, key))
            self.assertFalse(c.execute('SELECT 1 FROM recovery_codes').fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM email_codes').fetchone())
            stored = c.execute('SELECT digest FROM account_password_resets').fetchone()[0]
            self.assertNotEqual(stored, token)
        self.assertEqual(self.redeem(token)[0], 200)
        self.assertEqual(self.redeem(token)[0], 400)
        self.assertFalse(self.target()['must_change_password'])
        self.login('target-reader', 'new-reader-password')
        with self.identity() as c:
            self.assertIsNone(user_keys.authenticate(c, key), 'Old key must not revive after completing reset')
        listing = self.primary.call('GET', '/api/admin/accounts')[1]
        audit = self.primary.call('GET', '/api/admin/accounts/audit')[1]
        encoded = json.dumps([listing, audit])
        for secret in (token, stored, key, row['password_hash'], 'old-reader-password', 'new-reader-password'):
            self.assertNotIn(secret, encoded)
        self.assertEqual({e['action'] for e in audit['events']}, {'reset.issue', 'reset.complete'})

    def test_primary_and_peer_passwords_cannot_be_taken_over(self):
        for uid in (self.primary_id, self.operator_id, self.other_id):
            for action, extra in (('reset_password', {'delivery': 'manual'}), ('force_password', {}),
                                  ('role', {'value': 'reader'}), ('disabled', {'value': True}), ('revoke_sessions', {})):
                with self.subTest(uid=uid, action=action):
                    self.assertEqual(self.change(action, self.operator, uid, **extra)[0], 403)
        for action in ('reset_password', 'force_password', 'revoke_sessions'):
            self.assertEqual(self.change(action, uid=self.primary_id,
                                        **({'delivery': 'manual'} if action == 'reset_password' else {}))[0], 403)
        self.assertEqual(self.change('reset_password', uid=self.other_id, delivery='manual')[0], 200)
        self.assertEqual(self.change('role', self.operator, value='admin')[0], 403)
        self.assertEqual(self.change('role', value='admin')[0], 200)
        self.assertEqual(self.change('reset_password', self.operator, delivery='manual')[0], 403)

    def test_expired_replaced_and_legacy_password_change_invalidate_tickets(self):
        old = self.ticket()
        new = self.ticket()
        self.assertEqual(self.redeem(old)[0], 400)
        with self.identity() as c:
            c.execute('UPDATE account_password_resets SET expires=0')
        self.assertEqual(self.redeem(new)[0], 400)
        final = self.ticket()
        with self.identity() as c:
            c.execute('UPDATE users SET password_hash=? WHERE id=?', (auth.password_hash('self-recovered-password'), self.reader_id))
        self.assertEqual(self.redeem(final)[0], 400)

    def test_concurrent_reset_redemption_has_one_winner(self):
        token = self.ticket()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.redeem(token)[0], range(2)))
        self.assertEqual(sorted(responses), [200, 400])

    def test_stale_and_concurrent_admin_actions_do_not_overwrite(self):
        body = dict(action='disabled', value=True, revision=self.target()['revision'], confirm=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.operator.call('PUT', self.path, body)[0], range(2)))
        self.assertEqual(sorted(replies), [200, 409])
        self.assertTrue(self.target()['disabled'])
        self.assertEqual(self.operator.call('PUT', self.path, {**body, 'value': False})[0], 409)

    def test_csrf_origin_credentials_and_revoked_session_fail_closed(self):
        body = dict(action='reset_password', delivery='manual', revision=self.target()['revision'], confirm=True)
        for headers in ({'X-CSRF-Token': ''}, {'Origin': 'https://other.example.test'},
                        {'Origin': self.base.replace('http:', 'ftp:')},
                        {'X-Admin-Token': config.ADMIN_TOKEN},
                        {'Authorization': 'Bearer synthetic'}):
            self.assertEqual(self.primary.call('PUT', self.path, body, headers)[0], 403)
        # An invalid administrator API key is rejected outright, never falling back to the cookie.
        self.assertEqual(self.primary.call('PUT', self.path, body, {'X-API-Key': 'invalid'})[0], 401)
        for column in ('must_change_password', 'disabled'):
            with self.identity() as c:
                c.execute('UPDATE users SET ' + column + '=1 WHERE id=?', (self.operator_id,))
            self.assertIn(self.operator.call('PUT', self.path, body)[0], (401, 403))
            with self.identity() as c:
                c.execute('UPDATE users SET ' + column + '=0 WHERE id=?', (self.operator_id,))
        with self.identity() as c:
            c.execute('UPDATE sessions SET expires=0 WHERE user_id=?', (self.operator_id,))
        self.assertEqual(self.operator.call('PUT', self.path, body)[0], 401)
        self.assertEqual(self.reader.call('PUT', self.path, body)[0], 403)
        self.assertEqual(test_auth.Client(self.base).call('PUT', self.path, body)[0], 401)
        self.assertEqual(self.primary.call('PUT', self.path, body,
                                          {'Origin': config.PUBLIC_URL if self.cloud_mode else self.base})[0], 200)

    def test_revocation_while_waiting_for_transaction_blocks_every_mutation(self):
        original = management.actor
        checked = []
        def revoke(c, token, csrf=None):
            if c.in_transaction and csrf is not None:
                checked.append(True)
                c.execute('DELETE FROM sessions WHERE user_id=?', (self.operator_id,))
            return original(c, token, csrf)
        body = dict(action='disabled', value=True, revision=self.target()['revision'], confirm=True)
        with patch.object(management, 'actor', revoke):
            self.assertEqual(self.operator.call('PUT', self.path, body)[0], 401)
        self.assertEqual(checked, [True], 'Exercise the final check inside the mutation transaction')
        self.assertFalse(self.target()['disabled'])

    def test_role_change_between_confirmation_and_execution_is_conflict(self):
        body = dict(action='disabled', value=True, revision=self.target()['revision'], confirm=True)
        self.assertEqual(self.change('role', value='admin')[0], 200)
        self.assertEqual(self.operator.call('PUT', self.path, body)[0], 403)
        self.assertFalse(self.target()['disabled'])

    def test_revoke_and_force_password_have_distinct_user_outcomes(self):
        self.assertEqual(self.change('revoke_sessions', self.operator)[0], 200)
        self.assertIsNone(self.reader.call('GET', '/api/auth/me')[1]['user'])
        self.reader = self.login('target-reader', 'old-reader-password')
        self.assertEqual(self.change('force_password', self.operator)[0], 200)
        self.reader = self.login('target-reader', 'old-reader-password')
        self.assertEqual(self.reader.call('GET', '/api/me')[0], 403)
        self.assertEqual(self.reader.call('POST', '/api/auth/password',
                                         {'current': 'old-reader-password', 'password': 'new-reader-password'})[0], 200)
        self.assertFalse(self.target()['must_change_password'])

    def test_email_delivery_success_and_failure_are_explicit_and_secret_free(self):
        with self.identity() as c:
            for key, value in (('SMTP_HOST', 'smtp.example.test'), ('SMTP_FROM', 'sender@example.test')):
                c.execute('INSERT OR REPLACE INTO integration_settings VALUES(?,?)', (key, value))
        delivered = []
        with patch.object(auth, 'send_mail', side_effect=lambda *a: delivered.append(a)):
            code, result = self.change('reset_password', delivery='email')
        self.assertEqual(code, 200, result)
        self.assertEqual(result['delivery'], 'email')
        self.assertNotIn('reset_url', result)
        token = re.search(r'#token=([A-Za-z0-9_-]{43})', delivered[0][-1])[1]
        self.assertEqual(self.redeem(token)[0], 200)
        with patch.object(auth, 'send_mail', side_effect=RuntimeError('secret smtp credential')):
            code, result = self.change('reset_password', delivery='email')
        self.assertEqual(code, 502)
        self.assertTrue(result['changed'])
        self.assertNotIn('secret', json.dumps(result))
        with self.identity() as c:
            self.assertFalse(c.execute('SELECT 1 FROM account_password_resets').fetchone())
        self.assertTrue(self.target()['must_change_password'])

    def test_no_smtp_requires_explicit_manual_and_unverified_mail_is_not_used(self):
        with self.identity() as c:
            c.execute("INSERT OR REPLACE INTO integration_settings VALUES('SMTP_HOST','')")
        self.assertEqual(self.change('reset_password', delivery='email')[0], 409)
        self.reader = self.login('target-reader', 'old-reader-password')
        self.assertEqual(self.redeem(self.ticket())[0], 200)
        with self.identity() as c:
            c.execute("UPDATE users SET verified=0 WHERE id=?", (self.reader_id,))
        self.assertFalse(self.target()['reset_email_available'])

    def test_audit_rollback_and_allowlist(self):
        with self.identity() as c:
            c.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON account_audit BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        self.assertEqual(self.change('reset_password', delivery='manual')[0], 503)
        self.login('target-reader', 'old-reader-password')
        with self.identity() as c:
            self.assertFalse(c.execute('SELECT 1 FROM account_password_resets').fetchone())
            c.execute('DROP TRIGGER fail_audit')
        self.assertEqual(self.change('revoke_sessions', self.operator)[0], 200)
        with self.identity() as c:
            c.execute("UPDATE account_audit SET details='hidden-secret',actor_username='secret-name',previous_role='sensitive'")
        data = self.operator.call('GET', '/api/admin/accounts/audit')[1]
        self.assertEqual(data['total'], 1)
        self.assertNotIn('secret', json.dumps(data))
        self.assertIsNone(data['events'][0]['previous_role'])

    def test_confirmation_revision_unknown_fields_and_aliases_are_rejected(self):
        body = dict(action='disabled', value=True, revision=self.target()['revision'], confirm=True)
        for invalid in ({**body, 'confirm': False}, {**body, 'revision': True},
                        {**body, 'password': 'do-not-accept'}, {'disabled': True}):
            self.assertIn(self.primary.call('PUT', self.path, invalid)[0], (400, 409))
        for path in (self.path + ';x', self.path + '/role', '/api/admin/accounts/01', '/api/admin/accounts/9223372036854775808'):
            self.assertEqual(self.primary.call('PUT', path, body)[0], 404)
        self.assertEqual(self.primary.call('DELETE', self.path, {})[0], 404)
        self.assertEqual(self.primary.call('PUT', '/api/admin/users/' + str(self.reader_id), {'role': 'admin'})[0], 400)
        self.assertFalse(self.target()['disabled'])

    def test_reset_rate_limit_and_issuer_demotion(self):
        token = self.ticket(self.operator)
        with self.identity() as c:
            c.execute("UPDATE users SET role='reader' WHERE id=?", (self.operator_id,))
        self.assertEqual(self.redeem(token)[0], 400)
        with self.identity() as c:
            c.executemany('INSERT INTO auth_limits VALUES(?,?)',
                          [('account-management:' + str(self.primary_id), time.time())] * 30)
        self.assertEqual(self.change('reset_password', delivery='manual')[0], 429)


class LocalManagement(ManagementChecks, unittest.TestCase):
    def setUp(self):
        self.fx = test_auth.AccountTest(); self.addCleanup(self.fx.doCleanups); self.fx.setUp()
        self.base = self.fx.base
        location = patch('novel_blind_eval.credentials.path', return_value=config.DB_PATH.with_name('credentials.json'))
        location.start(); self.addCleanup(location.stop)
        self.prepare()

    def test_search_filters_and_paging_find_accounts_beyond_old_500_cap(self):
        with self.identity() as c:
            for index in range(510):
                name, pid = f'page-reader-{index}', f'page-participant-{index}'
                c.execute('INSERT INTO participants(id,nickname,created_at,last_seen) VALUES(?,?,?,?)', (pid, name, db.now(), db.now()))
                c.execute('INSERT INTO users(username,username_key,email,email_key,password_hash,participant_id,created_at) VALUES(?,?,?,?,?,?,?)',
                          (name, name, name+'@example.test', name+'@example.test', 'synthetic-unusable-hash', pid, db.now()))
        code, data = self.primary.call('GET', '/api/admin/accounts?q=target-reader&page_size=1')
        self.assertEqual(code, 200)
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['users'][0]['id'], self.reader_id)
        first = self.primary.call('GET', '/api/admin/accounts?page_size=100')[1]
        second = self.primary.call('GET', '/api/admin/accounts?page_size=100&page=2')[1]
        self.assertEqual(first['total'], 514)
        self.assertFalse({u['id'] for u in first['users']} & {u['id'] for u in second['users']})
        self.assertEqual(self.primary.call('GET', '/api/admin/accounts?role=primary')[1]['total'], 1)
        self.assertEqual(self.primary.call('GET', '/api/admin/accounts?state=unverified')[1]['total'], 510)
        self.assertEqual(self.primary.call('GET', '/api/admin/accounts?q=%25')[1]['total'], 0)
        for query in ('page_size=101', 'page=0', 'role=owner', 'q=a&q=b'):
            self.assertEqual(self.primary.call('GET', '/api/admin/accounts?' + query)[0], 400)


class CloudManagement(ManagementChecks, unittest.TestCase):
    cloud_mode = True

    def setUp(self):
        self.fx = test_cloud.CloudTest(); self.addCleanup(self.fx.doCleanups); self.fx.setUp()
        self.fx.attach()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.prepare()

    def test_offline_reset_and_restore_never_resurrect_old_credentials(self):
        with db.connect() as c:
            db.set_meta(c, 'test-backup', 'before-reset')
        backup = self.fx.remote.data
        version = self.fx.remote.version
        self.fx.remote.fail = True; self.fx.store.error = 'synthetic outage'
        with patch.object(db, 'connect', side_effect=AssertionError('must not enter business database')):
            token = self.ticket()
            self.assertEqual(self.redeem(token)[0], 200)
        self.assertEqual(self.fx.remote.version, version)
        self.fx.remote.fail = False
        self.fx.attach()
        self.fx.store.restore(backup)
        self.assertEqual(self.reader.login('target-reader', 'old-reader-password')[0], 401)
        self.login('target-reader', 'new-reader-password')


if __name__ == '__main__':
    unittest.main()
