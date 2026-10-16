"""Synthetic SSE errors, real ledgers/HTTP/scheduler; no provider or live data."""
import json
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import test_auth_integration_regression as auth_fixture
from model_budget_fixture import isolate_model_budget
from novel_blind_eval import credentials, db, llm, models, schedules
from novel_blind_eval import generation_control as control, model_governance as governance
from novel_blind_eval import long_context_arena as arena, long_context_tasks as tasks


def wire_server(case, events):
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append(body)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for item in events(body, len(seen)):
                raw = item if isinstance(item, str) else json.dumps(item)
                self.wfile.write(('data: ' + raw + '\n\n').encode())
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    case.addCleanup(http.server_close)
    case.addCleanup(http.shutdown)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{http.server_port}/v1', seen


class StreamErrors(unittest.TestCase):
    def setUp(self):
        isolate_model_budget(self)

    def test_protocol_errors_never_become_success_or_automatic_retry(self):
        current = ['openai']
        partial = {
            'openai': dict(choices=[dict(delta=dict(content='private partial'))]),
            'legacy': dict(choices=[dict(delta=dict(content='private partial'))]),
            'responses': dict(type='response.output_text.delta', delta='private partial'),
            'anthropic': dict(type='content_block_delta', delta=dict(type='text_delta', text='private partial')),
            'gemini': dict(candidates=[dict(content=dict(parts=[dict(text='private partial')]))]),
        }
        def events(body, count):
            kind = current[0]
            error = (dict(type='response.failed', response=dict(error=dict(message='private upstream')))
                     if kind == 'responses' else dict(error=dict(message='private upstream')))
            return [partial[kind], error, '[DONE]']
        base, seen = wire_server(self, events)
        for protocol in partial:
            current[0] = protocol
            ep = dict(model='gpt-6-astra', base_url=base, key='synthetic')
            if protocol != 'legacy':
                ep['protocol'] = protocol
            with self.subTest(protocol=protocol), control.request_scope(
                    subsystem='generation', task_id=protocol, operation_id='stream-error'):
                before = len(seen)
                with self.assertRaises(llm.LLMError) as caught:
                    llm.chat([], ep=ep, attempts=3, stream=True)
                self.assertTrue(caught.exception.uncertain)
                self.assertIn('流式错误', str(caught.exception))
                self.assertNotIn('private', str(caught.exception))
                with self.assertRaises(governance.Uncertain):
                    llm.chat([], ep=ep, attempts=3, stream=True)
                self.assertEqual(len(seen), before + 1)
        with db.read() as c:
            rows = list(c.execute('SELECT status,result,actual_tokens FROM site_model_calls'))
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(tuple(r) == ('uncertain', '', None) for r in rows))


