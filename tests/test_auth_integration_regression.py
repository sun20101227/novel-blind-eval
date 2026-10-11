"""Cross-module HTTP security contracts using synthetic accounts and fake Drive."""
import json
import threading
import unittest
from collections import defaultdict
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, admin_keys, auth, automation, config, db, evolution, evolution_runtime, integrations, llm, server


class AuthIntegrationRegression(unittest.TestCase):
    def setUp(self):
        # integrations.save applies settings globally; restore them after every case.
        saved = {key: getattr(config, key) for key in integrations.CONFIG_TYPES}
        saved['PRIVATE'] = config.PRIVATE
        cfg = patch.dict(config.__dict__, saved)
        cfg.start(); self.addCleanup(cfg.stop)
        self.fx = test_cloud.CloudTest()
        self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        rates = patch.object(server, '_rate', defaultdict(list))
        rates.start(); self.addCleanup(rates.stop)
        with db.connect() as c:
            integrations.save(c, {'ACCESS_TOKEN': 'integration-invite', 'INVITE_REQUIRED': '1',
                                  'EMAIL_VERIFICATION_REQUIRED': '0'})
        with accounts.connect() as c:
            auth.create_user(c, 'Operator', 'operator@example.test', 'operator-password', role='admin', verified=True)
            auth.create_user(c, 'Reader', 'reader@example.test', 'reader-password', verified=True)
            self.users = {r['username']: dict(r) for r in c.execute('SELECT * FROM users')}
        with db.connect() as c:
            now = db.now()
            dataset_id = c.execute("INSERT INTO evolution_datasets(name,status,created_at,updated_at) "
                                   "VALUES('synthetic dataset','approved',?,?)", (now, now)).lastrowid
            self.candidate_id = c.execute(
                "INSERT INTO evolution_candidates(dataset_id,name,strategy_json,status,created_at,updated_at) "
                "VALUES(?,'synthetic candidate',?,'approved',?,?)",
                (dataset_id, json.dumps({'name': 'synthetic candidate', 'system_prompt': 'synthetic prompt'}), now, now)).lastrowid
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.primary = self.login('admin', 'test-token')
        self.operator = self.login('Operator', 'operator-password')
        self.reader = self.login('Reader', 'reader-password')
        self.access = {'X-Access-Token': 'integration-invite'}
        self.publish_path = f'/api/admin/evolution/candidates/{self.candidate_id}/publish'

    def login(self, name, password):
        client = test_auth.Client(self.base)
        status, body = client.login(name, password)
        self.assertEqual(status, 200, body)
        return client

    def offline(self):
        self.fx.remote.fail = True
        self.fx.store.error = 'synthetic offline'

    def register(self, username, email, invitation='integration-invite', **extra):
        return test_auth.Client(self.base).call('POST', '/api/auth/register', {
            'username': username, 'email': email, 'password': 'new-reader-password',
            'invitation_code': invitation, **extra})

    def business_state(self):
        with db.read() as c:
            return {table: [tuple(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY 1')]
                    for table in ('variants', 'evolution_candidates', 'evolution_releases', 'evolution_audit')}

    def test_invited_registration_and_both_login_identifiers_survive_outage(self):
        self.offline()
        before = self.fx.remote.data
        with patch.object(db, 'connect', side_effect=AssertionError('account route touched business DB')), \
                patch.object(self.fx.store.client, 'save_primary', side_effect=AssertionError('account route uploaded Drive')):
            self.assertEqual(self.register('Ｒｅａｄｅｒ２', 'New@Example.Test', 'wrong')[0], 403)
            self.assertEqual(self.register('Ｒｅａｄｅｒ２', 'New@Example.Test')[0], 200)
            self.assertEqual(self.register('reader2', 'other@example.test')[0], 409)
            self.assertEqual(self.register('distinct', 'ＮＥＷ@example.test')[0], 409)
            name = self.login('  READER2  ', 'new-reader-password')
            email = self.login('ＮＥＷ@ＥＸＡＭＰＬＥ.ＴＥＳＴ', 'new-reader-password')
            by_name = name.call('GET', '/api/auth/me')[1]
            by_email = email.call('GET', '/api/auth/me')[1]
            self.assertFalse(by_name['storage_ready'])
            self.assertEqual(by_name['user']['id'], by_email['user']['id'])
            self.assertEqual(by_name['user']['role'], 'reader')
        self.assertEqual(self.fx.remote.data, before)
        self.assertFalse(config.DB_PATH.exists())

    def test_open_registration_policy_is_persisted_for_offline_accounts(self):
        with db.connect() as c:
            integrations.save(c, {'INVITE_REQUIRED': '0', 'ACCESS_TOKEN': ''})
        self.offline()
        self.assertFalse(self.reader.call('GET', '/api/config')[1]['invitation_required'])
        self.assertEqual(self.register('openreader', 'open@example.test', '')[0], 200)
        client = self.login('OPEN@example.test', 'new-reader-password')
        self.assertFalse(client.call('GET', '/api/auth/me')[1]['storage_ready'])
        self.assertEqual(self.register('injection', 'injection@example.test', '', role='admin')[0], 400)

    def test_invalid_and_disabled_login_have_the_same_error(self):
        self.offline()
        with accounts.connect() as c:
            c.execute("UPDATE users SET disabled=1 WHERE username='Reader'")
        failures = [test_auth.Client(self.base).login(name, password)
                    for name, password in [('missing', 'reader-password'), ('Reader', 'reader-password'),
                                           ('Operator', 'wrong-password')]]
        self.assertEqual(failures, [failures[0]] * len(failures))
        self.assertEqual(failures[0][0], 401)

    def test_operator_reader_and_tokens_cannot_publish_approve_or_rollback(self):
        before = self.business_state()
        key = admin_keys.regenerate()['key']
        clients = [(self.operator, {}, 403), (self.reader, {}, 403),
                   (self.primary, {'X-Admin-Token': config.ADMIN_TOKEN}, 403),
                   (self.primary, {'X-API-Key': 'nbe_admin_' + 'x' * 43}, 401),
                   (test_auth.Client(self.base), {'Authorization': 'Bearer ' + automation.rotate_token()}, 401)]
        paths = [self.publish_path, f'/api/admin/evolution/candidates/{self.candidate_id}/approve',
                 '/api/admin/evolution/releases/1/rollback', '/api/admin/evolution/datasets/holdout',
                 '/api/admin/evolution/runs/1/retry']
        for client, headers, expected in clients:
            for path in paths:
                with self.subTest(path=path, headers=tuple(headers)):
                    status, result = client.call('POST', path, {}, headers)
                    self.assertEqual(status, expected, result)
            status, result = client.call('PUT', '/api/admin/evolution/continuous', {'enabled': True}, headers)
            self.assertEqual(status, expected, result)
        self.assertEqual(before, self.business_state())

    def test_admin_api_key_reaches_primary_admin_evolution_actions(self):
        key = admin_keys.regenerate()['key']
        client = test_auth.Client(self.base)
        status, result = client.call('POST', f'/api/admin/evolution/candidates/{self.candidate_id}/approve', {}, {'X-API-Key': key})
        self.assertEqual(status, 200, result)
        self.assertEqual(result['status'], 'approved')
        # Authorized, so the remaining checks are the ordinary business validations.
        status, result = client.call('POST', '/api/admin/evolution/releases/1/rollback', {}, {'X-API-Key': key})
        self.assertEqual(status, 400, result)

    def test_evolution_reads_require_an_admin(self):
        for client, expected in ((test_auth.Client(self.base), 401), (self.reader, 403),
                                 (test_auth.Client(self.base), 401)):
            headers = ({'Authorization': 'Bearer ' + automation.rotate_token()}
                       if client is not self.reader else {})
            for path in ('/api/admin/evolution/datasets', '/api/admin/evolution/candidates',
                         '/api/admin/evolution/releases'):
                with self.subTest(path=path, expected=expected):
                    status, result = client.call('GET', path, headers=headers)
                    self.assertEqual(status, expected, result)
        self.assertEqual(self.operator.call('GET', '/api/admin/evolution/datasets')[0], 200)

    def test_primary_session_can_publish_once_but_csrf_and_revocation_are_enforced(self):
        # Approved legacy rows without evaluation evidence can no longer publish.
        self.assertEqual(self.primary.call('POST', self.publish_path, {})[0], 400)
        with db.connect() as c:
            base = c.execute("INSERT INTO variants(kind,name,status,system_prompt) VALUES('prompt','base','approved','BASE')").lastrowid
            c.execute('UPDATE evolution_candidates SET parent_variant_id=?,status=? WHERE id=?',(base,'draft',self.candidate_id))
            pid = c.execute("INSERT INTO premises(text,source) VALUES('synthetic holdout','independent-fixture-book')").lastrowid
            ds = evolution.create_holdout(c,self.users['admin'],{'premise_ids':[pid]})['dataset']['id']
            evolution.approve_dataset(c,self.users['admin'],ds)
            with patch.object(llm,'endpoint',return_value={'base_url':'http://localhost:1','model':'synthetic'}):
                rid = evolution.start_evaluation(c,self.users['admin'],self.candidate_id,{'holdout_dataset_id':ds})
        def reply(messages, **kwargs):
            if '对两篇匿名小说' in messages[0]['content']:
                pair = json.loads(messages[1]['content'])
                return json.dumps({s:{d:4 if pair[s].startswith('候选') else 2 for d in evolution_runtime.DIMENSIONS} for s in ('A','B')})
            return ('基础' if messages[0]['content']=='BASE' else '候选')*100
        endpoint = patch.object(llm,'endpoint',return_value={'base_url':'http://localhost:1','model':'synthetic'})
        endpoint.start(); self.addCleanup(endpoint.stop)
        with patch.object(llm,'chat',side_effect=reply):
            self.assertTrue(evolution_runtime.process(rid))
        with db.connect() as c:
            evolution.approve(c,self.users['admin'],self.candidate_id)
        before = self.business_state()
        for headers in ({'X-CSRF-Token': ''}, {'Origin': 'https://other.example'}):
            self.assertEqual(self.primary.call('POST', self.publish_path, {}, headers)[0], 403)
        self.assertEqual(before, self.business_state())
        with patch.object(llm, 'chat', side_effect=AssertionError('publish must not call a model')):
            status, result = self.primary.call('POST', self.publish_path, {})
        self.assertEqual(status, 200, result)
        self.assertEqual(result['release']['released_by'], self.users['admin']['id'])
        published = self.business_state()
        self.assertEqual(self.primary.call('POST', self.publish_path, {})[0], 200)
        self.assertEqual(published, self.business_state())
        with accounts.connect() as c:
            c.execute('DELETE FROM sessions WHERE user_id=?', (self.users['admin']['id'],))
        self.assertEqual(self.primary.call('POST', self.publish_path, {})[0], 401)
        self.assertEqual(published, self.business_state())

    def test_role_changes_revoke_sessions_and_do_not_grant_primary_authority(self):
        target = '/api/admin/users/' + str(self.users['Reader']['id'])
        self.offline()
        self.assertEqual(self.operator.manage_user(target, {'role': 'admin'})[0], 403)
        self.assertEqual(self.primary.manage_user(target, {'role': 'admin'})[0], 200)
        self.assertIsNone(self.reader.call('GET', '/api/auth/me')[1]['user'])
        promoted = self.login('READER@example.test', 'reader-password')
        self.assertFalse(promoted.call('GET', '/api/auth/me')[1]['user']['can_manage_roles'])
        self.fx.remote.fail = False
        self.fx.attach()
        self.assertEqual(promoted.call('POST', self.publish_path, {})[0], 403)
        self.assertEqual(self.primary.manage_user(target, {'role': 'reader'})[0], 200)
        self.assertEqual(promoted.call('POST', self.publish_path, {})[0], 401)

    def test_shared_catalog_keeps_owner_identity_across_role_change_and_restore(self):
        payload = {'name': 'synthetic.txt', 'text': '合成书库归属文本。' * 100}
        status, own = self.reader.call('POST', '/api/user/texts', payload, self.access)
        self.assertEqual(status, 200, own)
        status, other = self.operator.call('POST', '/api/user/texts', payload, self.access)
        self.assertEqual(status, 200, other)
        self.assertNotEqual(own['id'], other['id'])
        catalog = self.primary.call('GET', '/api/admin/system/books')[1]['books']
        self.assertEqual({x['uploader']['user_id'] for x in catalog},
                         {self.users['Reader']['id'], self.users['Operator']['id']})
        backup = self.fx.remote.data
        target = '/api/admin/users/' + str(self.users['Reader']['id'])
        self.assertEqual(self.primary.manage_user(target, {'role': 'admin'})[0], 200)
        promoted = self.login('READER', 'reader-password')
        self.fx.store.restore(backup)
        status, preview = promoted.call('POST', '/api/user/books/preview', {'file_id': other['id']}, self.access)
        self.assertEqual(status, 200, preview)
        books = promoted.call('GET', '/api/user/books', headers=self.access)[1]['books']
        self.assertEqual({x['id'] for x in books}, {own['id'], other['id']})
        for book in books:
            self.assertEqual(set(book), {'id', 'name', 'size'})
        self.assertNotIn('uploader', preview)
        restored = self.primary.call('GET', '/api/admin/system/books')[1]['books']
        self.assertEqual({x['id']: x['uploader']['user_id'] for x in restored},
                         {own['id']: self.users['Reader']['id'], other['id']: self.users['Operator']['id']})

    def test_offline_blocks_business_and_publication_but_keeps_repair_page(self):
        self.offline()
        previous = self.fx.remote.data
        for method, path, body in [('POST', self.publish_path, {}),
                                   ('GET', '/api/user/books', None),
                                   ('POST', '/api/user/texts', {'name': 'x.txt', 'text': 'offline data'}),
                                   ('POST', '/api/judge', {})]:
            status, result = self.primary.call(method, path, body)
            self.assertEqual(status, 503, result)
        status, result = self.primary.call('GET', '/api/admin/system')
        self.assertEqual(status, 200, result)
        self.assertFalse(result['storage']['ready'])
        self.assertEqual(self.primary.call('GET', '/settings')[0], 200)
        self.assertEqual(self.fx.remote.data, previous)
        self.assertFalse(config.DB_PATH.exists())


if __name__ == '__main__':
    unittest.main()
