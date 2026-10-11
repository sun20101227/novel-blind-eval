"""Independent release audit: fake Drive/model wire, real accounting and local HTTP.

Run with unittest discovery -s tests -p test_release_audit_regressions.py.
No expectedFailure: an unfixed candidate must remain red.
"""
import io
import hashlib
import json
import threading
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

import test_auth
import test_auth_integration_regression as auth_fixture
import test_auto_generation as supply_fixture
import test_cloud
from novel_blind_eval import (
    config, db, drive, generation_control as control, llm,
    long_context_arena as arena, model_governance as governance,
    models, model_transport as transport, schedules, server,
)


def ledger():
    with db.read() as c:
        return [tuple(r) for r in c.execute('SELECT * FROM site_model_calls ORDER BY id')], governance.totals(c, db.now()[:10])


def unknown(task, subsystem='long_context'):
    cid, _ = governance.begin(dict(subsystem=subsystem, task_id=str(task),
                                   operation_id='audit-step', owner_id=''), 'audit-fingerprint', 100)
    governance.finish(cid, uncertain=True)
    return cid


def local_http(case):
    http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    case.addCleanup(http.server_close)
    worker = threading.Thread(target=http.serve_forever, daemon=True)
    worker.start()
    case.addCleanup(worker.join, 3)
    case.addCleanup(http.shutdown)
    return f'http://127.0.0.1:{http.server_port}'


class RetryAuthority(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(transport, 'open_request', side_effect=AssertionError('live model forbidden')))
        self.fx = auth_fixture.AuthIntegrationRegression()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()

    def new_run(self):
        with db.write(), db.connect() as c:
            return arena.create(c, dict(source='雨夜归来的信使藏着一封信。', task='继续写', turns=1,
                output_tokens=100, strategy='tail', context_limit=1200, max_calls=4,
                model_snapshot=dict(model='fixture', base_url='https://synthetic.invalid/v1')))['id']

    def test_secondary_admin_cannot_acknowledge_via_retry_or_resume(self):
        for action in ('retry', 'resume'):
            with self.subTest(action=action):
                rid = self.new_run()
                cid = unknown(rid)
                before = ledger()
                direct = f'/api/admin/model-governance/{cid}/acknowledge'
                self.assertEqual(self.fx.operator.call('POST', direct, {'acknowledge_uncertain': True})[0], 403)
                with patch.object(arena, 'start', return_value={'id': rid, 'status': 'queued'}) as start:
                    code, body = self.fx.operator.call('POST', f'/api/admin/long-context/runs/{rid}/{action}',
                                                       {'acknowledge_uncertain': True})
                    self.assertEqual(code, 403, body)
                    start.assert_not_called()
                self.assertEqual(ledger(), before)

    def test_direct_confirmation_preserves_csrf_origin_isolation_and_charges(self):
        cid, other = unknown('mine'), unknown('other')
        path = f'/api/admin/model-governance/{cid}/acknowledge'
        before = ledger()
        attempts = (
            (self.fx.primary, {}, {}, 400),
            (self.fx.primary, {'acknowledge_uncertain': True}, {'X-CSRF-Token': ''}, 403),
            (self.fx.primary, {'acknowledge_uncertain': True}, {'Origin': 'https://other.invalid'}, 403),
            (self.fx.operator, {'acknowledge_uncertain': True}, {}, 403),
            (self.fx.reader, {'acknowledge_uncertain': True}, {}, 403),
        )
        for client, body, headers, expected in attempts:
            with self.subTest(expected=expected, headers=headers, body=body):
                self.assertEqual(client.call('POST', path, body, headers)[0], expected)
                self.assertEqual(ledger(), before)
        code, body = self.fx.primary.call('POST', path, {'acknowledge_uncertain': True})
        self.assertEqual(code, 200, body)
        with db.read() as c:
            rows = {r['id']: dict(r) for r in c.execute('SELECT * FROM site_model_calls')}
        self.assertEqual(rows[cid]['status'], 'acknowledged')
        self.assertTrue(rows[cid]['acknowledged_by'])
        self.assertEqual(rows[other]['status'], 'uncertain')
        self.assertEqual(ledger()[1], before[1])
        confirmed = ledger()
        self.fx.fx.attach()
        self.assertEqual(ledger(), confirmed, 'Drive reconnect must not erase charges or other unknown requests')


