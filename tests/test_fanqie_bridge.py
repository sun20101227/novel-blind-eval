import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import fanqie_bridge as bridge


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.args = SimpleNamespace(directory=str(self.root), url='https://site.example', source_prefix='fanqie', source_kind='human', genre='',
                                    encoding='auto', samples=1, max_rounds=1, min_readers=5, manual_improve=False,
                                    settle_seconds=60, require_ready=False, dry_run=False, batch_size=10)
        self.time = 0
        self.sent, self.output = [], []
        def send(url, token, body, key):
            self.sent.append((url, body, key))
            return dict(id='synthetic-task', existing=False)
        self.watcher = bridge.Bridge(self.args, sender=send, emit=self.output.append, clock=lambda:self.time)
        self.token = patch.dict(os.environ, NOVEL_UPLOAD_TOKEN='synthetic-token')
        self.token.start(); self.addCleanup(self.token.stop)
        self.file = self.root / '小说.txt'
        self.file.write_text('第一章 开始\n' + '参考文字。'*200, encoding='utf-8')

    def test_waits_for_stability_and_new_writes_restart_window(self):
        self.watcher.scan(); self.assertFalse(self.sent)
        self.time = 55; self.file.write_text('新版本的正文。'*200, encoding='utf-8')
        self.watcher.scan()
        self.time = 70; self.watcher.scan(); self.assertFalse(self.sent)
        self.time = 120; self.watcher.scan(); self.assertEqual(len(self.sent), 1)
        self.watcher.scan(); self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.file.exists())
        self.assertNotIn('synthetic-token', ''.join(self.output))

    def test_completion_hash_and_sidecar_identity(self):
        self.args.require_ready=True
        self.file.with_suffix('.meta.json').write_text(json.dumps(dict(source_id='fanqie:123', title='同一本书', genre='悬疑')), encoding='utf-8')
        self.watcher.scan(); self.time=61; self.watcher.scan(); self.assertFalse(self.sent)
        marker=self.file.with_suffix('.txt.ready'); marker.write_text('0'*64)
        self.watcher.scan(); self.time=122; self.watcher.scan(); self.assertFalse(self.sent)
        marker.write_text(hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.watcher.scan(); self.time=183; self.watcher.scan()
        self.assertEqual(self.sent[0][1]['source_id'], 'fanqie:123')
        self.assertEqual(self.sent[0][1]['title'], '同一本书')

    def test_restart_reuses_request_key_and_only_reads_selected_directory(self):
        other=self.root/'subdir'; other.mkdir(); (other/'ignored.txt').write_text('do not upload')
        self.watcher.scan(); self.time=61; self.watcher.scan()
        first=self.sent[0][2]
        self.watcher.observed.clear(); self.watcher.delivered.clear()
        self.watcher.scan(); self.time=122; self.watcher.scan()
        self.assertEqual([x[2] for x in self.sent], [first, first])

    def test_read_race_fails_before_upload_and_decode_is_strict(self):
        state=bridge.signature(self.file)
        self.file.write_text('different')
        with self.assertRaises(ValueError): bridge.read_stable(self.file, state)
        with self.assertRaises(UnicodeDecodeError): bridge.decode(b'\xff', 'utf-8')
        self.assertEqual(bridge.decode('中文内容'.encode('gb18030'), 'auto'), '中文内容')

    def test_server_failure_is_retried_without_marking_delivered(self):
        self.watcher.sender=lambda *a: (_ for _ in ()).throw(ValueError('HTTP 429: queue full'))
        self.watcher.scan(); self.time=61; self.watcher.scan()
        self.assertNotIn(self.file, self.watcher.delivered)
        with patch.object(self.watcher, 'sender', return_value=dict(id='recovered', existing=True)) as send:
            self.watcher.scan(); self.assertEqual(send.call_count,0)
            self.time=122
            self.watcher.scan(); self.assertEqual(send.call_count,1)
        self.assertIn(self.file, self.watcher.delivered)

    def test_rejected_file_does_not_starve_later_books(self):
        first=self.root/'a.txt'; first.write_text('有问题的文本')
        self.watcher.sender=lambda url, token, body, key: (_ for _ in ()).throw(ValueError('HTTP 400: bad book')) if body['title']=='a' else dict(id='ok')
        self.watcher.scan(); self.time=61; self.watcher.scan()
        self.assertNotIn(self.file, self.watcher.delivered)
        self.time=76; self.watcher.scan()
        self.assertIn(self.file, self.watcher.delivered)
        self.assertNotIn(first, self.watcher.delivered)

    def test_library_mode_only_sends_text_and_name_and_rejects_ai(self):
        self.args.mode='library'; self.args.settle_seconds=0
        sender=lambda url, token, body, key: self.sent.append((url, token, body)) or dict(id='file', existing=False)
        watcher=bridge.Bridge(self.args, sender=sender, emit=self.output.append)
        with patch.dict(os.environ, NOVEL_USER_API_KEY='nbe_user_fixture'):
            watcher.scan()
        self.assertEqual(self.sent[0][0], 'https://site.example/api/user/texts')
        self.assertEqual(set(self.sent[0][2]), {'name', 'text'})
        self.assertNotIn('nbe_user_fixture', ''.join(self.output))
        self.args.source_kind='ai'
        watcher=bridge.Bridge(self.args, sender=sender, emit=self.output.append)
        with patch.dict(os.environ, NOVEL_USER_API_KEY='nbe_user_fixture'):
            watcher.scan()
        self.assertEqual(len(self.sent), 1)
        self.assertIn(self.file, watcher.errors)

    def test_library_unknown_result_waits_for_restart_and_429_cools_whole_batch(self):
        self.args.mode='library'; self.args.settle_seconds=0
        with patch.dict(os.environ, NOVEL_USER_API_KEY='nbe_user_fixture'):
            for cooldown in (None, 3600):
                sender=unittest.mock.Mock(side_effect=bridge.upload_user_book.DeliveryError('safe error', cooldown))
                watcher=bridge.Bridge(self.args, sender=sender, emit=self.output.append, clock=lambda:self.time)
                self.time=0; watcher.scan(); self.time=61; watcher.scan()
                self.assertEqual(sender.call_count,1)
                if cooldown:
                    (self.root/'new.txt').write_text('合成文本')
                    watcher.scan(); self.assertEqual(sender.call_count,1)
                    self.time=3601;watcher.scan();self.assertEqual(sender.call_count,2)
                else:
                    self.time=86400;watcher.scan();self.assertEqual(sender.call_count,1)


if __name__ == '__main__':
    unittest.main()
