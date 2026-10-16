"""Real scheduler/HTTP progress and recovery; model output remains synthetic."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_long_context_http as fixture
from novel_blind_eval import auth, db, llm, runtime, cloud_books, long_context_tasks as tasks
from novel_blind_eval import long_context_arena as arena, blind_protocol


class ProgressJourney(unittest.TestCase):
    setUp = fixture.LongContextHttpTest.setUp
    client = fixture.LongContextHttpTest.client

    def create(self, key, **spec):
        code, data = self.admin.call('POST', '/api/admin/long-context/tasks', dict(name=key, request_key=key, enabled=True, spec=dict(source_mode='model', turns=3, **spec)))
        self.assertEqual(code, 200, data)
        return data['id']

    def get(self, sid):
        code, data = self.admin.call('GET', '/api/admin/long-context/tasks/' + sid)
        self.assertEqual(code, 200, data)
        return data

    def wait(self, sid, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            data = self.get(sid)
            if predicate(data):
                return data
            time.sleep(.03)
        self.fail(json.dumps(data, ensure_ascii=False))

    def test_blank_topic_live_stages_three_chapters_and_admin_only_content(self):
        entered, release = threading.Event(), threading.Event()
        seen = []
        def model(messages, **kw):
            seen.append(messages)
            if len(seen) == 1:
                entered.set()
                self.assertTrue(release.wait(8))
                return '私有起始素材：信使在桥边等待。'
            return '已生成第' + str(len(seen) - 1) + '章正文。'
        sid = self.create('empty-topic')
        with patch.object(llm, 'chat', side_effect=model):
            tasks.start()
            try:
                self.assertTrue(entered.wait(5))
                active = self.get(sid)
                self.assertEqual(active['execution']['state'], 'running')
                self.assertEqual(active['execution']['phase'], 'topic')
                self.assertEqual(active['progress']['completed_turns'], 0)
                release.set()
                done = self.wait(sid, lambda x: x['status'] == 'completed')
                self.assertEqual(done['progress']['completed_turns'], 3)
                self.assertEqual(done['progress']['calls'], 4)
                self.assertIsNotNone(done['last_success_at'])
            finally:
                release.set(); tasks.stop()
        path = '/api/admin/long-context/tasks/' + sid + '/content'
        self.assertEqual(self.reader.call('GET', path)[0], 403)
        code, story = self.admin.call('GET', path)
        self.assertEqual(code, 200)
        self.assertEqual([c['chapter'] for c in story['stories'][0]['chapters']], [1, 2, 3])
        self.assertNotIn('私有起始素材', json.dumps(story, ensure_ascii=False))
        self.assertNotIn('已生成第1章', json.dumps(done, ensure_ascii=False))

    def test_empty_library_explains_failure_without_model_or_fallback(self):
        with patch.object(cloud_books, 'random_shared_fragment', side_effect=auth.AuthError('公共书库暂无符合长度要求的片段', 409)), patch.object(llm, 'chat') as model:
            code, data = self.admin.call('POST', '/api/admin/long-context/tasks', dict(name='empty-library',request_key='empty-library',enabled=True,spec={'source_mode':'public_library'}))
            self.assertEqual(code, 200, data)
            tasks.start()
            try:
                failed = self.wait(data['id'], lambda x:x['status'] == 'needs_review')
            finally:
                tasks.stop()
            model.assert_not_called()
        self.assertEqual(failed['error_code'], 'source_unavailable')
        self.assertEqual(failed['execution']['state'], 'failed')
        self.assertIn('上传', failed['execution']['action'])
        self.assertTrue(failed['execution']['can_retry'])
        self.assertEqual(failed['progress']['runs'], 0)

    def test_daily_budget_and_unknown_result_are_distinct_and_retain_ledger(self):
        with patch.object(llm, 'chat', return_value='合成的起始题材。'):
            sid = self.create('daily-budget', daily_calls=1)
            tasks.start()
            try:
                waiting = self.wait(sid, lambda x:x['status'] == 'budget_wait')
            finally:
                tasks.stop()
        self.assertEqual(waiting['execution']['state'], 'budget_wait')
        self.assertEqual(waiting['error_code'], 'daily_budget')
        self.assertEqual(waiting['progress']['calls'], 1)
        self.admin.call('PUT', '/api/admin/long-context/tasks/' + sid, {'enabled':False})
        unknown = self.create('unknown')
        with patch.object(llm, 'chat', side_effect=TimeoutError('private provider payload')):
            tasks.start()
            try:
                failed = self.wait(unknown, lambda x:x['status'] == 'needs_review')
            finally:
                tasks.stop()
        self.assertTrue(failed['execution']['requires_acknowledgement'])
        self.assertNotIn('private provider payload', json.dumps(failed))
        path = '/api/admin/long-context/tasks/' + unknown + '/retry'
        self.assertIn(self.admin.call('POST', path, {})[0], (400,409))
        self.assertEqual(self.get(unknown)['progress']['calls'], 1)
        self.assertEqual(self.admin.call('POST', path, {'acknowledge_uncertain':True})[0], 200)
        self.assertEqual(self.get(unknown)['progress']['calls'], 1)

    def test_capacity_wait_during_chapter_is_retryable_without_losing_saved_work(self):
        sid = self.create('capacity-wait')
        with patch.object(llm, 'chat', side_effect=['合成选题。', runtime.Busy('capacity'), '第一章。', '第二章。', '第三章。']):
            tasks.start()
            try:
                done = self.wait(sid, lambda x:x['status'] == 'completed')
            finally:
                tasks.stop()
        self.assertEqual(done['progress']['completed_turns'], 3)
        self.assertEqual(done['progress']['calls'], 5)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM long_context_calls WHERE run_id=? AND status='not_sent'", (done['current_run'],)).fetchone()[0], 1)

    def test_direct_arena_success_and_failure_leave_no_named_worker_phase(self):
        before = dict(tasks._stages)
        for failed in (False, True):
            with self.subTest(failed=failed):
                with db.connect() as c:
                    rid = arena.create(c, dict(source='信使在雨夜归来。', turns=1,
                                              model_snapshot=blind_protocol.snapshot(llm.endpoint())))['id']
                with patch.object(llm, 'chat', side_effect=TimeoutError('synthetic') if failed else None,
                                  return_value='信使推开了门。'):
                    if failed:
                        with self.assertRaises(TimeoutError):
                            arena.run(rid)
                    else:
                        self.assertEqual(arena.run(rid)['status'], 'finished')
                self.assertEqual(tasks._stages, before, 'A completed direct run must not advertise a live named-task phase')

    def test_live_worker_storage_phase_survives_until_save_then_is_released(self):
        before = dict(tasks._stages)
        entered, release = threading.Event(), threading.Event()
        worker_ids = []
        connect = db.connect
        def slow_save():
            # Hold the actual result-save boundary after mark_phase(storage),
            # before opening the writer. Status reads stay independent.
            if threading.get_ident() in worker_ids and not entered.is_set():
                entered.set()
                if not release.wait(8):
                    raise TimeoutError('synthetic save wait')
            return connect()
        def model(*args, **kw):
            worker_ids.append(threading.get_ident())
            return '已确认的章节正文。'
        code, task = self.admin.call('POST', '/api/admin/long-context/tasks', dict(
            name='phase-storage', request_key='phase-storage', enabled=True,
            spec=dict(source_mode='manual', source='信使在雨夜归来。', turns=1)))
        self.assertEqual(code, 200, task)
        sid = task['id']
        with patch.object(llm, 'chat', side_effect=model), patch.object(db, 'connect', side_effect=slow_save):
            tasks.start()
            try:
                self.assertTrue(entered.wait(5))
                active = self.get(sid)
                self.assertEqual(active['execution']['state'], 'running')
                self.assertEqual(active['execution']['phase'], 'storage')
                self.assertEqual(active['progress']['completed_turns'], 0)
                self.assertFalse(active['execution']['model_wait_includes_response'])
                release.set()
                self.wait(sid, lambda x: x['status'] == 'completed')
            finally:
                release.set()
                tasks.stop()
        self.assertEqual(tasks._stages, before)

    def test_failed_named_worker_releases_its_phase(self):
        before = dict(tasks._stages)
        sid = self.create('phase-failure')
        with patch.object(llm, 'chat', side_effect=TimeoutError('synthetic')):
            tasks.start()
            try:
                failed = self.wait(sid, lambda x: x['status'] == 'needs_review')
                self.assertTrue(failed['execution']['requires_acknowledgement'])
            finally:
                tasks.stop()
        self.assertEqual(tasks._stages, before)
