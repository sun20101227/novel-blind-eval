import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, llm, models, runtime, generation_control as control
from novel_blind_eval import long_context_arena as lc, long_context_tasks as tasks


class NamedTasksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'tasks.db'))
        self.ep = dict(model='fixture', base_url='http://localhost:1/v1', key='synthetic-secret')
        self.enterContext(patch.object(llm, 'endpoint', return_value=self.ep))
        db.init()
        self.addCleanup(tasks.stop)

    def create(self, key='one', **spec):
        with db.connect() as c:
            return tasks.save(c, dict(name=key, request_key=key, enabled=True,
                                     spec=dict(source_mode='manual', source='雨夜里她收到一封信。', turns=2, output_tokens=100, **spec)))

    def get(self, sid):
        with db.connect() as c:
            return tasks.get(c, sid)

    def action(self, sid, method='PUT', body=None, suffix=None):
        with db.connect() as c:
            return tasks.handle(c, method, ['tasks', sid] + ([suffix] if suffix else []), body or {})

    def test_named_crud_idempotency_and_non_destructive_upgrade(self):
        with db.connect() as c:
            db.set_meta(c, 'automation_settings', json.dumps(dict(enabled=True, daily_calls=73)))
        one = self.create()
        self.assertEqual(self.create()['id'], one['id'])
        with self.assertRaisesRegex(tasks.Error, '请求键'):
            self.create(max_runs=2)
        two = self.create('two')
        self.assertNotEqual(one['id'], two['id'])
        db.init(); db.init()
        with db.connect() as c:
            self.assertEqual(json.loads(db.get_meta(c, 'automation_settings'))['daily_calls'], 73)
            self.assertEqual(tasks.limits(c)['daily_calls'], 73)
            self.assertEqual(len(tasks.handle(c, 'GET', ['tasks'], {})['tasks']), 2)
        self.assertEqual(self.action(one['id'], body={'name': '新名字'})['name'], '新名字')
        self.action(one['id'], method='DELETE')
        with db.connect() as c:
            self.assertEqual(len(tasks.handle(c, 'GET', ['tasks'], {})['tasks']), 1)
        self.assertEqual(self.get(two['id'])['status'], 'waiting')
        self.assertNotIn('synthetic-secret', json.dumps(one))

    def test_fair_steps_multiple_tasks_and_restart_no_extra_cycle(self):
        first, second = self.create('first'), self.create('second')
        with patch.object(llm, 'chat', return_value='随后她走向旧宅。') as chat:
            tasks.tick(); tasks.tick()
            self.assertEqual(chat.call_count, 2)
            self.assertEqual([self.get(t['id'])['progress']['completed_turns'] for t in (first, second)], [1, 1])
            tasks.tick(); tasks.tick()
            self.assertEqual(chat.call_count, 4)
            for task in (first, second):
                self.assertEqual(self.get(task['id'])['status'], 'completed')
            with db.connect() as c:
                c.execute("UPDATE long_context_tasks SET status='running',next_due=0 WHERE id=?", (first['id'],))
            tasks.tick()
            self.assertEqual(chat.call_count, 4)
            self.assertEqual(self.get(first['id'])['progress']['runs'], 1)

    def test_model_topic_optional_and_real_worker_finishes(self):
        with db.connect() as c:
            task = tasks.save(c, dict(name='自动选题', request_key='topic', enabled=True,
                                     spec=dict(source_mode='model', turns=1, output_tokens=100)))
        with patch.object(llm, 'chat', side_effect=['原创奇幻题材：信使与失踪的天空。', '第一章，信使抬头。']) as chat:
            tasks.start()
            try:
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline and self.get(task['id'])['status'] != 'completed':
                    time.sleep(.02)
                self.assertEqual(self.get(task['id'])['status'], 'completed', self.get(task['id']))
            finally:
                tasks.stop()
        self.assertEqual(chat.call_count, 2)
        with db.connect() as c:
            self.assertEqual([r[0] for r in c.execute('SELECT turn FROM long_context_calls ORDER BY id')], [-1, 0])
            self.assertIn('失踪的天空', json.loads(c.execute('SELECT request FROM long_context_runs').fetchone()[0])['source'])

    def test_unknown_request_stops_until_explicit_ack_and_budget_is_retained(self):
        task = self.create()
        with patch.object(llm, 'chat', side_effect=TimeoutError()) as chat:
            tasks.tick(); tasks.tick()
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.get(task['id'])['status'], 'needs_review')
        with self.assertRaisesRegex(ValueError, '未确认'):
            self.action(task['id'], 'POST', suffix='retry')
        self.action(task['id'], 'POST', {'acknowledge_uncertain': True}, 'retry')
        with patch.object(llm, 'chat', return_value='再次确认后得到的正文。') as chat:
            tasks.tick(); tasks.tick()
        self.assertEqual(chat.call_count, 2)
        self.assertEqual(self.get(task['id'])['progress']['calls'], 3)

    def test_restart_reuses_paid_topic_and_chapter_before_step_save(self):
        with db.connect() as c:
            task = tasks.save(c, dict(name='自动', request_key='paid', enabled=True, spec={'source_mode': 'model', 'turns': 1}))
        rid = tasks.create_run(task['id'])
        with db.connect() as c:
            c.execute("INSERT INTO long_context_calls(run_id,turn,status,reserved_tokens,prompt,response,created_at) VALUES(?,-1,'succeeded',1000,'p','已确认的原创素材。',?)", (rid, db.now()))
        with patch.object(llm, 'chat') as chat:
            tasks.tick()
            with db.connect() as c:
                c.execute("UPDATE long_context_runs SET status='running' WHERE id=?", (rid,))
                c.execute("INSERT INTO long_context_calls(run_id,turn,status,reserved_tokens,prompt,response,created_at) VALUES(?,0,'succeeded',1000,'p','已确认的章节。',?)", (rid, db.now()))
            tasks.tick()
        chat.assert_not_called()
        self.assertEqual(self.get(task['id'])['status'], 'completed')

    def test_daily_shared_budget_is_not_multiplied_by_task_count(self):
        first, second = self.create('one'), self.create('two')
        with db.connect() as c:
            tasks.limits(c, dict(daily_calls=1, daily_tokens=100000))
        with patch.object(llm, 'chat', return_value='一章正文。') as chat:
            tasks.tick(); tasks.tick(); tasks.tick()
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.get(second['id'])['status'], 'budget_wait')
        # Model reservation survives restart; UTC next day gets a new daily allowance.
        with db.connect() as c:
            c.execute("UPDATE long_context_calls SET created_at='2000-01-01'")
            c.execute('UPDATE long_context_tasks SET next_due=0')
        with patch.object(llm, 'chat', return_value='次日的一章。') as chat:
            tasks.tick()
        self.assertEqual(chat.call_count, 1)

    def test_independent_frozen_models_and_durable_single_flight(self):
        snapshots = {'alpha': dict(self.ep, model='alpha'), 'beta': dict(self.ep, model='beta')}
        for snap in snapshots.values():
            snap.pop('key')
        with patch.object(tasks.blind_protocol, 'profile_snapshot', side_effect=lambda c, pid: snapshots[pid]):
            first = self.create('alpha', profile_id='alpha')
            second = self.create('beta', profile_id='beta')
        entered, release = threading.Event(), threading.Event()
        def chat(*args, **kwargs):
            entered.set()
            release.wait(3)
            return '模型分别续写正文。'
        with patch.object(tasks.blind_protocol, 'resolve', side_effect=lambda snap: dict(snap, key='fixture')), patch.object(llm, 'chat', side_effect=chat) as model:
            worker = threading.Thread(target=tasks.tick)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(tasks.tick())
            finally:
                release.set()
                worker.join(3)
            tasks.tick()
        self.assertEqual({call.kwargs['ep']['model'] for call in model.call_args_list}, {'alpha', 'beta'})
        self.assertEqual([self.get(t['id'])['progress']['calls'] for t in (first, second)], [1, 1])

    def test_run_budget_does_not_reset_on_retry(self):
        task = self.create(max_calls=1)
        with patch.object(llm, 'chat', return_value='一章正文。') as chat:
            tasks.tick(); tasks.tick()
            self.assertEqual(self.get(task['id'])['status'], 'needs_review')
            self.action(task['id'], 'POST', suffix='retry')
            tasks.tick()
            self.assertEqual(chat.call_count, 1)

    def test_pause_while_waiting_for_model_slot_prevents_send(self):
        task = self.create()
        self.enterContext(patch.object(config, 'LLM_CONCURRENCY', 1))
        with patch.object(llm, '_legacy_chat') as send:
            with models.slot():
                worker = threading.Thread(target=tasks.tick)
                worker.start()
                try:
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline and self.get(task['id'])['progress']['calls'] == 0:
                        time.sleep(.01)
                    self.assertEqual(self.get(task['id'])['progress']['calls'], 1)
                    self.action(task['id'], body={'enabled': False})
                finally:
                    pass
            worker.join(3)
            self.assertFalse(worker.is_alive())
            send.assert_not_called()
        self.assertEqual(self.get(task['id'])['status'], 'paused')
        self.action(task['id'], body={'enabled': True})
        with patch.object(llm, 'chat', return_value='恢复正文。') as chat:
            tasks.tick()
        self.assertEqual(chat.call_count, 1)

    def test_config_change_and_pool_saturation_never_bypass_checks(self):
        task = self.create()
        with patch.object(runtime.Pool, 'reserve', side_effect=runtime.Busy('full')):
            with self.assertRaises(runtime.Busy):
                tasks.tick()
        self.assertIsNone(self.get(task['id'])['current_run'])
        with patch.object(llm, 'endpoint', return_value=dict(self.ep, model='changed')), patch.object(llm, 'chat') as chat:
            tasks.tick()
        chat.assert_not_called()
        with self.assertRaisesRegex(tasks.Error, '本轮未完成'):
            self.action(task['id'], body={'spec': {'source_mode': 'model'}})

    def test_library_selection_and_holdout_exclusion(self):
        from novel_blind_eval import cloud_books, blind_protocol
        protected = '已经封存的评测书籍独有内容。'
        with db.connect() as c:
            lc.create(c, dict(source=protected, model_snapshot=blind_protocol.snapshot(self.ep), split='evaluation'))
            task = tasks.save(c, dict(name='书库', request_key='library', enabled=True, spec={'source_mode': 'public_library'}))
        def choose(seed, maximum, eligible):
            self.assertFalse(eligible(dict(content=protected)))
            # A different fragment of a book used for evaluation is also excluded.
            with db.connect() as c:
                row = c.execute('SELECT id,request FROM long_context_runs WHERE source_digest=?', (lc._digest(protected),)).fetchone()
                req = json.loads(row['request'])
                req['source_evidence'] = dict(file_id='sealed-book', source_hash='sealed-hash')
                c.execute('UPDATE long_context_runs SET request=? WHERE id=?', (json.dumps(req), row['id']))
            self.assertFalse(eligible(dict(content='与封存片段完全不同的一章。', file_id='sealed-book')))
            self.assertFalse(eligible(dict(content='改名副本的另一个章节。', file_id='renamed', source_hash='sealed-hash')))
            self.assertTrue(eligible(dict(content='公共书库中的另一部合法小说。')))
            return dict(content='公共书库中的另一部合法小说。', file_id='public-id', source_hash='fixture', seed=seed)
        with patch.object(cloud_books, 'random_shared_fragment', side_effect=choose), patch.object(llm, 'chat', return_value='续写正文。'):
            tasks.tick()
        with db.connect() as c:
            req = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (self.get(task['id'])['current_run'],)).fetchone()[0])
        self.assertEqual(req['source_evidence']['file_id'], 'public-id')
        with db.connect() as c:
            row = c.execute('SELECT id,request FROM long_context_runs WHERE source_digest=?', (lc._digest(protected),)).fetchone()
            sealed = json.loads(row['request'])
            sealed['source_evidence'] = dict(file_id='public-id')
            c.execute('UPDATE long_context_runs SET request=? WHERE id=?', (json.dumps(sealed), row['id']))
        with patch.object(llm, 'chat') as chat:
            tasks.tick()
        chat.assert_not_called()
        self.assertEqual(self.get(task['id'])['status'], 'needs_review')

    def test_schedule_window_and_archive_prevent_calls(self):
        task = self.create(schedule=dict(utc_offset=480, weekdays=[0], start='22:00', end='23:00'))
        with patch.object(tasks.schedules, 'current_window', return_value=None), patch.object(llm, 'chat') as chat:
            self.assertFalse(tasks.tick())
        self.action(task['id'], 'DELETE')
        with patch.object(llm, 'chat') as chat:
            self.assertFalse(tasks.tick())
        chat.assert_not_called()