class ReviewRecovery(unittest.TestCase):
    def setUp(self):
        self.fx = auth_fixture.AuthIntegrationRegression()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.addCleanup(tasks.stop)
        previous = dict(control.local.__dict__)
        control.context()
        self.addCleanup(lambda: (control.local.__dict__.clear(), control.local.__dict__.update(previous)))
        self.enterContext(patch.object(credentials, 'model_secret', return_value='synthetic'))
        self.now = datetime(2026, 10, 11, 9, 30, tzinfo=timezone.utc)
        window = schedules.current_window
        self.enterContext(patch.object(schedules, 'current_window', side_effect=lambda spec: window(spec, self.now)))
        def events(body, count):
            if count == 5:
                return [dict(choices=[dict(delta=dict(content='未确认的半章'))]),
                        dict(error=dict(message='private upstream error')), '[DONE]']
            return [dict(choices=[dict(delta=dict(content=f'已确认正文{count}：信使打开了信封。'),
                                      finish_reason='stop')], usage=dict(total_tokens=10)), '[DONE]']
        base, self.seen = wire_server(self, events)
        with db.connect() as c:
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,catalog_revision) "
                      "VALUES('stream-group','fixture',?,'openai','fake','[\"gpt-6-astra\"]',1)", (base,))
            profile = models.bind(c, dict(group_id='stream-group', model='gpt-6-astra', parameters=dict(
                stream=True, max_tokens=8000, timeout=300, temperature=.9)))
        self.schedule = dict(start='17:00', end='21:00', utc_offset=480, weekdays=list(range(7)))
        code, task = self.fx.primary.call('POST', '/api/admin/long-context/tasks', dict(
            name='合成八章对照', request_key='stream-comparison', enabled=True, spec=dict(
                source_mode='model', turns=8, strategy='full', context_limit=8000,
                output_tokens=8000, profile_id=profile['id'], memory_profile_id=profile['id'],
                max_calls=24, max_tokens=500000, daily_calls=20, daily_tokens=500000,
                schedule=self.schedule, review_policy=dict(enabled=True, strategy='rolling_summary',
                    scope='both', minimum_readers=3, max_pending=3))))
        self.assertEqual(code, 200, task)
        self.sid, self.spec = task['id'], task['spec']
        self.path = '/api/admin/long-context/tasks/' + self.sid

    def get(self):
        code, out = self.fx.primary.call('GET', self.path)
        self.assertEqual(code, 200, out)
        return out

    def state(self):
        with db.read() as c:
            return {name: [tuple(r) for r in c.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
                    for name in ('long_context_calls', 'site_model_calls', 'long_context_steps', 'long_context_runs',
                                 'long_context_reviews', 'long_context_tasks')}

    def fail_second_candidate_chapter(self):
        for _ in range(5):
            self.assertTrue(tasks.tick())
        self.assertEqual(len(self.seen), 5)
        failed = self.get()
        self.assertEqual(failed['status'], 'needs_review')
        self.assertEqual(failed['progress']['completed_turns'], 1)
        self.assertEqual(failed['execution']['current_chapter'], 2)
        review = failed['reviews'][0]
        with db.read() as c:
            self.assertEqual([c.execute('SELECT COUNT(*) FROM long_context_steps WHERE run_id=?', (r,)).fetchone()[0]
                              for r in [failed['current_run'], *review['run_ids']]], [0, 2, 1])
        return failed, review

    def test_stream_error_requires_primary_confirmation_then_reuses_both_arms(self):
        failed, review = self.fail_second_candidate_chapter()
        self.assertTrue(failed['execution']['requires_acknowledgement'])
        self.assertEqual(failed['execution']['reason_code'], 'uncertain')
        self.assertNotIn('private upstream', json.dumps(failed))
        with db.read() as c:
            self.assertEqual(arena.dashboard(c, review['run_ids'][1])['runs'][0]['failure_code'], 'uncertain_call')
            totals = governance.totals(c, db.now()[:10])
        before = self.state()
        self.fx.fx.attach()  # Reopen the confirmed Drive image, without process call ownership.
        self.assertEqual(self.state(), before)
        self.assertFalse(tasks.tick())
        for path in (self.path + '/retry', '/api/admin/long-context/reviews/' + review['review_id'] + '/resume'):
            self.assertIn(self.fx.primary.call('POST', path, {})[0], (400, 409))
            self.assertEqual(self.fx.operator.call('POST', path, {'acknowledge_uncertain': True})[0], 403)
            self.assertEqual(self.fx.reader.call('POST', path, {'acknowledge_uncertain': True})[0], 403)
            self.assertEqual(self.fx.primary.call('POST', path, {'acknowledge_uncertain': True}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(self.state(), before)
        self.assertEqual(len(self.seen), 5)
        code, _ = self.fx.primary.call('POST', self.path + '/retry', {'acknowledge_uncertain': True})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.seen), 5, 'Confirmation must not send in the HTTP request')
        with db.read() as c:
            self.assertEqual(governance.totals(c, db.now()[:10]), totals)
            self.assertEqual([r[0] for r in c.execute('SELECT status FROM site_model_calls ORDER BY rowid')],
                             ['succeeded'] * 4 + ['acknowledged'])
        self.now = datetime(2026, 10, 11, 13, 1, tzinfo=timezone.utc)  # Beijing 21:01.
        self.assertFalse(tasks.tick())
        self.assertEqual(self.get()['execution']['reason_code'], 'schedule_wait')
        self.now = datetime(2026, 10, 11, 9, 30, tzinfo=timezone.utc)
        self.assertEqual(self.fx.primary.call('PUT', self.path, {'enabled': False})[0], 200)
        self.assertFalse(tasks.tick())
        self.assertEqual(self.fx.primary.call('PUT', self.path, {'enabled': True})[0], 200)
        for _ in range(13):
            self.assertTrue(tasks.tick())
        done = self.get()
        self.assertEqual(done['status'], 'completed', done)
        self.assertEqual(done['progress']['completed_turns'], 8)
        self.assertEqual(done['progress']['calls'], 18)
        self.assertEqual(len(self.seen), 18)
        self.assertEqual(done['reviews'][0]['review_id'], review['review_id'])
        self.assertEqual(done['reviews'][0]['status'], 'awaiting_reviews')
        self.assertEqual(done['spec'], self.spec)
        self.assertEqual({request['model'] for request in self.seen}, {'gpt-6-astra'})
        after = self.state()
        self.assertEqual(after['long_context_steps'][:3], before['long_context_steps'])
        self.assertEqual(len(after['long_context_steps']), 16)
        self.assertNotIn('未确认的半章', json.dumps(after['long_context_steps'], ensure_ascii=False))
        self.assertFalse(tasks.tick())
        self.assertEqual(len(self.seen), 18)

    def test_old_rejected_stream_failure_cannot_bypass_confirmation(self):
        failed, review = self.fail_second_candidate_chapter()
        with db.connect() as c:
            c.execute("UPDATE long_context_calls SET status='rejected' WHERE status='uncertain'")
            c.execute("UPDATE site_model_calls SET status='failed' WHERE status='uncertain'")
            c.execute("UPDATE long_context_runs SET error='model_or_storage_failure' WHERE id=?", (review['run_ids'][1],))
            c.execute("UPDATE long_context_tasks SET error='stream' WHERE id=?", (self.sid,))
        before = self.state()
        self.assertTrue(self.get()['execution']['requires_acknowledgement'])
        self.assertFalse(tasks.tick())
        for path in (self.path + '/retry', '/api/admin/long-context/reviews/' + review['review_id'] + '/resume'):
            self.assertIn(self.fx.primary.call('POST', path, {})[0], (400, 409))
            self.assertEqual(self.state(), before)
        self.assertEqual(self.fx.primary.call('POST', self.path + '/retry', {'acknowledge_uncertain': True})[0], 200)
        self.assertEqual(len(self.seen), 5)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM long_context_calls ORDER BY id DESC LIMIT 1').fetchone()[0], 'acknowledged')
            self.assertEqual(c.execute('SELECT status FROM site_model_calls ORDER BY rowid DESC LIMIT 1').fetchone()[0], 'failed')
        self.assertTrue(tasks.tick())
        self.assertEqual(len(self.seen), 6)
        self.assertEqual(self.state()['long_context_steps'][:3], before['long_context_steps'])


if __name__ == '__main__':
    unittest.main()
