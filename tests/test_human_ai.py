"""Public-library source-blind human/AI arena regression tests."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import test_auth
import test_cloud
from account_fixture import reader_session
from novel_blind_eval import config, db, llm, server, textutil

SOURCE = '她站在门外，没有立即敲门。里面传来熟悉的脚步声。\n\n' * 25
PROMPT = '都市，第三人称。她返家后在门外迟疑，听见亲人走近，终于敲门。'
DRAFT = '门内有人走近，她的手悬在半空，终于落在门板上。\n\n' * 25
ENDPOINT = dict(model='synthetic', base_url='http://localhost:1/v1', key='fake')


class HumanAICloudTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_cloud.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()
        self.enterContext(patch.multiple(config, PRIVATE=False, ACCESS_TOKEN='', RATE_LIMIT_PER_MIN=100000,
                                         ARENA_REVEAL=True, ARENA_MIN_SECONDS=20, CONT_MAX_CHARS=5000))
        self.enterContext(patch.object(llm, 'endpoint', return_value=ENDPOINT))
        self.source_file = self.fixture.store.client.create(
            'reader-book.txt', SOURCE.encode(), 'raw',
            properties={'uploader_user_id': '42', 'uploader_name': 'hidden',
                        'upload_source': 'user_web', 'uploader_id': 'reader'})
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.client = self.reader()

    def reader(self):
        client = test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')
        client.cookie, client.csrf, client.pid = reader_session()
        with db.connect() as c:
            c.execute("UPDATE users SET role='admin' WHERE participant_id=?", (client.pid,))
        return client

    def create(self, body=None, replies=(PROMPT, DRAFT)):
        with patch.object(llm, 'chat', side_effect=list(replies)) as chat:
            status, result = self.client.call('POST', '/api/human-ai', body or {'mode': 'shared', 'request_key': 'case-1'})
        self.assertEqual(status, 200, result)
        self.assertEqual(chat.call_count, 2)
        first, second = chat.call_args_list
        self.assertIn(SOURCE.strip(), first.args[0][-1]['content'])
        self.assertNotIn(SOURCE.strip(), second.args[0][-1]['content'])
        self.assertIn(PROMPT, second.args[0][-1]['content'])
        self.assertIn(f'约{textutil.nchars(SOURCE)}字', second.args[0][-1]['content'])
        self.assertEqual(second.kwargs['ep'], ENDPOINT)
        return result

    def test_public_blind_response_has_no_source_metadata_or_prompt(self):
        result = self.create()
        self.assertEqual(result['mode'], 'human_ai')
        self.assertTrue(result['blind'])
        self.assertIsNone(result['battle']['premise_id'])
        self.assertEqual(result['battle']['intro'], '公共书库片段盲测；请只按两篇正文判断。')
        encoded = json.dumps(result, ensure_ascii=False)
        for secret in ('prompt', 'source_id', 'source_file_id', 'uploader', 'hidden', 'synthetic'):
            self.assertNotIn(secret, encoded)
        self.assertEqual({result['battle']['a']['content'], result['battle']['b']['content']},
                         {SOURCE.strip(), DRAFT.strip()})
        with db.connect() as c:
            p = c.execute("SELECT source, source_file_id, uploaded_by FROM premises WHERE mode='human_ai' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(p['source'], 'public_library')
            self.assertEqual(p['source_file_id'], self.source_file['id'])
            self.assertIn('42', p['uploaded_by'])

    def test_user_supplied_content_is_rejected_without_model_or_database_write(self):
        with db.connect() as c:
            before = {table: c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                      for table in ('premises', 'texts', 'issues')}
        with patch.object(llm, 'chat') as chat:
            status, result = self.client.call('POST', '/api/human-ai', {'content': SOURCE})
        self.assertEqual(status, 400)
        self.assertIn('不接受正文', result['error'])
        chat.assert_not_called()
        with db.connect() as c:
            for table, count in before.items():
                self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], count)

    def test_private_or_heldout_books_are_not_eligible(self):
        self.fixture.store.client.create('private.txt', SOURCE.encode(), 'raw', properties={'upload_source': 'admin'})
        with patch.object(llm, 'chat') as chat:
            self.fixture.remote.files.pop(self.source_file['id'])
            status, result = self.client.call('POST', '/api/human-ai', {'mode': 'shared'})
        self.assertEqual(status, 409, result)
        chat.assert_not_called()

    def test_generation_failure_does_not_create_half_battle(self):
        with db.connect() as c:
            before = {table: c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                      for table in ('premises', 'texts', 'issues')}
        with patch.object(llm, 'chat', side_effect=[PROMPT, llm.LLMError('offline')]):
            status, result = self.client.call('POST', '/api/human-ai', {'mode': 'shared'})
        self.assertEqual(status, 502, result)
        with db.connect() as c:
            for table, count in before.items():
                self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], count)


if __name__ == '__main__':
    unittest.main()
