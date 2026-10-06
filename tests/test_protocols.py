"""Four protocol adapters over a real isolated HTTP server, no paid provider calls."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from novel_blind_eval import model_transport as t


class Protocols(unittest.TestCase):
    def setUp(self):
        self.seen = []
        seen = self.seen
        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append((self.path, dict(self.headers), None))
                self.send_response(200); self.end_headers()
                if self.path.startswith('/gemini/'):
                    data = {'models':[{'name':'models/b'}]} if 'pageToken=' in self.path else {'models':[{'name':'models/a'}], 'nextPageToken':'page 2'}
                else:
                    data = {'data':[{'id':'b'}]} if 'after' in self.path else {'data':[{'id':'a'}], 'has_more':True, 'last_id':'a'}
                self.wfile.write(json.dumps(data).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append((self.path, dict(self.headers), body))
                if self.path.startswith('/error'):
                    self.send_response(int(self.path.split('/')[2])); self.end_headers()
                    self.wfile.write(b'synthetic-sensitive-payload'); return
                if self.path.startswith('/redirect'):
                    self.send_response(307); self.send_header('Location','/stolen'); self.end_headers(); return
                mode = self.path.split('/')[1]
                stream = body.get('stream', ':streamGenerate' in self.path)
                if mode == 'openai':
                    normal = {'choices':[{'message':{'content':'OK'},'finish_reason':'stop'}],'usage':{'total_tokens':3}}
                    events = [{'choices':[{'delta':{'content':'OK'},'finish_reason':'stop'}],'usage':{'total_tokens':3}}, '[DONE]']
                elif mode == 'responses':
                    normal = {'output':[{'type':'message','content':[{'type':'output_text','text':'OK'}]}], 'status':'completed','usage':{'input_tokens':1,'output_tokens':2}}
                    events = [{'type':'response.output_text.delta','delta':'OK'}, {'type':'response.completed','response':normal}]
                elif mode == 'anthropic':
                    normal = {'content':[{'type':'text','text':'OK'}],'stop_reason':'end_turn','usage':{'input_tokens':1,'output_tokens':2}}
                    events = [{'type':'message_start','message':{'usage':{'input_tokens':1}}}, {'type':'content_block_delta','delta':{'type':'text_delta','text':'OK'}}, {'type':'message_delta','delta':{'stop_reason':'end_turn'},'usage':{'output_tokens':2}}, {'type':'message_stop'}]
                else:
                    normal = {'candidates':[{'content':{'parts':[{'text':'OK'}]},'finishReason':'STOP'}], 'usageMetadata':{'totalTokenCount':3}}
                    events = [normal]
                if body.get('model') == 'truncated':
                    normal = {'choices':[{'message':{'content':'partial'},'finish_reason':'length'}]}
                    events = [{'choices':[{'delta':{'content':'partial'}}]}]
                if body.get('model') == 'empty':
                    normal = {'choices':[{'message':{'content':''},'finish_reason':'stop'}]}
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream' if stream else 'application/json')
                self.send_header('x-request-id','stub-request'); self.end_headers()
                if stream:
                    for event in events:
                        data = event if isinstance(event,str) else json.dumps(event)
                        self.wfile.write(('data: '+data+'\n\n').encode())
                else:
                    self.wfile.write(json.dumps(normal).encode())
        self.server = ThreadingHTTPServer(('127.0.0.1',0),Stub)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)
        self.root = f'http://127.0.0.1:{self.server.server_port}'

    def ep(self, protocol='openai', path=None, model='mock'):
        return dict(protocol=protocol, base_url=self.root+'/'+(path or protocol), model=model,key='fake-only')

    def test_all_protocols_normal_stream_headers_usage_and_paths(self):
        for protocol in t.PROTOCOLS:
            for stream in (False,True):
                with self.subTest(protocol=protocol,stream=stream):
                    result = t.complete(self.ep(protocol), [{'role':'system','content':'style'},{'role':'user','content':'write'}], stream=stream)
                    self.assertEqual(result.text, 'OK'); self.assertEqual(result.usage['total_tokens'],3)
                    self.assertEqual(result.request_id,'stub-request')
                    path,headers,body = self.seen[-1]
                    header = 'X-api-key' if protocol=='anthropic' else 'X-goog-api-key' if protocol=='gemini' else 'Authorization'
                    self.assertIn('fake-only',{k.lower():v for k,v in headers.items()}[header.lower()])
                    self.assertNotIn('fake-only',path)

    def test_discovery_pagination(self):
        for protocol in ('openai','anthropic','gemini'):
            self.assertEqual(t.discover(self.root+'/'+protocol,protocol,'fake-only'),['a','b'])
        self.assertIn('after=a',self.seen[1][0]); self.assertIn('after_id=a',self.seen[3][0])
        self.assertIn('pageToken=page+2',self.seen[5][0])

    def test_truncation_empty_and_uncertain_disconnect(self):
        for stream,model in ((False,'truncated'),(True,'truncated'),(False,'empty')):
            with self.assertRaises(t.ModelError) as caught:
                t.complete(self.ep(model=model),[],stream=stream)
            self.assertFalse(caught.exception.retryable)
            if stream:
                self.assertTrue(caught.exception.uncertain)

    def test_errors_sanitized_retry_policy_and_redirect_blocked(self):
        for code in (400,401,403,429,502):
            with self.assertRaises(t.ModelError) as caught:
                t.complete(self.ep(path='error/'+str(code)),[],stream=False)
            self.assertNotIn('sensitive',str(caught.exception))
            self.assertEqual(caught.exception.retryable,code in (429,502))
        count=len(self.seen)
        with self.assertRaisesRegex(t.ModelError,'重定向'):
            t.complete(self.ep(path='redirect'),[])
        self.assertEqual(len(self.seen),count+1)

    def test_address_and_unsupported_reasoning_validation(self):
        self.assertEqual(t.normalize_url('api.yachiyo8000.cn'),'https://api.yachiyo8000.cn/v1')
        self.assertEqual(t.normalize_url('https://x.invalid/proxy/v1/chat/completions'),'https://x.invalid/proxy/v1')
        for invalid in ('http://public.invalid','https://user:key@x.invalid','https://x.invalid?a=b'):
            with self.assertRaises(ValueError): t.normalize_url(invalid)
        with self.assertRaises(t.ModelError):
            t.request_body({**self.ep('anthropic'),'parameters':{'reasoning':'high','temperature':.5}},[],1000,.5,False)


if __name__ == '__main__':
    unittest.main()
