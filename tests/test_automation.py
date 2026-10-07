"""Protocol and full learning loop with fake Drive and bounded model stubs."""
import json
import threading
import time
import urllib.error
import urllib.request
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import automation as auto, cloud, config, credentials, db, drive, experiments, llm, server


class AutomationTest(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest()
        self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        p = patch.multiple(config, EXCERPT_CHARS=100, CONT_MAX_CHARS=600, CHAPTER_CHARS=200,
                           LLM_MODEL='stub', LLM_API_KEY='synthetic-model-key', LLM_BASE_URL='http://localhost:1/v1')
        p.start(); self.addCleanup(p.stop)
        self.original = '原文秘密标记。墙角的竹篮落了一层灰，他推开门，听见厨房里的水声。' * 15
        self.final = '夜风掀起纸灯，老人用衣袖拢住火苗，沿桥走向对岸。卖茶人招手叫住他，将一只碗塞进他手中。' * 15
        self.payload = dict(text=self.original, title='测试书', source_id='test:book1', source_kind='human', max_rounds=2, min_readers=3)
        auto.update_settings(dict(enabled=True, daily_calls=100))
        self.prompts = []

    def model(self, messages, **kwargs):
        self.prompts.append((messages, kwargs))
        instruction = messages[0]['content']
        if '分析小说片段' in instruction:
            return json.dumps(dict(beats='第三人称。一个人回家后听见水声。', style='让行动推动场景，保持具体细节。'), ensure_ascii=False)
        if '比较参考原文' in instruction or '根据有效真人盲评反馈' in instruction:
            return json.dumps(dict(system_prompt='你是小说作者。以人物行动推动事件。', final_prefix='用具体细节表达情绪。', rationale='减少解释句。'), ensure_ascii=False)
        return self.final

    def submit(self, **changes):
        return auto.submit({**self.payload, **changes}, 'upload-test-1')['id']

    def finish(self, sid):
        with patch.object(llm, 'chat', side_effect=self.model):
            self.assertTrue(auto.tick())
        result = auto.status(sid, True)
        self.assertEqual(result['status'], 'waiting', result)
        return result

    def votes(self, sid, fast=0, quality='issued-v1', count=3, marker='feedback-private'):
        r = auto.status(sid)
        tid = next(o['text_id'] for o in r['outputs'] if o['round'] == r['round'])
        original = r['items'][0]['original_id']
        with db.connect() as c:
            for i in range(count):
                pid = f'reader-{r["round"]}-{fast}-{quality}-{i}'
                c.execute('INSERT OR IGNORE INTO participants(id) VALUES(?)', (pid,))
                c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,seconds,fast,quality_source,comment,created_at) VALUES(?,?,?,?, 'a',30,?,?,?,?)",
                          (pid, r['items'][0]['premise_id'], original, tid, fast, quality, marker, db.now()))

    def test_pipeline_publishes_only_final_and_records_prompt_and_usage(self):
        sid = self.submit()
        r = self.finish(sid)
        self.assertEqual(r['calls'], 4)
        self.assertEqual(len(r['outputs']), 1)
        self.assertEqual(len(r['steps']), 4)
        last = json.dumps(self.prompts[-1][0], ensure_ascii=False)
        self.assertNotIn('原文秘密标记', last)
        self.assertNotIn(self.final, last)
        self.assertIn('具体细节', last)
        self.assertTrue(all(options['attempts'] == 1 for _, options in self.prompts))
        with db.connect() as c:
            pair = c.execute('SELECT active,content,full_content FROM texts WHERE premise_id=?', (r['items'][0]['premise_id'],)).fetchall()
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(t['active'] for t in pair))
            self.assertIn(experiments.book_key(self.payload['title']), {x[0] for x in c.execute('SELECT book FROM book_usage')})
        self.assertFalse(config.DB_PATH.exists())
        self.assertFalse(list(self.fx.root.rglob('*.txt')))
        self.assertEqual(auto.status(sid)['estimated_initial_calls'], 4)

    def test_idempotency_aliases_conflict_and_parallel_upload(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.submit())) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join(5)
        self.assertEqual(len(results), 4)
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(len(self.fx.remote.files), 1)
        second = auto.submit(self.payload, 'upload-alias-2')
        self.assertEqual(second['id'], results[0])
        with self.assertRaises(auto.Error) as caught:
            auto.submit({**self.payload, 'genre':'changed'}, 'upload-alias-2')
        self.assertEqual(caught.exception.status, 409)

    def test_resume_after_model_failure_and_drive_reconnect(self):
        sid = self.submit()
        outputs = [self.model([{'content':'分析小说片段'}]), self.final, llm.LLMError('private upstream response')]
        with patch.object(llm, 'chat', side_effect=outputs): auto.tick()
        self.assertEqual(auto.status(sid)['status'], 'failed')
        self.assertNotIn('private upstream response', auto.status(sid)['message'])
        self.fx.attach()
        auto.action(sid, 'retry')
        r = self.finish(sid)
        self.assertEqual(len(self.prompts), 3)  # one fixture construction, then only prompt + final
        self.assertEqual(r['calls'], 5)
        with patch.object(llm, 'chat') as called:
            self.assertFalse(auto.tick())
            called.assert_not_called()

    def test_copy_rejection_is_retryable_without_republishing(self):
        sid = self.submit()
        def copying(messages, **kwargs):
            if messages[0]['content'].startswith('你是小说作者'):
                return self.original
            return self.model(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=copying): auto.tick()
        r = auto.status(sid)
        self.assertEqual(r['status'], 'failed')
        self.assertEqual(r['outputs'], [])
        self.assertNotIn('final-0', [s['stage'] for s in r['steps']])
        with db.connect() as c:
            self.assertFalse(c.execute('SELECT active FROM texts WHERE id=?', (r['items'][0]['original_id'],)).fetchone()[0])
        auto.action(sid, 'retry'); self.finish(sid)

    def test_reader_feedback_creates_new_version_and_stops_at_cap(self):
        sid = self.submit(); first = self.finish(sid)
        self.votes(sid, fast=1, marker='FAST_SECRET')
        self.votes(sid, quality='legacy', marker='LEGACY_SECRET')
        self.assertFalse(auto.feedback(sid)['sufficient'])
        self.votes(sid)
        evidence = auto.feedback(sid)
        self.assertEqual((evidence['readers'], evidence['votes']), (3, 3))
        self.assertNotIn('FAST_SECRET', json.dumps(evidence))
        self.assertNotIn('LEGACY_SECRET', json.dumps(evidence))
        self.assertTrue(auto.tick())  # freezes feedback and queues version 2
        second = self.finish(sid)
        self.assertEqual(second['round'], 2)
        self.assertEqual(second['calls'], 6)
        self.assertEqual(second['rounds'][1]['variant']['parent_id'], first['rounds'][0]['variant_id'])
        self.assertEqual(second['rounds'][1]['feedback']['tickets'], evidence['tickets'])
        self.votes(sid)
        with patch.object(llm, 'chat') as called:
            self.assertFalse(auto.tick()); called.assert_not_called()
        with self.assertRaises(auto.Error): auto.advance(sid)

    def test_budget_profile_and_holdout_guards(self):
        with db.connect() as c:
            c.execute("INSERT INTO batch_premises VALUES(999,999,'holdout',?,'x')", (experiments.book_key(self.payload['title']),))
        with self.assertRaises(auto.Error): self.submit()
        self.assertFalse(self.fx.remote.files)
        with db.connect() as c: c.execute('DELETE FROM batch_premises WHERE batch_id=999')
        sid = self.submit()
        auto.update_settings({'daily_calls':2})
        with patch.object(llm, 'chat', side_effect=self.model): auto.tick()
        self.assertEqual(auto.status(sid)['calls'], 2)
        with patch.object(config, 'LLM_MODEL', 'changed'):
            with self.assertRaises(auto.Error): auto.action(sid, 'retry')
        auto.update_settings({'daily_calls':10}); auto.action(sid, 'retry'); self.finish(sid)

    def test_ambiguous_checkpoint_recovery_and_changed_premise(self):
        sid = self.submit()
        def ambiguous(messages, **kwargs):
            result = self.model(messages, **kwargs)
            self.fx.remote.ambiguous = True
            return result
        with patch.object(llm, 'chat', side_effect=ambiguous): auto.tick()
        self.assertFalse(self.fx.store.ready())
        self.fx.remote.ambiguous = False; self.fx.attach()
        self.assertEqual(auto.status(sid)['status'], 'queued')
        self.finish(sid)
        self.assertEqual(len(self.prompts), 4)  # Reconciled paid analysis is not sent twice.
        with db.connect() as c:
            pid = auto.status(sid)['items'][0]['premise_id']
            c.execute("UPDATE premises SET text='changed',beats='changed' WHERE id=?", (pid,))
        auto.action(sid, 'pause'); auto.action(sid, 'retry')
        with patch.object(llm, 'chat') as called: auto.tick(); called.assert_not_called()
        self.assertEqual(auto.status(sid)['status'], 'failed')

    def test_ai_original_is_not_human_and_scope_hides_other_texts(self):
        sid = self.submit(source_kind='ai'); r = self.finish(sid)
        with db.connect() as c:
            kind = c.execute('SELECT v.kind FROM texts t JOIN variants v ON v.id=t.variant_id WHERE t.id=?', (r['items'][0]['original_id'],)).fetchone()[0]
            self.assertEqual(kind, 'external')
            all_ids = {x[0] for x in c.execute('SELECT id FROM texts')}
            self.assertEqual(auto.filter_ids(c, all_ids, sid, 1), {r['items'][0]['original_id'], r['outputs'][0]['text_id']})

    def test_feedback_scan_reaches_tasks_after_first_hundred_capped_tasks(self):
        with patch.object(auto.secrets, 'token_hex', return_value='f'*32): sid = self.submit()
        self.finish(sid); self.votes(sid)
        with db.connect() as c:
            for i in range(101):
                fake = f'{i:032x}'
                c.execute("INSERT INTO automation_inputs SELECT ?,?,?,file_id,source_id,title,?,profile,'waiting',1,'',created_at,updated_at FROM automation_inputs WHERE id=?",
                          (fake, 'key-'+fake, 'digest-'+fake, json.dumps(dict(auto_improve=True,max_rounds=1)), sid))
        with patch.object(auto, '_feedback_cursor', ''):
            self.assertFalse(auto.tick())
            self.assertTrue(auto.tick())
        self.assertEqual(auto.status(sid)['round'], 2)

    def test_changed_original_cannot_be_published_after_generation(self):
        sid = self.submit()
        def changed(messages, **kwargs):
            result = self.model(messages, **kwargs)
            if messages[0]['content'].startswith('你是小说作者'):
                with db.connect() as c:
                    c.execute("UPDATE texts SET full_content='edited' WHERE id IN (SELECT original_id FROM automation_items WHERE input_id=?)", (sid,))
            return result
        with patch.object(llm, 'chat', side_effect=changed): auto.tick()
        self.assertEqual(auto.status(sid)['status'], 'failed')
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE premise_id=? AND active=1', (auto.status(sid)['items'][0]['premise_id'],)).fetchone()[0], 0)

    def test_multiple_chapters_publish_together_and_manual_generation_is_blocked(self):
        text = '\n'.join(f'第{i+1}章 归途\n' + (f'原书的第{i+1}段故事在雨后开始。'*80) for i in range(5))
        sid = self.submit(text=text, sample_count=2)
        def fail_second(messages, **kwargs):
            if len(self.prompts) == 5:
                raise llm.LLMError('temporary')
            return self.model(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=fail_second): auto.tick()
        result = auto.status(sid)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(len(result['outputs']), 1)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE premise_id IN (?,?) AND (active=1 OR archived=0)',
                                       tuple(i['premise_id'] for i in result['items'])).fetchone()[0], 0)
        with self.assertRaises(llm.JobRunning): llm.start_job(result['rounds'][0]['variant_id'])
        auto.action(sid, 'retry')
        self.finish(sid)
        self.assertEqual(len(auto.status(sid)['outputs']), 2)

    def test_model_wait_does_not_hold_database_and_pause_blocks_publication(self):
        sid = self.submit()
        entered, release = threading.Event(), threading.Event()
        def slow(messages, **kwargs):
            entered.set(); release.wait(5)
            return self.model(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=slow):
            thread=threading.Thread(target=auto.tick); thread.start()
            try:
                self.assertTrue(entered.wait(2))
                started=time.monotonic()
                self.assertEqual(auto.status(sid)['status'], 'running')
                self.assertFalse(auto.tick())  # Concurrent ticks cannot claim another unit.
                auto.action(sid, 'pause')
                self.assertLess(time.monotonic()-started, 1)
            finally:
                release.set(); thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(auto.status(sid)['status'], 'paused')
        self.assertFalse(auto.status(sid)['outputs'])
        self.assertEqual(self.fx.store.active_tasks, 0)
        auto.action(sid, 'retry')
        self.finish(sid)
        self.assertEqual(len(self.prompts), 4)  # Output saved during pause is reused.

    def test_restore_recovers_running_task_and_token_preserves_legacy_credentials(self):
        sid = self.submit()
        with db.connect() as c: c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (sid,))
        old = credentials.read()
        token = auto.rotate_token()
        self.assertEqual(credentials.read(), old)
        self.fx.store.restore(self.fx.remote.data)
        self.assertEqual(auto.status(sid)['status'], 'queued')
        self.assertTrue(auto.authorized('Bearer ' + token))

    def test_real_slot_wait_rechecks_pause_and_does_not_poison_other_tasks(self):
        from novel_blind_eval import generation_control as control, model_transport, models
        real_chat = llm.chat
        for protocol in (None, 'openai'):
            for pause_all in (False, True):
                with self.subTest(protocol=protocol, pause_all=pause_all):
                    auto.update_settings({'enabled': True})
                    key = str(protocol) + str(pause_all)
                    sid = auto.submit({**self.payload, 'text': self.original + key, 'source_id': key, 'title': key}, key)['id']
                    healthy = auto.submit({**self.payload, 'text': self.original + key + 'healthy', 'source_id': key + '-healthy', 'title': key + '-healthy'}, key + '-healthy')['id']
                    with db.connect() as c:
                        c.executemany("UPDATE automation_inputs SET status='running' WHERE id=?", [(sid,), (healthy,)])
                        item, other = auto.get(c, sid), auto.get(c, healthy)
                    caught, contexts = [], []
                    def wire_chat(messages, **options):
                        if protocol:
                            options['ep'] = dict(options['ep'], protocol=protocol)
                        return real_chat(messages, **options)
                    def work():
                        before = dict(control.local.__dict__)
                        try:
                            auto.call(item, 'queued-stage', [{'role': 'user', 'content': 'test'}])
                        except Exception as exc:
                            caught.append(exc)
                        finally:
                            contexts.append(control.local.__dict__ == before)
                    with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, 'chat', side_effect=wire_chat), \
                         patch.object(llm, '_legacy_chat', return_value='healthy') as legacy, \
                         patch.object(model_transport, 'complete', return_value=model_transport.Result('healthy', 'stub', {}, 'stop')) as transport:
                        with models.slot():
                            thread = threading.Thread(target=work)
                            thread.start()
                            try:
                                deadline = time.monotonic() + 3
                                while time.monotonic() < deadline:
                                    with models._slots:
                                        if models._waiting:
                                            break
                                    time.sleep(.01)
                                with models._slots:
                                    self.assertTrue(models._waiting)
                                if pause_all:
                                    auto.update_settings({'enabled': False})
                                else:
                                    auto.action(sid, 'pause')
                            finally:
                                # Leaving the occupied slot admits the waiting request.
                                pass
                        thread.join(3)
                        self.assertFalse(thread.is_alive())
                        self.assertEqual(len(caught), 1)
                        self.assertIsInstance(caught[0], control.Paused)
                        self.assertEqual(contexts, [True])
                        legacy.assert_not_called(); transport.assert_not_called()
                        with db.read() as c:
                            self.assertEqual(c.execute('SELECT status FROM automation_calls WHERE input_id=?', (sid,)).fetchone()[0], 'failed')
                            self.assertEqual(c.execute('SELECT COUNT(*) FROM automation_steps WHERE input_id=?', (sid,)).fetchone()[0], 0)
                        auto.update_settings({'enabled': True})
                        self.assertEqual(auto.call(other, 'healthy-stage', [{'role': 'user', 'content': 'healthy'}]), 'healthy')
                        self.assertEqual(legacy.call_count + transport.call_count, 1)

    def test_confirmed_inflight_reply_survives_pause_without_resending(self):
        from novel_blind_eval import generation_control as control
        sid = self.submit()
        with db.connect() as c:
            c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (sid,))
            item = auto.get(c, sid)
        def reply(*args, **kwargs):
            auto.action(sid, 'pause')  # Request was already sent before pause.
            return 'confirmed-paid-output'
        before = dict(control.local.__dict__)
        with patch.object(llm, '_legacy_chat', side_effect=reply) as wire:
            with self.assertRaisesRegex(auto.Error, '暂停'):
                auto.call(item, 'paid-stage', [{'role': 'user', 'content': 'test'}])
        self.assertEqual(wire.call_count, 1)
        self.assertEqual(control.local.__dict__, before)
        with db.connect() as c:
            self.assertEqual(tuple(c.execute('SELECT status,result FROM automation_calls WHERE input_id=?', (sid,)).fetchone()), ('completed', 'confirmed-paid-output'))
            c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (sid,))
        with patch.object(llm, '_legacy_chat') as wire:
            self.assertEqual(auto.call(item, 'paid-stage', [{'role': 'user', 'content': 'test'}]), 'confirmed-paid-output')
        wire.assert_not_called()

    def test_unknown_model_outcome_never_replays_without_acknowledgement(self):
        sid = self.submit()
        error = llm.connection_error(ConnectionError('synthetic response lost'))
        with patch.object(llm, 'chat', side_effect=error) as called:
            auto.tick()
            self.assertEqual(called.call_count, 1)
        self.fx.attach()
        self.assertEqual(auto.status(sid)['status'], 'uncertain')
        with patch.object(llm, 'chat') as called:
            self.assertFalse(auto.tick())
            with self.assertRaisesRegex(auto.Error, '未确认'):
                auto.action(sid, 'retry')
            called.assert_not_called()
        auto.action(sid, 'retry', confirm_retry=True)
        self.finish(sid)

    def test_restart_with_reserved_call_or_changed_profile_does_not_generate(self):
        sid = self.submit()
        with db.connect() as c:
            c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (sid,))
            c.execute("INSERT INTO automation_calls(input_id,round,stage,status,created_at) VALUES(?,1,'analyze-0','reserved',?)", (sid, db.now()))
        self.fx.attach()
        with patch.object(llm, 'chat') as called:
            auto.tick()
            called.assert_not_called()
        self.assertEqual(auto.status(sid)['status'], 'uncertain')
        auto.action(sid, 'retry', confirm_retry=True)
        with patch.object(config, 'LLM_MODEL', 'changed'), patch.object(llm, 'chat') as called:
            auto.tick()
            called.assert_not_called()
        self.assertEqual(auto.status(sid)['status'], 'failed')

    def test_worker_automatically_resumes_and_publishes_two_feedback_rounds(self):
        sid = self.submit()
        with db.connect() as c:
            c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (sid,))
        self.fx.attach()

        def wait_round(number):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                result = auto.status(sid)
                if result['status'] == 'waiting' and result['round'] == number:
                    return result
                time.sleep(.01)
            self.fail('Worker did not publish the expected round: ' + str(result['status']))

        with patch.object(llm, 'chat', side_effect=self.model) as called:
            auto.start_worker()
            try:
                first = wait_round(1)
                self.votes(sid)
                auto._wake.set()
                second = wait_round(2)
                self.assertEqual(called.call_count, 6)
                self.assertEqual(second['rounds'][1]['variant']['parent_id'], first['rounds'][0]['variant_id'])
            finally:
                auto.stop_worker()
        self.assertFalse(auto._worker.is_alive())
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM automation_outputs WHERE input_id=?', (sid,)).fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE active=1 AND id IN (SELECT text_id FROM automation_outputs WHERE input_id=?)', (sid,)).fetchone()[0], 2)

    def test_http_auth_csrf_token_rotation_and_async_acceptance(self):
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close); self.addCleanup(http.shutdown)
        base = f'http://127.0.0.1:{http.server_port}'
        def send(payload, token='', key='http-test-key'):
            req = urllib.request.Request(base+'/api/automation/v1/texts', json.dumps(payload).encode(),
                                         {'Content-Type':'application/json','Authorization':'Bearer '+token,'Idempotency-Key':key})
            try:
                with urllib.request.urlopen(req) as r: return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                with e: return e.code, json.load(e)
        self.assertEqual(send(self.payload)[0], 401)
        token = auto.rotate_token()
        self.assertTrue(auto.authorized('Bearer '+token))
        self.assertNotEqual(token, credentials.automation_digest())
        self.assertNotIn('automation_token_hash', credentials.read())
        with patch.object(llm, 'chat') as called:
            code, result = send(self.payload, token)
            self.assertEqual(code, 202, result); called.assert_not_called()
        self.assertEqual(send(self.payload, token)[1]['id'], result['id'])
        req = urllib.request.Request(base+'/api/admin/automation/settings', headers={'Authorization':'Bearer '+token})
        with self.assertRaises(urllib.error.HTTPError) as refused: urllib.request.urlopen(req)
        refused.exception.close()
        self.assertEqual(refused.exception.code, 401)
        auto.rotate_token()
        self.assertEqual(send(self.payload, token)[0], 401)
        client = test_auth.Client(base)
        self.assertEqual(client.login(password='test-token')[0], 200)
        self.assertEqual(client.call('GET','/api/admin/automation/settings')[0], 200)
        client.csrf='wrong'
        self.assertEqual(client.call('PUT','/api/admin/automation/settings', {'enabled':False})[0], 403)
        self.assertNotIn(token.encode(), self.fx.remote.data)


if __name__ == '__main__':
    unittest.main()
