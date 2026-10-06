"""Synthetic encrypted books and collector integration; never contacts Fanqie."""
import base64
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from collector import fanqie, net, service

URL = 'https://fanqienovel.com/page/123456'
# 16 bytes, kept explicit for portable synthetic fixtures.
KEY = b'0123456789abcdef'
BODY = '这是一段合成测试正文，人物推开窗看着远处的灯光。' * 50


def encrypt(data, key=KEY):
    pad = 16 - len(data) % 16
    enc = fanqie.Cipher(fanqie.algorithms.AES(key), fanqie.modes.CBC(bytes(16))).encryptor()
    blob = bytes(16) + enc.update(data + bytes([pad]) * pad) + enc.finalize()
    return base64.b64encode(blob).decode()


class FanqieBoundariesTest(unittest.TestCase):
    def test_book_urls_and_enablement(self):
        self.assertEqual(fanqie.book_id_from_url(URL), '123456')
        for value in (URL + '?token=private', URL + '#reader', URL.replace('https:', 'http:'),
                      URL.replace('.com/', '.com:8443/'), URL.replace('/page/', '/search/'),
                      URL.replace('123456', '１２３'), URL.replace('https://', 'https://u:p@'), URL + '\n'):
            with self.subTest(value=value), self.assertRaises(fanqie.Error):
                fanqie.book_id_from_url(value)
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(fanqie.enabled())

    def test_enabled_does_not_mean_ready_or_live_verified(self):
        with patch.dict(os.environ, COLLECTOR_ENABLE_FANQIE='1'):
            self.assertFalse(fanqie.ready({'fanqienovel.com'}))
            with patch.object(fanqie, 'Cipher', None):
                self.assertFalse(fanqie.ready(fanqie.OFFICIAL_HOSTS))

    def test_invalid_fanqie_url_is_a_client_error_without_network(self):
        with patch.object(net, 'request') as request:
            for url in (URL + '?secret=private', URL.replace('https:', 'http:'), URL + '#reader'):
                with self.subTest(url=url), self.assertRaises(service.Error) as error:
                    service.download(url)
                self.assertEqual(error.exception.status, 400)
            request.assert_not_called()

    def test_busy_disabled_failure_and_lock_release(self):
        env = dict(COLLECTOR_ALLOWED_HOSTS=','.join(fanqie.OFFICIAL_HOSTS), COLLECTOR_ENABLE_FANQIE='1')
        with patch.dict(os.environ, env):
            service.LOCK.acquire()
            try:
                with self.assertRaises(service.Error) as error:
                    service.download(URL)
                self.assertEqual(error.exception.status, 409)
            finally:
                service.LOCK.release()
            for status in (422, 429, 504):
                with patch.object(fanqie.Client, 'download', side_effect=fanqie.Error('sanitized', status)), self.assertRaises(service.Error) as error:
                    service.download(URL)
                self.assertEqual(error.exception.status, status)
                self.assertFalse(service.LOCK.locked())
        with patch.dict(os.environ, {**env, 'COLLECTOR_ENABLE_FANQIE': '0'}), self.assertRaises(service.Error):
            service.download(URL)

    def test_deadline_and_allowed_hosts_prevent_request(self):
        with patch.object(net, 'request') as request:
            client = fanqie.Client(book_timeout=-1, hosts=fanqie.OFFICIAL_HOSTS)
            with self.assertRaises(fanqie.Error) as error:
                client.register()
            self.assertEqual(error.exception.status, 504)
            with self.assertRaises(fanqie.Error):
                fanqie.Client(hosts={'fanqienovel.com'}).register()
            request.assert_not_called()

    def test_registration_refusal_or_empty_response_does_not_invent_ids(self):
        for result in ({}, {'data': {}}, {'device_id': 0, 'install_id': 0}, {'code': 403, 'message': 'secret upstream text'}):
            with self.subTest(result=result), patch.object(net, 'request', return_value=json.dumps(result).encode()), self.assertRaises(fanqie.Error) as error:
                fanqie.Client(hosts=fanqie.OFFICIAL_HOSTS).register()
            self.assertNotIn('secret upstream text', str(error.exception))

    def test_block_and_rate_limit_do_not_switch_hosts_or_refresh_key(self):
        client = fanqie.Client(hosts=fanqie.OFFICIAL_HOSTS)
        client.device_id, client.install_id = '1', '2'
        for status in (403, 429, 504):
            with patch.object(net, 'request', side_effect=net.Error('source rejected', status)) as request, self.assertRaises(net.Error):
                client.directory('123456')
            self.assertEqual(request.call_count, 1)

    def test_container_imports_all_copied_modules_without_repo(self):
        # Honor Docker COPY statements instead of manually choosing modules, so a
        # missing COPY reproduces the prior container-only startup failure.
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            for line in (root / 'collector/Dockerfile').read_text().splitlines():
                if line.startswith('COPY collector/'):
                    for source in line.split()[1:-1]:
                        (stage / Path(source).name).write_bytes((root / source).read_bytes())
            run = subprocess.run([sys.executable, '-I', '-B', '-c',
                                  'import sys; sys.path.insert(0, sys.argv[1]); import service, fanqie, net', str(stage)],
                                 cwd=folder, capture_output=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr.decode(errors='replace'))