class GenerationAccounting(unittest.TestCase):
    # Borrow only fixture methods, not the original tests (including their early return).
    setUpCloud = test_cloud.CloudTest.setUp
    tearDownCloud = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach
    tearDown = test_cloud.CloudTest.tearDown
    wait = supply_fixture.Supply.wait
    window = supply_fixture.Supply.window
    reply = supply_fixture.Supply.reply

    def setUp(self):
        self.enterContext(patch.object(transport, 'open_request', side_effect=AssertionError('live model forbidden')))
        supply_fixture.Supply.setUp(self)

    def test_unknown_charge_survives_reconnect_and_confirmed_retry_counts_all_steps(self):
        wid = self.window()
        with patch.object(transport, 'complete', side_effect=transport.ModelError('synthetic unknown', uncertain=True)) as failed:
            jid = schedules.run_window(wid)[0]
            self.wait(jid)
            self.assertEqual(failed.call_count, 1)
        before = ledger()
        with db.read() as c:
            cid = c.execute("SELECT id FROM site_model_calls WHERE status='uncertain'").fetchone()[0]
        with patch.object(transport, 'complete', side_effect=self.reply) as calls:
            self.assertEqual(schedules.run_window(wid), [])
            self.attach()
            self.assertEqual(ledger(), before)
            self.assertEqual(schedules.run_window(wid), [])
            calls.assert_not_called()
            base = local_http(self)
            client = test_auth.Client(base)
            self.assertEqual(client.login('admin', config.ADMIN_TOKEN)[0], 200)
            path = f'/api/admin/model-governance/{cid}/acknowledge'
            self.assertEqual(client.call('POST', path, {})[0], 400)
            self.assertEqual(client.call('POST', path, {'acknowledge_uncertain': True}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(ledger(), before)
            self.assertEqual(client.call('POST', path, {'acknowledge_uncertain': True})[0], 200)
            calls.assert_not_called()
            self.assertEqual(ledger()[1], before[1], 'Confirmation cannot refund the potentially paid request')
            self.assertEqual(self.wait(control.retry(jid))['done'], 1)
            self.assertEqual(calls.call_count, 3, 'Prepare/draft/revise must each be sent once')
        with db.read() as c:
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 4)
            self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?', (wid,)).fetchone()[0], 4)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0], 3)
            self.assertEqual(c.execute('SELECT status FROM site_model_calls WHERE id=?', (cid,)).fetchone()[0], 'acknowledged')
        finished = ledger()
        self.attach()
        self.assertEqual(ledger(), finished)

    def test_checkpointed_generation_continues_through_real_transport(self):
        replies = [
            ('准备好场景。', 'stop'),
            ('信使推开了门。' * 3 + '屋里很', 'length'),
            ('暗。窗外的风雨暂时停了。' * 20, 'stop'),
            ('信使终于找到了那封信。' * 30, 'stop'),
        ]
        requests = []
        def wire(req, *args, **kwargs):
            requests.append(json.loads(req.data))
            self.assertTrue(replies, 'Unexpected duplicate physical model request')
            content, finish = replies.pop(0)
            response = io.BytesIO(json.dumps(dict(model='synthetic', usage={'total_tokens': 7}, choices=[dict(
                message={'content': content}, finish_reason=finish)])).encode())
            response.headers = {'Content-Type': 'application/json'}
            return response
        with patch.object(transport, 'open_request', side_effect=wire):
            job = self.wait(llm.start_job(self.vid, [self.pid]))
        self.assertEqual(job['done'], 1, job)
        self.assertEqual(len(requests), 4)
        self.assertTrue(requests[2]['messages'][-2]['content'].endswith('屋里很'))
        with db.read() as c:
            rows = list(c.execute('SELECT * FROM site_model_calls'))
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r['operation'] for r in rows}), 4)
        self.assertTrue(all(r['status'] == 'succeeded' for r in rows))


