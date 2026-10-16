"""Real loopback JSON/SSE decoding and durable continuation; no paid services."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import auth, blind_protocol as blind, config, credentials, db, llm, models
from novel_blind_eval import generation_control as control, model_governance as governance
from novel_blind_eval import long_context_arena as arena, long_context_tasks as tasks
from novel_blind_eval import model_transport as transport
from novel_blind_eval import human_ai_tasks


class ContinuationTransport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name)/'test.db'))
        self.enterContext(patch.object(credentials, 'model_secret', return_value='synthetic'))
        previous = dict(control.local.__dict__)
        self.addCleanup(lambda: (control.local.__dict__.clear(), control.local.__dict__.update(previous)))
        control.local.__dict__.clear()
        control.context()
        llm._usage.calls = llm._usage.tokens = 0
        self.replies, self.seen = [], []
        fixture = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fixture.seen.append(body)
                if not fixture.replies:
                    self.send_error(400)
                    return
                text, finish, callback = fixture.replies.pop(0)
                if callback:
                    callback()
                protocol = self.path.split('/')[1]
                stream = body.get('stream', ':streamGenerate' in self.path)
                usage = dict(total_tokens=9)
                if protocol == 'responses':
                    response = dict(status='incomplete' if finish == 'length' else 'completed', usage=usage,
                                    output=[dict(type='message', content=[dict(type='output_text', text=text)])])
                    if finish == 'length':
                        response['incomplete_details'] = dict(reason='max_output_tokens')
                    events = [dict(type='response.output_text.delta', delta=text),
                              dict(type='response.'+response['status'], response=response)]
                elif protocol == 'anthropic':
                    reason = 'max_tokens' if finish == 'length' else 'end_turn'
                    response = dict(content=[dict(type='text', text=text)], stop_reason=reason, usage=usage)
                    events = [dict(type='content_block_delta', delta=dict(type='text_delta', text=text)),
                              dict(type='message_delta', delta=dict(stop_reason=reason), usage=usage), dict(type='message_stop')]
                elif protocol == 'gemini':
                    response = dict(candidates=[dict(content=dict(parts=[dict(text=text)]),
                                    finishReason='MAX_TOKENS' if finish == 'length' else 'STOP')], usageMetadata=dict(totalTokenCount=9))
                    events = [response]
                else:
                    response = dict(choices=[dict(message=dict(content=text), finish_reason=finish)], usage=usage)
                    events = [dict(choices=[dict(delta=dict(content=text), finish_reason=finish)], usage=usage), '[DONE]']
                    if finish is None:
                        response['choices'][0].pop('finish_reason')
                        events[0]['choices'][0].pop('finish_reason')
                if finish == 'disconnect':
                    stream = True
                    events = [dict(choices=[dict(delta=dict(content=text))])]
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream' if stream else 'application/json')
                self.end_headers()
                if stream:
                    for event in events:
                        self.wfile.write(('data: '+(event if isinstance(event, str) else json.dumps(event))+'\n\n').encode())
                else:
                    self.wfile.write(json.dumps(response).encode())
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.root = f'http://127.0.0.1:{self.server.server_port}'
        db.init()

    def endpoint(self, protocol='openai', stream=False):
        ep = dict(model='synthetic', base_url=self.root+'/'+('openai' if protocol == 'legacy' else protocol),
                  key='synthetic', parameters=dict(stream=stream, max_tokens=1000, temperature=None))
        if protocol != 'legacy':
            ep['protocol'] = protocol
        return ep

    def registered(self):
        ep = self.endpoint()
        with db.connect() as c:
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,catalog_revision) VALUES('g','fixture',?,'openai','fake','[\"synthetic\"]',1)", (ep['base_url'],))
            p = models.bind(c, dict(group_id='g', model='synthetic', parameters=ep['parameters']))
            snap = models.select_snapshot(c, p['id'])
        return snap

    def reply(self, text, finish='stop', callback=None):
        self.replies.append((text, finish, callback))

    def scope(self, name='test'):
        return control.request_scope(subsystem='generation', task_id=name, operation_id='draft')

    def statuses(self):
        with db.read() as c:
            return [r[0] for r in c.execute('SELECT status FROM site_model_calls ORDER BY rowid')]

    def test_json_and_sse_continuation_through_every_decoder_and_legacy(self):
        for protocol in ('openai', 'responses', 'anthropic', 'gemini', 'legacy'):
            for stream in (False, True):
                with self.subTest(protocol=protocol, stream=stream), self.scope(protocol+str(stream)):
                    before = len(self.seen)
                    self.reply('他推开门，屋里很', 'length')
                    self.reply('暗。他终于找到了信。')
                    ep = self.endpoint(protocol, stream)
                    full = llm.write_to_length([dict(role='user', content='写小说')], 100, 100, ep=ep)
                    self.assertEqual(full, '他推开门，屋里很暗。他终于找到了信。')
                    self.assertEqual(len(self.seen)-before, 2)
                    # Replay must retain finish_reason, and reuse both fragments.
                    self.assertEqual(llm.write_to_length([dict(role='user', content='写小说')], 100, 100, ep=ep), full)
                    self.assertEqual(len(self.seen)-before, 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(DISTINCT operation) FROM site_model_calls').fetchone()[0], 20)
        self.assertEqual(self.statuses(), ['succeeded']*20)

    def test_strict_calls_reject_partial_even_on_replay(self):
        for protocol in ('openai', 'legacy'):
            with self.subTest(protocol=protocol), self.scope(protocol):
                self.reply('不能发布的半句话', 'length')
                for _ in range(2):
                    with self.assertRaises(llm.Truncated):
                        llm.chat([], ep=self.endpoint(protocol))
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.statuses(), ['succeeded']*2)

    def test_missing_finish_reason_is_unknown_even_with_http_success_or_done(self):
        for protocol in ('openai', 'legacy'):
            for stream in (False, True):
                with self.subTest(protocol=protocol, stream=stream), self.scope(protocol+str(stream)):
                    before = len(self.seen)
                    self.reply('不能确认是否完整的正文。', None)
                    ep = self.endpoint(protocol, stream)
                    with self.assertRaises(llm.LLMError) as caught:
                        llm.write_to_length([dict(role='user', content='写小说')], 100, 100, ep=ep)
                    self.assertTrue(caught.exception.uncertain)
                    with self.assertRaises(governance.Uncertain):
                        llm.write_to_length([dict(role='user', content='写小说')], 100, 100, ep=ep)
                    self.assertEqual(len(self.seen)-before, 1, 'Unknown output must neither continue nor resend')
        self.assertEqual(self.statuses(), ['uncertain']*4)

    def test_empty_finished_response_is_known_failure_not_unknown(self):
        for protocol in ('openai', 'legacy'):
            with self.subTest(protocol=protocol), self.scope(protocol):
                self.reply('', 'stop')
                with self.assertRaises((llm.LLMError, llm.Blocked)) as caught:
                    llm.chat([], ep=self.endpoint(protocol))
                self.assertFalse(getattr(caught.exception, 'uncertain', False))
                self.assertIn('模型未返回正文', str(caught.exception))
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.statuses(), ['failed']*2)

    def test_repeated_truncation_is_bounded_and_never_published(self):
        for _ in range(3):
            self.reply('足够长但还未结束的正文。'*20, 'length')
        with self.scope():
            for _ in range(2):
                with self.assertRaises(llm.Truncated):
                    llm.write_to_length([dict(role='user', content='写')], 100, 100, ep=self.endpoint())
        self.assertEqual(len(self.seen), 3)

    def test_registered_checkpoint_resumes_only_unknown_fragment_after_acknowledgement(self):
        snap = self.registered()
        v = dict(model_snapshot=snap, _run_id='r', pre_steps=[], post_steps=[])
        p = dict(text='一个故事', target_chars=100, _excerpt_chars=30)
        control.context(run_id='r')
        self.reply('他推开门，屋里很', 'length')
        self.reply('丢失的片段', 'disconnect')
        with self.assertRaises(llm.LLMError):
            llm.generate_checkpointed(v, p)
        self.assertEqual(self.statuses(), ['succeeded', 'uncertain'])
        control.context(run_id='r')  # Recreate worker context, preserving the DB.
        with self.assertRaises((control.Paused, governance.Uncertain)):
            llm.generate_checkpointed(v, p)
        self.assertEqual(len(self.seen), 2)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM generation_steps WHERE stage='draft'").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM generation_steps WHERE stage='draft:part:0'").fetchone()[0], 1)
            c.execute("UPDATE model_calls SET status='acknowledged' WHERE status='uncertain'")
            governance.acknowledge_task(c, 'generation', ['r'], 'fixture')
        self.reply('暗。他终于找到了信。'*12)
        full = llm.generate_checkpointed(v, p)[1]
        self.assertIn('屋里很暗', full)
        self.assertEqual(len(self.seen), 3)
        self.assertEqual(llm.generate_checkpointed(v, p)[1], full)
        self.assertEqual(len(self.seen), 3)

    def test_each_continuation_obeys_site_budget_and_pause(self):
        for mode in ('budget', 'pause'):
            with self.subTest(mode=mode), self.scope(mode):
                with db.connect() as c:
                    governance.configure(c, dict(daily_calls=1 if mode == 'budget' else 1000, paused=False))
                callback = None
                if mode == 'pause':
                    def callback():
                        with db.connect() as c:
                            governance.configure(c, dict(paused=True))
                before = len(self.seen)
                self.reply('这一段还没写完', 'length', callback)
                with self.assertRaises(governance.Budget):
                    llm.write_to_length([dict(role='user', content='写')], 100, 100, ep=self.endpoint())
                self.assertEqual(len(self.seen)-before, 1)

    def test_continuation_reserves_its_larger_prompt_tokens_before_sending(self):
        ep = self.endpoint()
        messages = [dict(role='user', content='写')]
        first_tokens = governance.reservation(ep, messages, 100)
        with db.connect() as c:
            governance.configure(c, dict(daily_tokens=first_tokens))
        self.reply('他推开门，屋里很', 'length')
        with self.scope(), self.assertRaises(governance.Budget):
            llm.write_to_length(messages, 100, 100, ep=ep)
        self.assertEqual(len(self.seen), 1)
        with db.read() as c:
            self.assertEqual(governance.totals(c, db.now()[:10])['tokens'], first_tokens)

    def test_checkpoint_reuses_pre_upgrade_paid_draft(self):
        snap = self.registered()
        v = dict(model_snapshot=snap, _run_id='old', pre_steps=[], post_steps=[])
        p = dict(text='一个故事', target_chars=100, _excerpt_chars=30)
        control.context(run_id='old')
        control.local.stage = 'draft'
        self.reply('他找到信以后独自走进雨中。'*12)
        expected = llm.chat([dict(role='user', content=llm.task_message(p))],
                            ep=blind.resolve(snap), temperature=None, max_tokens=1000)
        control.local.stage = ''
        self.assertEqual(llm.generate_checkpointed(v, p)[1], expected)
        self.assertEqual(len(self.seen), 1)

    def create_long(self, max_calls=8):
        ep = self.endpoint()
        self.enterContext(patch.object(llm, 'endpoint', return_value=ep))
        with db.connect() as c:
            task = tasks.save(c, dict(name='fixture', request_key='long', enabled=True,
                spec=dict(source_mode='model', turns=1, output_tokens=100, max_calls=max_calls)))
        return task['id']

    def test_long_auto_topic_and_chapter_have_separate_durable_calls(self):
        sid = self.create_long()
        self.reply('一个信使的故事。')
        self.reply('信使推开门，屋里很', 'length')
        self.reply('暗。他点起了灯。')
        tasks.process(sid)  # topic
        tasks.process(sid)  # chapter + continuation
        with db.read() as c:
            task = tasks.get(c, sid)
            self.assertEqual(task['status'], 'completed')
            keys = [r[0] for r in c.execute('SELECT turn FROM long_context_calls ORDER BY id')]
            self.assertEqual(keys, [-1, 0, 1000004])
            step = c.execute('SELECT response FROM long_context_steps').fetchone()[0]
            self.assertEqual(step, '信使推开门，屋里很暗。他点起了灯。')
        tasks.process(sid)
        self.assertEqual(len(self.seen), 3)

    def test_long_round_budget_blocks_continuation_without_replaying_prefix(self):
        sid = self.create_long(max_calls=2)
        self.reply('一个信使的故事。')
        self.reply('信使推开门，屋里很', 'length')
        tasks.process(sid)
        with self.assertRaisesRegex(ValueError, '预算不足'):
            tasks.process(sid)
        self.assertEqual(len(self.seen), 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_steps').fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM long_context_calls WHERE status='succeeded'").fetchone()[0], 2)

    def test_long_pause_after_partial_keeps_it_and_resumes_without_replay(self):
        sid = self.create_long()
        self.reply('一个信使的故事。')
        tasks.process(sid)
        def pause():
            with db.connect() as c:
                tasks.save(c, dict(enabled=False), sid)
        self.reply('信使推开门，屋里很', 'length', pause)
        with self.assertRaises(control.Paused):
            tasks.process(sid)
        with db.connect() as c:
            self.assertEqual(tasks.get(c, sid)['status'], 'paused')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_steps').fetchone()[0], 0)
            tasks.save(c, dict(enabled=True), sid)
        self.reply('暗。他点起了灯。')
        tasks.process(sid)
        self.assertEqual(len(self.seen), 3)

    def test_long_unknown_continuation_blocks_restart_until_acknowledged(self):
        sid = self.create_long()
        self.reply('一个信使的故事。')
        tasks.process(sid)
        self.reply('信使推开门，屋里很', 'length')
        self.reply('不应拼接的断流数据', 'disconnect')
        with self.assertRaises(llm.LLMError):
            tasks.process(sid)
        with self.assertRaisesRegex(tasks.Error, '未确认'):
            tasks.process(sid)
        self.assertEqual(len(self.seen), 3)
        with db.connect() as c:
            tasks.handle(c, 'POST', ['tasks', sid, 'retry'], dict(acknowledge_uncertain=True))
        self.reply('暗。他点起了灯。')
        tasks.process(sid)
        with db.read() as c:
            self.assertEqual(tasks.get(c, sid)['status'], 'completed')
            self.assertNotIn('断流', c.execute('SELECT response FROM long_context_steps').fetchone()[0])
        self.assertEqual(len(self.seen), 4)

    def case(self):
        ep = self.endpoint()
        self.enterContext(patch.object(llm, 'endpoint', return_value=ep))
        snap = blind.snapshot(ep)
        with db.connect() as c:
            c.execute("INSERT INTO blind_cases(id,owner,request_key,source_id,source_hash,source_ref,source_text,fragment_start,fragment,protocol,prompt_version,context_version,generator) VALUES('case','reader','key',1,'hash','ref','source',0,?,'p','p','p',?)", ('原小说人物站在河边。'*30, blind.encode(snap)))
            case = dict(c.execute("SELECT * FROM blind_cases WHERE id='case'").fetchone())
        return case, snap

    def test_human_ai_real_generation_preserves_fragment_and_case_cap(self):
        case, snap = self.case()
        self.reply('一个信使寻找失落的信件。')
        self.reply('信使推开门，屋里很', 'length')
        self.reply('暗。他找回了信，随后独自走进雨中。'*16)
        result = blind.generate(case, snap, max_calls=4)
        self.assertIn('屋里很暗', result['content'])
        self.assertEqual(blind.generate(case, snap, max_calls=4), result)
        self.assertEqual(len(self.seen), 3)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(DISTINCT operation) FROM site_model_calls').fetchone()[0], 3)

    def test_human_ai_case_budget_prevents_extra_send_and_publication(self):
        case, snap = self.case()
        self.reply('一个信使寻找失落的信件。')
        self.reply('信使推开门，屋里很', 'length')
        for _ in range(2):
            with self.assertRaisesRegex(auth.AuthError, '预算'):
                blind.generate(case, snap, max_calls=2)
        self.assertEqual(len(self.seen), 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 0)

    def test_human_ai_unknown_continuation_is_not_replayed(self):
        case, snap = self.case()
        self.reply('一个信使寻找失落的信件。')
        self.reply('信使推开门，屋里很', 'length')
        self.reply('断流数据', 'disconnect')
        with self.assertRaises(auth.AuthError):
            blind.generate(case, snap, max_calls=4)
        with self.assertRaisesRegex(auth.AuthError, '未确认'):
            blind.generate(case, snap, max_calls=4)
        self.assertEqual(len(self.seen), 3)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 0)
        self.assertEqual(self.statuses(), ['succeeded', 'succeeded', 'uncertain'])

    def test_human_ai_worker_reaches_ready_with_real_transport_and_daily_cap(self):
        from account_fixture import reader_session
        from test_auth import Client
        from novel_blind_eval import server

        self.enterContext(patch.multiple(config, PRIVATE=False, ACCESS_TOKEN='', RATE_LIMIT_PER_MIN=100000))
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(http.server_close)
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(http.shutdown)
        reader, primary = [Client(f'http://127.0.0.1:{http.server_port}') for _ in range(2)]
        for client in (reader, primary):
            client.cookie, client.csrf, client.pid = reader_session()
        ep = self.endpoint()
        self.enterContext(patch.object(llm, 'endpoint', return_value=ep))
        with db.connect() as c:
            c.execute("UPDATE users SET role='admin' WHERE participant_id=?", (primary.pid,))
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (primary.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid, primary.pid]))
            c.execute('UPDATE premises SET active=0')
            pid = c.execute("INSERT INTO premises(text,source,active) VALUES('公共小说','fixture-book',1)").lastrowid
            vid = db.human_variant_id(c)
            source = '原小说人物站在河边。'*30
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                      (pid, vid, source, source, len(source)))
            tid = human_ai_tasks.enqueue(c, reader.pid, blind.snapshot(ep))['id']
        def ledger():
            with db.read() as c:
                return ([tuple(r) for r in c.execute('SELECT * FROM blind_calls ORDER BY rowid')],
                        [tuple(r) for r in c.execute('SELECT * FROM site_model_calls ORDER BY rowid')])

        self.reply('一个信使寻找失落的信件。')
        self.reply('信使推开门，屋里很', 'length')
        # Two daily calls permit extraction and the first fragment, but not continuation.
        with patch.object(human_ai_tasks, 'DAILY_CALLS', 2):
            human_ai_tasks.process(tid)
        with db.read() as c:
            task = human_ai_tasks.get(c, reader.pid, tid)
            self.assertEqual(task['status'], 'budget_wait')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 0)
            fragment = tuple(c.execute('SELECT id,fragment FROM blind_cases WHERE id=?', (task['case_id'],)).fetchone())
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 2)
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 2)
        before = ledger()
        self.assertEqual(self.statuses(), ['succeeded'] * 2)
        self.assertEqual(len(self.seen), 2)
        # A valid reader session cannot maintain public stock, even its initiator.
        path = '/api/admin/human-ai/tasks/' + tid + '/retry'
        for route, body in (('/api/human-ai/tasks/' + tid + '/retry', {}),
                            (path, {'acknowledge_uncertain': True})):
            code, out = reader.call('POST', route, body)
            self.assertEqual(code, 403, out)
            with db.read() as c:
                self.assertEqual(dict(human_ai_tasks.get(c, reader.pid, tid)), dict(task))
            self.assertEqual(ledger(), before)
            self.assertEqual(len(self.seen), 2)
        code, out = primary.call('POST', path, {'acknowledge_uncertain': True})
        self.assertEqual(code, 200, out)
        self.assertEqual(out['task']['status'], 'queued')
        self.assertEqual(ledger(), before)
        self.assertEqual(len(self.seen), 2, 'Administrator recovery must not send a model request')
        self.reply('暗。他找回了信，随后独自走进雨中。'*16)
        # One additional daily call is sufficient: reuse extraction and prefix.
        with patch.object(human_ai_tasks, 'DAILY_CALLS', 3):
            human_ai_tasks.process(tid)
            human_ai_tasks.process(tid)
        with db.read() as c:
            task = human_ai_tasks.get(c, reader.pid, tid)
            self.assertEqual(task['status'], 'ready')
            self.assertEqual(tuple(c.execute('SELECT id,fragment FROM blind_cases WHERE id=?', (task['case_id'],)).fetchone()), fragment)
            self.assertIn('屋里很暗', c.execute('SELECT content FROM blind_outputs').fetchone()[0])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 3)
            self.assertEqual(c.execute('SELECT COUNT(DISTINCT operation) FROM site_model_calls').fetchone()[0], 3)
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 3)
        after = ledger()
        self.assertEqual((after[0][:2], after[1][:2]), before, 'Paid extraction and fragment must stay unchanged')
        self.assertEqual(self.statuses(), ['succeeded'] * 3)
        self.assertEqual(len(self.seen), 3)


if __name__ == '__main__':
    unittest.main()
