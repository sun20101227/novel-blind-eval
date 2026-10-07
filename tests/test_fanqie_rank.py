"""Captured public metadata replay; never fetch chapters or call a model."""
import copy
import json
import os
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
import unittest
from unittest.mock import patch

from collector import fanqie_rank, service
import test_downloads
from novel_blind_eval import downloads, server

FIXTURE = Path(__file__).parent / 'fixtures' / 'fanqie-rank-20261007.json'


class FanqieRankTest(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(FIXTURE.read_text(encoding='utf-8'))

    def test_captured_real_structure_ids_order_and_font_placeholder(self):
        items = fanqie_rank.parse_response(self.payload, '0_2_1139', 3)
        self.assertEqual([b['item_id'] for b in items],
                         ['7231424472606051384', '7423691438321323070', '7638631629665078297'])
        self.assertEqual(set(items[0]), {'item_id', 'title', 'url'})
        self.assertEqual(items[0]['url'], 'https://fanqienovel.com/page/7231424472606051384')
        self.assertIn('书名请在原站查看', items[0]['title'])
        self.assertNotIn('abstract', json.dumps(items))
        self.assertIn('offset=0&limit=10', fanqie_rank.query_url('0_2_1139', 1))

    def test_changed_challenge_or_invalid_structures_fail_closed(self):
        cases = [None, {'code': 1, 'data': {}}, {'code': False, 'data': {}}, {'code': 0, 'data': {}}]
        for value in [[], self.payload['data']['book_list'] * 2]:
            body = copy.deepcopy(self.payload); body['data']['book_list'] = value; cases.append(body)
        for key, value in [('bookId', '../../secret'), ('currentPos', 2), ('curent_category_id', 1141), ('bookName', '')]:
            body = copy.deepcopy(self.payload); body['data']['book_list'][0][key] = value; cases.append(body)
        body = copy.deepcopy(self.payload); body['data']['book_list'][1]['bookId'] = body['data']['book_list'][0]['bookId']; cases.append(body)
        for body in cases:
            with self.subTest(body=str(body)[:60]), self.assertRaises(ValueError):
                fanqie_rank.parse_response(body, '0_2_1139', 1)
        for category, limit in [('https://evil.test', 1), ('0_2_1139&token=x', 1), ('0_2_1139', 11), ('0_2_1139', True)]:
            with self.assertRaises(ValueError): fanqie_rank.query_url(category, limit)

    def test_explicit_enable_allowlists_and_credential_free_request(self):
        env = dict(COLLECTOR_FANQIE_RANK_ENABLED='1', COLLECTOR_ALLOWED_HOSTS='fanqienovel.com',
                   COLLECTOR_DISCOVERY_ALLOWED_HOSTS='fanqienovel.com',
                   COLLECTOR_DISCOVERY_TOKEN='DO-NOT-FORWARD', NOVEL_COLLECTOR_TOKEN='DO-NOT-FORWARD')
        with patch.dict(os.environ, env), patch.object(service, 'validate_url'), \
                patch.object(service, '_discovery_fetch', return_value=self.payload) as fetch:
            self.assertEqual(len(service.discover_fanqie('0_2_1139', 1)), 1)
            req = fetch.call_args.args[0]
            self.assertEqual(req.get_method(), 'GET')
            self.assertIsNone(req.data)
            self.assertNotIn('authorization', dict((k.lower(), v) for k, v in req.header_items()))
            self.assertNotIn('DO-NOT-FORWARD', str(req.header_items()))
            for changes in [dict(COLLECTOR_FANQIE_RANK_ENABLED='0'), dict(COLLECTOR_DISCOVERY_ALLOWED_HOSTS='other.test')]:
                with patch.dict(os.environ, changes), self.assertRaises(service.Error):
                    service.discover_fanqie('0_2_1139', 1)
            with patch.object(service.subprocess, 'run') as java, self.assertRaises(service.Error):
                # validate_url is mocked above; supply the parsed fixed origin.
                from urllib.parse import urlsplit
                service.validate_url.return_value = urlsplit('https://fanqienovel.com/page/7231424472606051384')
                service.download('https://fanqienovel.com/page/7231424472606051384')
            java.assert_not_called()

    def test_native_discovery_never_enqueues_and_keeps_external_path(self):
        fx = test_downloads.DownloadTest(); self.addCleanup(fx.doCleanups); fx.setUp()
        source = dict(id='native', name='公开榜单', adapter=fanqie_rank.PROVIDER, enabled=True,
                      rights_scope='仅核对公开书单，不下载正文', category='0_2_1139', interval_seconds=3600, max_batch=1)
        downloads.configure_discovery(dict(sources=[source]))
        items = fanqie_rank.parse_response(self.payload, '0_2_1139', 1)
        with patch.object(downloads, 'request_json', return_value=dict(items=items)) as request:
            result = downloads.discover_due()
        self.assertEqual(request.call_args.args[0], '/discover/fanqie')
        self.assertEqual(result['state'], 'discovery_only')
        self.assertEqual(result['discovered'], 1)
        self.assertEqual(result['queued'], 0)
        self.assertFalse(result['download_ready'])
        self.assertFalse(downloads.listing()['items'])
        self.assertEqual(downloads.discovery_status()['sources'][0]['adapter'], fanqie_rank.PROVIDER)
        with self.assertRaises(server.ApiError):
            downloads.configure_discovery(dict(sources=[{**source, 'max_batch': 11}]))
        row = dict(adapter='collector-discover-v1', config='{"category":"hot"}', max_batch=1)
        with patch.object(downloads, 'request_json', return_value=dict(items=[])) as request:
            self.assertEqual(downloads._discover_source(row), [])
        self.assertEqual(request.call_args.args[0], '/discover')

    def test_native_collector_http_requires_auth_and_replays_capture(self):
        listener = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        worker = threading.Thread(target=listener.serve_forever, daemon=True); worker.start()
        token = 'synthetic-rank-collector-token'
        url = 'http://127.0.0.1:%d/discover/fanqie' % listener.server_port
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with patch.dict(os.environ, NOVEL_COLLECTOR_TOKEN=token, COLLECTOR_FANQIE_RANK_ENABLED='1',
                            COLLECTOR_ALLOWED_HOSTS='fanqienovel.com', COLLECTOR_DISCOVERY_ALLOWED_HOSTS='fanqienovel.com'), \
                    patch.object(service, 'validate_url'), patch.object(service, '_discovery_fetch', return_value=self.payload) as fetch:
                body = json.dumps(dict(category='0_2_1139', limit=1)).encode()
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(urllib.request.Request(url, data=body), timeout=3)
                self.assertEqual(caught.exception.code, 401); caught.exception.close(); fetch.assert_not_called()
                with opener.open(urllib.request.Request(url, data=body, headers={'Authorization': 'Bearer ' + token}), timeout=3) as response:
                    result = json.load(response)
                self.assertEqual(result, dict(items=fanqie_rank.parse_response(self.payload, '0_2_1139', 1)))
        finally:
            listener.shutdown(); listener.server_close(); worker.join(3)