class WireAndSetup(unittest.TestCase):
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def setUp(self):
        test_cloud.CloudTest.setUp(self)
        self.addCleanup(control.context)
        self.enterContext(patch.object(transport, 'open_request', side_effect=AssertionError('live model forbidden')))
        self.enterContext(patch.object(models, 'start_discovery'))
        self.attach()

    def endpoint(self, legacy):
        if legacy:
            return dict(base_url='https://synthetic.invalid/v1', key='synthetic', model='writer')
        gid = models.save_group(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic', name='audit'))['id']
        with patch.object(transport, 'discover', return_value=['writer']):
            models.discover(gid)
        with db.connect() as c:
            pid = models.bind(c, dict(group_id=gid, model='writer', protocol='openai', parameters={'stream': False}))['id']
            snapshot = models.select_snapshot(c, pid)
        return models.resolve({'model_snapshot': snapshot})

    def continue_wire(self, legacy):
        ep = self.endpoint(legacy)
        first, second = '信使推开了门。' * 8 + '屋里很', '暗。窗外的雨还没有停。' * 24
        requests = []
        def wire(req, *args, **kwargs):
            requests.append(json.loads(req.data))
            self.assertLessEqual(len(requests), 2, 'Continuation must not restart or replay a completed draft')
            response = io.BytesIO(json.dumps(dict(model='writer', usage={'total_tokens': 7}, choices=[dict(
                message={'content': first if len(requests) == 1 else second},
                finish_reason='length' if len(requests) == 1 else 'stop')])).encode())
            response.headers = {'Content-Type': 'application/json'}
            return response
        messages = [{'role': 'user', 'content': '写一章'}]
        with patch.object(transport, 'open_request', side_effect=wire), control.request_scope(
                subsystem='generation', task_id='audit-continuation', operation_id='draft'):
            text = llm.write_to_length(messages, 300, 100, ep=ep, stream=False)
            self.assertEqual(llm.write_to_length(messages, 300, 100, ep=ep, stream=False), text,
                             'Replaying the same confirmed operation must reuse both responses')
        self.assertEqual(len(requests), 2)
        self.assertIn('屋里很暗。', text)
        self.assertIn(first, text)
        self.assertEqual(requests[1]['messages'][-2], {'role': 'assistant', 'content': first})
        with db.read() as c:
            rows = list(c.execute('SELECT * FROM site_model_calls'))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r['operation'] for r in rows}), 2, 'Continuation needs a separate budget/operation identity')
        self.assertTrue(all(r['status'] == 'succeeded' for r in rows))

    def test_registered_transport_continues_and_accounts_both_requests(self):
        self.continue_wire(False)

    def test_legacy_transport_continues_and_accounts_both_requests(self):
        self.continue_wire(True)

    def test_failed_quick_setup_keeps_all_working_routes(self):
        with patch.object(transport, 'discover', return_value=['good', 'bad']):
            with patch.object(llm, 'chat', return_value='OK'):
                good = models.quick_setup(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic', model='good'))
            self.assertTrue(good['ok'], good)
            with db.read() as c:
                before = db.get_meta(c, 'model_routing')
            with patch.object(llm, 'chat', side_effect=llm.LLMError('synthetic unavailable')):
                bad = models.quick_setup(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic', model='bad'))
            self.assertFalse(bad['ok'], bad)
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'model_routing'), before)
            self.assertEqual(models.select_snapshot(c, json.loads(before)['generation'])['model'], 'good')


