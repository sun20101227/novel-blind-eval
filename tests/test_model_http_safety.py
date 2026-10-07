"""Real loopback sockets exercise redirects and absolute network deadlines."""
import io
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from novel_blind_eval import llm, models, model_transport as t


class NetworkSafety(unittest.TestCase):
    def test_slow_dns_releases_caller_and_never_sends_a_late_request(self):
        released = threading.Event()
        completed = threading.Event()
        original = t.socket.getaddrinfo
        def resolve(*args, **kwargs):
            released.wait(2)
            try:
                return original(*args, **kwargs)
            finally:
                completed.set()
        started = time.monotonic()
        with patch.object(t.socket, 'getaddrinfo', side_effect=resolve):
            try:
                with self.assertRaises(t.ModelError):
                    with t.open_request(t.urllib.request.Request(self.ep['base_url'], data=b'{}'), .1):
                        self.fail('late result accepted')
                self.assertLess(time.monotonic()-started, .6)
            finally:
                released.set()
                self.assertTrue(completed.wait(2))
        self.assertEqual(self.requests, [])

    def setUp(self):
        from model_budget_fixture import isolate_model_budget
        isolate_model_budget(self)
        self.mode, self.code, self.requests, self.stolen = 'redirect', 302, [], []
        owner = self
        class Target(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self): owner.stolen.append(dict(self.headers)); self.send_error(500)
            do_POST = do_GET
        self.target = ThreadingHTTPServer(('127.0.0.1', 0), Target)
        class Source(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                owner.requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.respond()
            def do_GET(self): owner.requests.append({}); self.respond()
            def respond(self):
                try:
                    if owner.mode == 'redirect':
                        self.send_response(owner.code)
                        self.send_header('Location', f'http://localhost:{owner.target.server_port}/private?synthetic-secret')
                        self.end_headers(); return
                    if owner.mode == 'header':
                        self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: '); self.wfile.flush()
                        for _ in range(40):
                            self.wfile.write(b'x'); self.wfile.flush(); time.sleep(.02)
                        self.wfile.write(b'\r\n\r\n'); return
                    self.send_response(200)
                    if owner.mode == 'sse': self.send_header('Content-Type', 'text/event-stream')
                    if owner.mode == 'chunk': self.send_header('Transfer-Encoding', 'chunked')
                    self.end_headers()
                    if owner.mode == 'oversize': self.wfile.write(b'x' * (t.MAX_RESPONSE + 1)); return
                    if owner.mode == 'disconnect': self.wfile.write(b'data: {'); return
                    data = b'data: ' if owner.mode == 'sse' else b'{' if owner.mode == 'json' else b'F'
                    for _ in range(40):
                        self.wfile.write(data); self.wfile.flush(); time.sleep(.02)
                except (OSError, ValueError): pass
        self.source = ThreadingHTTPServer(('127.0.0.1', 0), Source)
        for server in (self.source, self.target):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        self.ep = dict(base_url=f'http://127.0.0.1:{self.source.server_port}/v1', model='fake', key='synthetic-private-key')

    def test_no_redirects_for_all_protocols_legacy_or_discovery(self):
        for code in (301,302,303,307,308):
            self.code = code
            for protocol in (*t.PROTOCOLS, 'legacy', 'discovery'):
                with self.subTest(code=code, protocol=protocol):
                    with self.assertRaises((t.ModelError, llm.LLMError)) as caught:
                        if protocol == 'legacy': llm.chat([], ep=self.ep, timeout=1)
                        elif protocol == 'discovery': t.discover(self.ep['base_url'], 'openai', self.ep['key'])
                        else: t.complete({**self.ep, 'protocol':protocol}, [], timeout=1)
                    self.assertNotIn('synthetic', str(caught.exception))
        self.assertEqual(len(self.requests), 30)
        self.assertEqual(self.stolen, [])

    def test_drip_deadline_releases_slot_without_retry_or_late_result(self):
        for mode in ('header','json','sse','chunk'):
            self.mode = mode
            for legacy in (False, True):
                with self.subTest(mode=mode, legacy=legacy):
                    before = len(self.requests); started = time.monotonic()
                    ep = self.ep if legacy else {**self.ep, 'protocol':'openai'}
                    with self.assertRaises(llm.LLMError) as caught:
                        llm.chat([], ep=ep, timeout=.15, attempts=3)
                    self.assertTrue(caught.exception.uncertain)
                    self.assertLess(time.monotonic()-started, .7)
                    self.assertEqual(len(self.requests), before+1)
                    self.assertEqual(models._inflight, 0)

    def test_size_limit_applies_to_legacy_and_new_readers(self):
        self.mode = 'oversize'
        with patch.object(t, 'MAX_RESPONSE', 1024):
            for ep in (self.ep, {**self.ep, 'protocol':'openai'}):
                with self.assertRaisesRegex(llm.LLMError, '大小限制'):
                    llm.chat([], ep=ep, timeout=2)
        with patch.object(t, 'MAX_RESPONSE', 8):
            with self.assertRaisesRegex(t.ModelError, '大小限制'):
                t.read_json(io.BytesIO(b'{"value":"long"}'), time.monotonic()+1)

    def test_legacy_request_shape_preserved(self):
        response = b'{"choices":[{"message":{"content":"OK"},"finish_reason":"stop"}]}'
        with patch.object(t, 'open_request', return_value=io.BytesIO(response)) as call:
            self.assertEqual(llm.chat([{'role':'user','content':'write'}], ep=self.ep, temperature=.3, max_tokens=123, stream=False), 'OK')
        body = json.loads(call.call_args.args[0].data)
        self.assertEqual(body, dict(model='fake', messages=[{'role':'user','content':'write'}], temperature=.3, max_tokens=123, stream=False))
