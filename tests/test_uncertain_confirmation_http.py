"""Unknown-result consent has one authority across HTTP recovery entry points."""
import json
import threading
import unittest
import uuid
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, admin_keys, auth, automation, blind_protocol
from novel_blind_eval import config, credentials, db, llm, model_governance as governance
from novel_blind_eval import model_transport, recovery_jobs, server
from novel_blind_eval import long_context_arena as arena, long_context_tasks as tasks
from novel_blind_eval import long_context_supply as supply


class ConfirmationChecks:
    cloud_mode = False

    def setUp(self):
        self.fx = test_cloud.CloudTest() if self.cloud_mode else test_auth.AccountTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        if self.cloud_mode:
            self.fx.attach()
            http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
            self.addCleanup(http.server_close)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(http.shutdown)
            self.base = f'http://127.0.0.1:{http.server_port}'
        else:
            self.base = self.fx.base
            self.enterContext(patch.object(credentials, 'path',
                return_value=config.DB_PATH.with_name('credentials.json')))
        self.enterContext(patch.object(config, 'RATE_LIMIT_PER_MIN', 100000))
        with (accounts.connect() if self.cloud_mode else db.connect()) as c:
            auth.create_user(c, 'operator', 'operator@example.test', 'operator-password', role='admin', verified=True)
            auth.create_user(c, 'reader', 'reader@example.test', 'reader-password', verified=True)
        self.primary = self.login('admin', 'test-token' if self.cloud_mode else 'admin')
        self.operator = self.login('operator', 'operator-password')
        self.reader = self.login('reader', 'reader-password')
        self.anonymous = test_auth.Client(self.base)
        self.key = admin_keys.regenerate()['key']
        self.external = {'Authorization': 'Bearer ' + automation.rotate_token()}
        self.ep = dict(model='synthetic', base_url='http://localhost:1/v1', key='synthetic-key')
        self.enterContext(patch.object(llm, 'endpoint', return_value=self.ep))
        self.wire = self.enterContext(patch.object(model_transport, 'open_request',
            side_effect=AssertionError('HTTP authority tests must not call a model')))
        self.chat = self.enterContext(patch.object(llm, 'chat',
            side_effect=AssertionError('HTTP authority tests must not generate text')))
        self.run_start = self.enterContext(patch.object(arena, 'start',
            side_effect=lambda rid: {'id': rid, 'status': 'queued'}))
        self.job_start = self.enterContext(patch.object(llm, 'start_job', return_value=987654))
        self.recovery_start = self.enterContext(patch.object(recovery_jobs, 'start', return_value={'status': 'checking'}))

    def login(self, name, password):
        client = test_auth.Client(self.base)
        code, body = client.login(name, password)
        self.assertEqual(code, 200, body)
        return client

    def ledger(self, subsystem, task):
        cid, _ = governance.begin(dict(subsystem=subsystem, task_id=str(task),
            operation_id=uuid.uuid4().hex, owner_id=''), 'synthetic', 100)
        governance.finish(cid, uncertain=True)
        return cid

    def targets(self, unknown=True):
        """Use real task state; only worker admission is stubbed."""
        key = uuid.uuid4().hex
        with db.write(), db.connect() as c:
            run = arena.create(c, dict(source='雨夜里的信使收到新信。', task='继续写',
                turns=1, output_tokens=100, strategy='tail', context_limit=1200,
                max_calls=4, split='training', model_snapshot=blind_protocol.snapshot(self.ep)))['id']
            task = tasks.save(c, dict(name=key, request_key=key, enabled=True,
                spec=dict(source_mode='manual', source='信使在门前等候回音。', turns=1, output_tokens=100)))
            def descriptor(name):
                item = dict(id=name, revision='1', prompt=name + '写出具体行动。')
                return dict(item, fingerprint=blind_protocol.digest(item))
            review = supply.request_review(c, dict(request_key=key, baseline=descriptor('base'),
                candidate=descriptor('candidate'), source='走过桥后，信使打开信封。', source_authorized=True,
                task='继续写', split='training', turns=1, output_tokens=100,
                model_snapshot=blind_protocol.snapshot(self.ep)))
            job = c.execute("INSERT INTO jobs(status,request) VALUES('paused',?)",
                (json.dumps(dict(variant_id=1, premise_ids=[1])),)).lastrowid
            c.execute("INSERT INTO generation_runs(id,variant_id,premise_id,fingerprint,status,last_job_id) "
                "VALUES(?,1,1,?,'paused',?)", (key, key, job))
            if self.cloud_mode:
                c.execute("INSERT INTO automation_inputs(id,request_key,digest,file_id,source_id,title,options,profile,status) "
                    "VALUES(?,?,?,'synthetic','synthetic','synthetic','{}',?,'paused')",
                    (key, key, key, json.dumps(automation.current_profile())))
                if unknown:
                    c.execute("INSERT INTO automation_calls(input_id,round,stage,status) VALUES(?,1,'draft','uncertain')", (key,))
        named_run = tasks.create_run(task['id'])
        with db.write(), db.connect() as c:
            c.execute('INSERT INTO long_context_task_reviews(preparation_run,task_id,review_id) VALUES(?,?,?)',
                (named_run, task['id'], review['review_id']))
            for rid in [run, named_run, *review['run_ids']]:
                c.execute("UPDATE long_context_runs SET status='paused' WHERE id=?", (rid,))
                if unknown:
                    c.execute("INSERT INTO long_context_calls(run_id,turn,status,reserved_tokens,prompt) VALUES(?,0,'uncertain',100,'synthetic')", (rid,))
            if unknown:
                c.execute("INSERT INTO model_calls(id,run_id,request_hash,job_id,status) VALUES(?,?,?,?,'uncertain')", (key, key, key, job))
        ack = {'acknowledge_uncertain': unknown}
        rows = [
            (f'/api/admin/long-context/runs/{run}/retry', ack, [('long_context', run)]),
            (f'/api/admin/long-context/runs/{run}/resume', ack, [('long_context', run)]),
            (f'/api/admin/long-context/tasks/{task["id"]}/retry', ack,
                [('long_context', rid) for rid in [named_run, *review['run_ids']]]),
            (f'/api/admin/long-context/reviews/{review["review_id"]}/resume', ack,
                [('long_context', rid) for rid in review['run_ids']]),
            (f'/api/admin/jobs/{job}/resume', {'confirm_retry': unknown}, [('generation', key)]),
        ]
        if self.cloud_mode:
            rows.append((f'/api/admin/automation/texts/{key}/retry', {'confirm_retry': unknown}, [('automation', key)]))
        call_ids = {}
        for _, _, scopes in rows:
            for subsystem, tid in scopes:
                if unknown and (subsystem, tid) not in call_ids:
                    call_ids[subsystem, tid] = self.ledger(subsystem, tid)
        return [(path, body, [call_ids[scope] for scope in scopes] if unknown else []) for path, body, scopes in rows]

    def state(self):
        with db.read() as c:
            return {table: [tuple(r) for r in c.execute('SELECT * FROM ' + table + ' ORDER BY 1')]
                for table in ('site_model_calls', 'model_calls', 'generation_runs', 'jobs',
                    'long_context_calls', 'long_context_runs', 'long_context_tasks', 'long_context_reviews',
                    'automation_inputs', 'automation_calls')}

    def test_denied_actors_cannot_acknowledge_or_launch_through_any_entry(self):
        rows = self.targets()
        cid = rows[0][2][0]
        rows.extend([
            (f'/api/admin/model-governance/{cid}/acknowledge', {'acknowledge_uncertain': True}, []),
            ('/api/admin/recovery', {'request_id': 'authority-test', 'job_ids': [1], 'confirm_retry': True}, []),
            # management currently accepts suffixes; they must not bypass the guard.
            (next(p for p, _, _ in rows if '/jobs/' in p) + '/extra', {'confirm_retry': True}, []),
        ])
        before = self.state()
        actors = [(self.operator, {}), (self.reader, {}),
            (self.anonymous, {'X-Admin-Token': config.ADMIN_TOKEN}),
            (self.primary, {'X-CSRF-Token': ''}), (self.primary, {'Origin': 'https://other.example'})]
        for client, headers in actors:
            for path, body, _ in rows:
                with self.subTest(path=path, actor=client is self.operator, headers=tuple(headers)):
                    code, response = client.call('POST', path, body, headers)
                    self.assertEqual(code, 403, response)
                    self.assertEqual(self.state(), before)
        if self.cloud_mode:
            path = next(p for p, _, _ in rows if '/automation/' in p).replace('/api/admin/automation/', '/api/automation/v1/')
            # An external automation token cannot gain consent authority from a cookie or admin key.
            for client, headers, expected in [(self.anonymous, self.external, 403), (self.primary, self.external, 403),
                                    (self.anonymous, dict(self.external, **{'X-API-Key': self.key}), 401)]:
                with self.subTest(external=True, cookie=client is self.primary, headers=tuple(headers)):
                    self.assertEqual(client.call('POST', path, {'confirm_retry': True}, headers)[0], expected)
                    self.assertEqual(self.state(), before)
        self.run_start.assert_not_called()
        self.job_start.assert_not_called()
        self.recovery_start.assert_not_called()
        self.chat.assert_not_called()
        self.wire.assert_not_called()

    def test_primary_and_admin_api_key_acknowledge_only_target_and_keep_budget(self):
        for client, headers in ((self.primary, {}), (self.anonymous, {'X-API-Key': self.key})):
            rows = self.targets()
            unrelated = self.ledger('manual', uuid.uuid4().hex)
            for path, body, ids in rows:
                with self.subTest(path=path, api_key=bool(headers)):
                    with db.read() as c:
                        budget = tuple(c.execute('SELECT COUNT(*),SUM(reserved_tokens) FROM site_model_calls').fetchone())
                    code, response = client.call('POST', path, body, headers)
                    self.assertEqual(code, 200, response)
                    with db.read() as c:
                        for cid in ids:
                            self.assertEqual(c.execute('SELECT status FROM site_model_calls WHERE id=?', (cid,)).fetchone()[0], 'acknowledged')
                        self.assertEqual(c.execute('SELECT status FROM site_model_calls WHERE id=?', (unrelated,)).fetchone()[0], 'uncertain')
                        self.assertEqual(tuple(c.execute('SELECT COUNT(*),SUM(reserved_tokens) FROM site_model_calls').fetchone()), budget)
            code, response = client.call('POST', f'/api/admin/model-governance/{unrelated}/acknowledge',
                {'acknowledge_uncertain': True}, headers)
            self.assertEqual(code, 200, response)
            code, response = client.call('POST', '/api/admin/recovery',
                {'request_id': 'authority-test', 'job_ids': [1], 'confirm_retry': True}, headers)
            self.assertEqual(code, 200, response)
        self.assertEqual(self.recovery_start.call_count, 2)
        self.chat.assert_not_called()
        self.wire.assert_not_called()

    def test_ordinary_admin_and_automation_token_keep_unconfirmed_operations(self):
        for path, body, _ in self.targets(unknown=False):
            code, response = self.operator.call('POST', path, body)
            # Ordinary generation resume always requires explicit consent.
            self.assertEqual(code, 400 if '/jobs/' in path else 200, response)
            if '/automation/' in path:
                pause = path.removesuffix('retry') + 'pause'
                self.assertEqual(self.operator.call('POST', pause, {})[0], 200)
                external = path.replace('/api/admin/automation/', '/api/automation/v1/')
                self.assertEqual(self.anonymous.call('POST', external, {}, self.external)[0], 200)
        code, response = self.operator.call('POST', '/api/admin/recovery', {'request_id': 'safe-recovery'})
        self.assertEqual(code, 200, response)
        self.recovery_start.assert_called_once_with({'request_id': 'safe-recovery'})
        self.chat.assert_not_called()
        self.wire.assert_not_called()


class LocalConfirmation(ConfirmationChecks, unittest.TestCase):
    pass


class DriveConfirmation(ConfirmationChecks, unittest.TestCase):
    cloud_mode = True

    def test_recovery_confirmation_checks_host_authority_during_drive_outage(self):
        self.fx.store.error = 'Synthetic Drive outage'
        with patch.object(db, 'read', side_effect=AssertionError('business DB accessed')), \
                patch.object(db, 'connect', side_effect=AssertionError('Drive writer accessed')):
            for client, headers, expected in ((self.operator, {}, 403), (self.primary, {}, 200),
                    (self.anonymous, {'X-API-Key': self.key}, 200)):
                with self.subTest(expected=expected, api_key=bool(headers)):
                    code, response = client.call('POST', '/api/admin/recovery',
                        {'request_id': 'offline-confirmation', 'job_ids': [1], 'confirm_retry': True}, headers)
                    self.assertEqual(code, expected, response)
        self.assertEqual(self.recovery_start.call_count, 2)


if __name__ == '__main__':
    unittest.main()