@unittest.skipIf(fanqie.Cipher is None, 'optional collector cryptography dependency not installed')
class EncryptedFanqieTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(fanqie, 'MIN_INTERVAL', 0)
        patcher.start(); self.addCleanup(patcher.stop)
        self.calls = []
        self.ids = [str(i) for i in range(1, 7)]
        self.rows = [{'item_id': cid, 'title': '夜归' + cid} for cid in self.ids]

    def item(self, cid):
        return dict(item_id=cid, content=encrypt(gzip.compress(f'<p>第{cid}段合成正文。</p><p>{BODY}</p>'.encode())))

    def response(self, host, path, body, headers, timeout, limit, allowed_hosts):
        p = urlsplit(path); q = parse_qs(p.query)
        self.calls.append((host, p.path, q, body, headers))
        self.assertLessEqual(timeout, 30)
        self.assertLessEqual(limit, fanqie.MAX_RESPONSE)
        self.assertNotIn('Authorization', headers)
        self.assertNotIn('NOVEL_COLLECTOR_TOKEN', headers)
        if p.path == fanqie.DEVICE_REGISTER_PATH:
            self.assertEqual(q, {'tt_data': ['a']})
            self.assertEqual(headers['Content-Type'], 'application/octet-stream; tt-data=a')
            return b'{"device_id":123,"install_id":456}'
        self.assertEqual(q['device_id'], ['123'])
        self.assertEqual(q['iid'], ['456'])
        self.assertEqual(q['aid'], ['1967'])
        if p.path == fanqie.EP_DETAIL:
            data = dict(book_name='合成测试书', author='测试作者')
        elif p.path == fanqie.EP_DIRECTORY:
            data = dict(chapters=self.rows)
        elif p.path == fanqie.EP_REGISTERKEY:
            data = dict(seed=encrypt(KEY, fanqie.AES_KEY_FIXED))
        elif p.path == fanqie.EP_BATCH_FULL:
            self.assertEqual(body, b'{}')
            self.assertEqual(q['req_type'], ['1'])
            data = dict(item_data_list=[self.item(cid) for cid in reversed(q['item_ids'][0].split(','))])
        else:
            self.fail('Unexpected endpoint ' + p.path)
        return json.dumps(dict(code=0, data=data)).encode()

    def test_entire_encrypted_book_to_ordered_utf8_and_platform_chapters(self):
        with patch.object(net, 'request', side_effect=self.response), patch.dict(os.environ,
                COLLECTOR_ALLOWED_HOSTS=','.join(fanqie.OFFICIAL_HOSTS), COLLECTOR_ENABLE_FANQIE='1'), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('must not write TXT')), \
                patch.object(Path, 'write_text', side_effect=AssertionError('must not persist device keys')):
            raw = service.download(URL)
        text = raw.decode('utf-8')
        self.assertTrue(text.startswith('书名：合成测试书\n作者：测试作者\n'))
        self.assertNotIn('<p>', text)
        self.assertLess(text.index('第1章'), text.index('第6章'))
        # A standalone collector test must not initialize host credentials when
        # importing the platform's parser (the CI repository is read-only).
        with patch.dict(os.environ, STORAGE_BACKEND='local', ADMIN_TOKEN='synthetic-collector-test'):
            from novel_blind_eval import novel
        self.assertEqual(len(novel.chapters(text)), 6)
        self.assertEqual(len(self.calls), 5)

    def test_nist_cbc_multiblock_vector_with_known_padding(self):
        # NIST SP 800-38A F.2.2; use the crypto primitive directly to cover CBC
        # block chaining independently of our synthetic encrypt helper.
        key = bytes.fromhex('2b7e151628aed2a6abf7158809cf4f3c')
        cipher = bytes.fromhex('7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2')
        dec = fanqie.Cipher(fanqie.algorithms.AES(key), fanqie.modes.CBC(bytes(range(16)))).decryptor()
        self.assertEqual((dec.update(cipher) + dec.finalize()).hex(), '6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51')

    def test_decryption_bounds_padding_invalid_key_and_gzip(self):
        seed = encrypt(KEY, fanqie.AES_KEY_FIXED)
        self.assertEqual(fanqie.decrypt_seed(seed), KEY)
        with self.assertRaises(net.Error):
            fanqie.decrypt_seed(encrypt(b'too short', fanqie.AES_KEY_FIXED))
        for value in ('not-base64', '', base64.b64encode(b'\0' * 33).decode(), encrypt(b'x' * 100)):
            with self.subTest(value=value[:20]), self.assertRaises(net.Error):
                fanqie.decrypt_seed(value)
        with patch.object(fanqie, 'MAX_CHAPTER', 200), self.assertRaises(net.Error):
            fanqie.decrypt_chapter('X' * 400, KEY)
        with self.assertRaises(net.Error):
            fanqie.decrypt_blob(base64.b64decode(encrypt(gzip.compress(b'x' * 4096))), KEY, 128)
        for value in (b'\xff', b'\0bad', b'<HTML>challenge</HTML>', b'<script>secret</script>'):
            with self.assertRaises(net.Error):
                fanqie.chapter_text(value)

    def test_duplicate_unknown_empty_or_missing_chapter_never_returns_partial_book(self):
        for mode in ('duplicate', 'unknown', 'empty', 'missing', 'bad-key', 'bad-directory', 'oversize'):
            def response(*args):
                raw = self.response(*args)
                data = json.loads(raw)
                path = urlsplit(args[1]).path
                if path == fanqie.EP_BATCH_FULL:
                    rows = data['data']['item_data_list']
                    if mode == 'duplicate': rows.append(rows[0])
                    if mode == 'unknown': rows[0]['item_id'] = '9999'
                    if mode == 'empty': rows[0]['content'] = ''
                    if mode == 'missing': data['data']['item_data_list'] = []
                    if mode == 'bad-key': rows[0]['content'] = encrypt(b'invalid', b'wrong-key-123456')
                if path == fanqie.EP_DIRECTORY and mode == 'bad-directory':
                    data['data']['chapters'].append(self.rows[0])
                return json.dumps(data).encode()
            client = fanqie.Client(hosts=fanqie.OFFICIAL_HOSTS)
            with self.subTest(mode=mode), patch.object(net, 'request', side_effect=response), \
                    patch.object(client, '_data', wraps=client._data) as calls, \
                    patch.object(fanqie, 'MAX_BYTES', 100 if mode == 'oversize' else 16*1024*1024):
                if mode == 'missing':
                    original = client._data
                    def get(path, *a, **kw):
                        return {'item_data_list': []} if path == fanqie.EP_READER_FULL else original(path, *a, **kw)
                    client._data = get
                with self.assertRaises(net.Error):
                    client.download(URL)

    def test_partial_batch_fetches_only_missing_id_and_handles_single_payload(self):
        client = fanqie.Client(hosts=fanqie.OFFICIAL_HOSTS)
        original = client._data
        single_calls = []
        def get(path, params, **kw):
            if path == fanqie.EP_READER_FULL:
                single_calls.append(params['item_id'])
                return self.item(params['item_id'])
            result = original(path, params, **kw)
            if path == fanqie.EP_BATCH_FULL:
                result['item_data_list'] = [r for r in result['item_data_list'] if r['item_id'] != '2']
            return result
        with patch.object(net, 'request', side_effect=self.response), patch.object(client, '_data', side_effect=get):
            raw = client.download(URL)
        self.assertEqual(single_calls, ['2'])
        self.assertIn('第2章', raw.decode())

    def test_web_directory_fallback_flattens_volumes_in_order(self):
        client = fanqie.Client(hosts=fanqie.OFFICIAL_HOSTS)
        with patch.object(client, '_data', side_effect=[{}, {'chapterListWithVolume': [self.rows[:3], self.rows[3:]]}]) as calls:
            result = client.directory('123456')
        self.assertEqual([cid for cid, title in result], self.ids)
        self.assertEqual(calls.call_count, 2)
        calls.assert_called_with(fanqie.EP_WEB_DIRECTORY, {'bookId': '123456'}, web=True)


if __name__ == '__main__':
    unittest.main()