class NamedTaskHttpTest(unittest.TestCase):
    from test_long_context_http import LongContextHttpTest as _Fixture
    setUp = _Fixture.setUp
    client = _Fixture.client

    def test_admin_crud_reader_denial_and_old_run_cannot_bypass_task_control(self):
        root = '/api/admin/long-context/tasks'
        body = dict(name='后台长篇', request_key='http-one', enabled=False, spec={'source_mode': 'model'})
        self.assertEqual(self.reader.call('POST', root, body)[0], 403)
        code, task = self.admin.call('POST', root, body)
        self.assertEqual(code, 200, task)
        self.assertEqual(self.admin.call('POST', root, body)[1]['id'], task['id'])
        self.assertEqual(len(self.admin.call('GET', root)[1]['tasks']), 1)
        self.assertEqual(self.admin.call('PUT', root + '/' + task['id'], {'enabled': True})[0], 200)
        rid = tasks.create_run(task['id'])
        self.assertEqual(self.admin.call('POST', f'/api/admin/long-context/runs/{rid}/resume', {})[0], 409)
        self.assertEqual(self.admin.call('DELETE', root + '/' + task['id'], {})[0], 200)
        self.assertEqual(self.admin.call('GET', root)[1]['tasks'], [])


class NamedTaskDriveTest(unittest.TestCase):
    def test_drive_checkpoint_reconnect_keeps_paid_results_and_old_config(self):
        import test_cloud
        fx = test_cloud.CloudTest()
        fx.setUp()
        self.addCleanup(fx.tearDown)
        fx.attach()
        ep = dict(model='fixture', base_url='http://localhost:1/v1', key='fixture')
        with patch.object(llm, 'endpoint', return_value=ep):
            with db.connect() as c:
                task = tasks.save(c, dict(name='Drive任务', request_key='drive', enabled=True,
                                         spec={'source_mode': 'model', 'turns': 1}))
            with patch.object(llm, 'chat', side_effect=['原创科幻开篇。', '下一章正文。']) as chat:
                tasks.tick()
                fx.attach()
                tasks.tick()
                fx.attach()
                tasks.tick()
            self.assertEqual(chat.call_count, 2)
            with db.connect() as c:
                self.assertEqual(tasks.get(c, task['id'])['status'], 'completed')
                self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 2)
        self.assertEqual(fx.store.active_tasks, 0)