class PendingGoogle:
    """Drive semantics: list lag, stable generated IDs, 409, folder CAS.

    An accepted POST eventually commits even when every lookup currently says
    absent. Repeating a specified file ID cannot create a second file; repeating
    only appProperties/upload_id can. No assumptions about recovery property names.
    """
    def __init__(self):
        self.folder = {'id': 'synthetic-folder', 'etag': 'e0', 'properties': []}
        self.accepted, self.posts = {}, []
        self.generated = 0
        self.visible = False

    def call(self, url, *, method='GET', data=None, headers=None):
        path = urlsplit(url).path
        fid = path.rsplit('/', 1)[-1]
        if method == 'GET' and fid == 'generateIds':
            self.generated += 1
            out = {'ids': [f'reserved-{self.generated}']}
        elif fid == self.folder['id']:
            if method == 'PATCH':
                if headers.get('If-Match') != self.folder['etag']:
                    raise drive.Conflict('synthetic folder changed')
                properties = {p['key']: p for p in self.folder['properties']}
                properties.update({p['key']: p for p in json.loads(data)['properties']})
                self.folder.update(properties=list(properties.values()), etag=self.folder['etag'] + 'x')
            elif method != 'GET':
                raise AssertionError((method, path))
            out = self.folder
        elif method == 'POST' and 'upload' in path:
            meta = json.loads(data.split(b'\r\n\r\n', 1)[1].split(b'\r\n--', 1)[0])
            fid = meta.get('id') or f'auto-{len(self.accepted) + 1}'
            self.posts.append(fid)
            if fid in self.accepted:
                raise drive.DriveError('synthetic ID already accepted', status=409)
            self.accepted[fid] = {**meta, 'id': fid, 'md5Checksum': hashlib.md5(b'synthetic').hexdigest()}
            raise drive.DriveError('synthetic lost reply', retryable=True, uncertain=True)
        elif method == 'GET' and fid == 'files':
            out = {'files': list(self.accepted.values()) if self.visible else []}
        elif method == 'GET' and fid in self.accepted and self.visible:
            out = self.accepted[fid]
        elif method == 'GET':
            raise drive.DriveError('synthetic not yet visible', category='not_found', status=404)
        else:
            raise AssertionError((method, path))
        return json.dumps(out).encode(), {}


class DelayedDriveCreate(unittest.TestCase):
    def test_empty_lookup_does_not_prove_timed_out_create_was_absent(self):
        for kind in ('database', 'raw'):
            with self.subTest(kind=kind):
                remote = PendingGoogle()
                # New Client on the second attempt models loss of all client memory.
                for restart in range(2):
                    client = drive.Client({})
                    client.folder = remote.folder['id']
                    with patch.object(client, 'call', side_effect=remote.call), patch.object(client, '_backoff'):
                        with self.assertRaises(drive.DriveError) as caught:
                            client.create('audit-file', b'synthetic', kind)
                    self.assertTrue(caught.exception.uncertain)
                    self.assertEqual(len(remote.accepted), 1,
                                     f'Pending POSTs commit later; duplicate files after restart={restart}')
                self.assertGreaterEqual(len(remote.posts), 1)
                remote.visible = True  # The original write finally completes.
                client = drive.Client({})
                client.folder = remote.folder['id']
                sent = len(remote.posts)
                with patch.object(client, 'call', side_effect=remote.call), patch.object(client, '_backoff'):
                    made = client.create('audit-file', b'synthetic', kind)
                self.assertEqual(made['id'], next(iter(remote.accepted)))
                self.assertEqual(len(remote.posts), sent, 'Recovery must reuse the confirmed original file')


class PrimaryDriveCAS(unittest.TestCase):
    def reconcile_lost_put(self, concurrent_writer):
        client = drive.Client({})
        client.file_id, client.etag = 'audit-primary', 'confirmed-before'
        puts = []
        data = b'our confirmed candidate'
        remote = dict(id=client.file_id, etag='confirmed-after', md5Checksum=hashlib.md5(data).hexdigest())
        if concurrent_writer:
            remote.update(etag='another-writer', md5Checksum=hashlib.md5(b'another writer').hexdigest())
        def call(path, *, method='GET', data=None, headers=None):
            if method == 'PUT':
                puts.append(headers.copy())
                self.assertEqual(headers['If-Match'], 'confirmed-before')
                self.assertEqual(len(puts), 1, 'Never overwrite a later writer or resend already applied content')
                raise drive.DriveError('lost primary reply', uncertain=True, retryable=True)
            self.assertEqual(method, 'GET')
            self.assertIn('/files/audit-primary', path)
            return json.dumps(remote).encode(), {}
        with patch.object(client, 'call', side_effect=call), patch.object(client, '_backoff'):
            if concurrent_writer:
                with self.assertRaises(drive.Conflict):
                    client.save_primary(data)
                self.assertEqual(client.etag, 'confirmed-before')
            else:
                client.save_primary(data)
                self.assertEqual(client.etag, 'confirmed-after')
        self.assertEqual(len(puts), 1)

    def test_lost_reply_applied_primary_is_not_resent(self):
        self.reconcile_lost_put(False)

    def test_lost_reply_then_another_writer_is_not_overwritten(self):
        self.reconcile_lost_put(True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
