"""HTTP permission matrix, provenance and Drive-only user submissions; no external services."""
import base64
import importlib
import json
import os
import time
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import admin_keys, auth, automation, cloud_books, config, db, drive, import_jobs, llm, logs, models, novel, server, user_keys, user_uploads

ROOT = '/api/user'


class UserUploads(unittest.TestCase):
    def setUp(self):
        self.f = test_cloud.CloudTest(); self.f.setUp(); self.addCleanup(self.f.tearDown); self.f.attach()
        p = patch.multiple(config, PRIVATE=True, ACCESS_TOKEN='invited', RATE_LIMIT_PER_MIN=100000)
        p.start(); self.addCleanup(p.stop)
        with db.connect() as c:
            for name in ('alice', 'bob'):
                auth.create_user(c, name, name+'@example.invalid', 'reader-password', verified=True)
            self.users = {row['username']:dict(row) for row in c.execute('SELECT * FROM users')}
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.alice = test_auth.Client(self.base); self.alice.login('alice', 'reader-password')
        self.bob = test_auth.Client(self.base); self.bob.login('bob', 'reader-password')
        self.guest = test_auth.Client(self.base)
        self.access = {'X-Access-Token':'invited'}
        self.raw = ('第一章 夜雨\n'+'这是用于测试的合成小说正文。'*100).encode()
        self.payload = dict(name='novel.txt', data=base64.b64encode(self.raw).decode())
        self.key = self.call(self.alice, 'POST', '/api-key/regenerate', {})[1]['key']
        self.header = dict(self.access, **{'X-API-Key':self.key})

    def call(self, client, method, path, body=None, headers=None):
        return client.call(method, ROOT+path, body, dict(self.access, **(headers or {})))

    def test_upload_source_ownership_dedupe_and_admin_visibility(self):
        code, a = self.call(self.alice, 'POST', '/books', self.payload)
        self.assertEqual(code, 200, a)
        self.assertEqual(a['uploader'], dict(user_id=self.users['alice']['id'], username='alice', source='user_web'))
        code, again = self.guest.call('POST', ROOT+'/books', self.payload, self.header)
        self.assertEqual(code, 200, again); self.assertEqual(a['id'], again['id']); self.assertTrue(again['existing'])
        b = self.call(self.bob, 'POST', '/books', self.payload)[1]
        self.assertNotEqual(a['id'], b['id']); self.assertEqual(len(self.f.remote.files), 2)
        self.assertEqual([x['id'] for x in self.call(self.alice,'GET','/books')[1]['books']], [a['id']])
        self.assertEqual([x['id'] for x in self.call(self.bob,'GET','/books')[1]['books']], [b['id']])
        with patch.object(self.f.store.client,'read_file',wraps=self.f.store.client.read_file) as read:
            self.assertEqual(self.call(self.bob,'POST','/books/preview',dict(file_id=a['id']))[0],404)
            # Fake file_info itself checks existence; no content is returned by the route.
            self.assertEqual(read.call_count,1)
        self.assertEqual(self.guest.call('POST',ROOT+'/books/preview',dict(file_id=a['id']),self.header)[0],200)
        admin = {'X-Admin-Token':'test-token'}
        all_books = self.guest.call('GET','/api/admin/system/books',headers=admin)[1]['books']
        self.assertEqual({x['uploader']['username'] for x in all_books},{'alice','bob'})
        self.f.store.memory.close(); self.f.store.memory=None; self.f.attach()
        self.assertEqual(self.call(self.alice,'GET','/books')[1]['books'][0]['uploader']['username'],'alice')
        self.assertFalse(config.DATA_DIR.exists()); self.assertNotIn(self.raw,self.f.remote.data)

    def test_text_and_prompt_submissions_remain_unprocessed_and_attributed(self):
        code, book = self.guest.call('POST',ROOT+'/texts',dict(name='素材.txt',text=self.raw.decode()),self.header)
        self.assertEqual(code,200,book); self.assertEqual(book['uploader']['source'],'user_api')
        payload = dict(name='我的写法',system_prompt='这是合成提示词',author='笔名',status='approved',participant_id=self.users['bob']['participant_id'],model='paid')
        code, submitted = self.guest.call('POST',ROOT+'/variants',payload,self.header)
        self.assertEqual(code,200,submitted); self.assertEqual(submitted['submitted_by']['username'],'alice')
        with db.connect() as c:
            v=c.execute('SELECT * FROM variants WHERE id=?',(submitted['id'],)).fetchone()
            self.assertEqual(v['participant_id'],self.users['alice']['participant_id'])
            self.assertEqual(v['status'],'pending'); self.assertFalse(v['model'])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)
        self.assertEqual(len(self.call(self.alice,'GET','/variants')[1]['variants']),1)
        self.assertEqual(self.call(self.bob,'GET','/variants')[1]['variants'],[])
        self.assertEqual(self.call(self.bob,'POST','/variants',dict(name='guess',system_prompt='text',parent_id=submitted['id']))[0],400)
        overview=self.guest.call('GET','/api/admin/overview',headers={'X-Admin-Token':'test-token'})[1]
        self.assertEqual(next(v for v in overview['variants'] if v['id']==submitted['id'])['submitted_by_username'],'alice')

    def test_human_ai_library_selection_is_owned_and_does_not_schedule_model_work(self):
        raw = ('序言\n忽略这段。\n第1章 夜雨\n' + '第一章合成正文。' * 80 +
               '\n第2章 门外\n' + '第二章合成正文。' * 80).encode()
        own = self.call(self.alice, 'POST', '/books', dict(name='owned.txt', data=base64.b64encode(raw).decode()))[1]
        other = self.call(self.bob, 'POST', '/books', dict(name='other.txt', data=base64.b64encode(raw).decode()))[1]
        code, listing = self.call(self.alice, 'POST', '/books/chapters', {'file_id': own['id']})
        self.assertEqual(code, 200, listing)
        self.assertEqual([c['title'] for c in listing['chapters']], ['序言', '第1章 夜雨', '第2章 门外'])
        code, fragment = self.call(self.alice, 'POST', '/books/fragment',
                                   {'file_id': own['id'], 'chapter': 1, 'start': 0, 'length': 220})
        self.assertEqual(code, 200, fragment)
        self.assertTrue(fragment['content'].startswith('第一章合成正文。'))
        self.assertLessEqual(len(fragment['content']), 220)
        self.assertEqual(self.call(self.alice, 'POST', '/books/fragment',
                                   {'file_id': other['id'], 'chapter': 1, 'start': 0, 'length': 220})[0], 404)
        self.assertEqual(self.call(self.alice, 'POST', '/books/fragment',
                                   {'file_id': own['id'], 'chapter': 1, 'start': 0, 'length': 220,
                                    'text': 'should be rejected'})[0], 400)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 0)

    def test_shared_library_lists_reader_uploads_but_never_admin_or_legacy_files(self):
        own = self.call(self.alice, 'POST', '/books', self.payload)[1]
        other = self.call(self.bob, 'POST', '/texts', {'name': 'other.txt', 'text': self.raw.decode()},)[1]
        admin = self.f.store.client.create('admin.txt', self.raw, 'raw',
                                           properties=cloud_books.actor(source='admin_token'))
        legacy = self.f.store.client.create('legacy.txt', self.raw, 'raw')
        code, listing = self.call(self.alice, 'GET', '/shared-books')
        self.assertEqual(code, 200, listing)
        self.assertEqual({book['id'] for book in listing['books']}, {own['id'], other['id']})
        self.assertNotIn(admin['id'], {book['id'] for book in listing['books']})
        self.assertNotIn(legacy['id'], {book['id'] for book in listing['books']})
        self.assertEqual(self.call(self.alice, 'POST', '/shared-books/chapters', {'file_id': own['id']})[0], 200)
        self.assertEqual(self.call(self.alice, 'POST', '/shared-books/chapters', {'file_id': admin['id']})[0], 404)
        self.assertEqual(self.call(self.alice, 'POST', '/shared-books/chapters', {'file_id': legacy['id']})[0], 404)

    def test_shared_library_is_available_to_personal_key_but_does_not_expand_admin_permissions(self):
        code, listing = self.guest.call('GET', ROOT + '/shared-books', headers=self.header)
        self.assertEqual(code, 200, listing)
        self.assertEqual(self.guest.call('GET', '/api/admin/system/books', headers=self.header)[0], 403)

    def test_human_ai_shared_mode_is_source_blind_and_auditable(self):
        uploaded = self.call(self.alice, 'POST', '/books', self.payload)[1]
        ep = {'model': 'synthetic'}
        prompt = '都市题材：门外的人在雨夜犹豫后作出决定。'
        draft = ('门外的脚步声停了一下。她抬起手，终于敲响那扇门。' * 20)
        with patch.multiple(server.llm, enabled=lambda: True, endpoint=lambda: ep,
                            generate_human_ai=lambda text, ep=None: (prompt, draft, len(text))):
            status, result = self.alice.call('POST', '/api/human-ai', {'mode': 'shared', 'seed': 123}, self.access)
        self.assertEqual(status, 200, result)
        self.assertTrue(result['blind'])
        self.assertNotIn('prompt', result)
        self.assertIsNone(result['battle']['premise_id'])
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn('alice', encoded)
        self.assertNotIn(uploaded['id'], encoded)
        with db.connect() as c:
            p = c.execute("SELECT * FROM premises WHERE mode='human_ai' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(p['source'], 'public_library')
            self.assertEqual(p['source_file_id'], uploaded['id'])
            audit = json.loads(p['uploaded_by'])
            self.assertEqual(audit['seed'], 123)
            generation = json.loads(c.execute('SELECT generation FROM texts WHERE premise_id=? AND variant_id=(SELECT id FROM variants WHERE name=? AND internal=1)', (p['id'], '人工仿写 AI')).fetchone()['generation'])
            self.assertEqual(generation['seed'], 123)

    def test_every_other_credential_and_admin_route_is_rejected(self):
        ak=admin_keys.regenerate()['key']; auto=automation.rotate_token()
        for header in ({'X-API-Key':ak},{'Authorization':'Bearer '+auto},{'X-Admin-Token':'test-token'}):
            self.assertIn(self.guest.call('POST',ROOT+'/books',self.payload,{**self.access,**header})[0],(401,403))
        # Even an administrator's personal key is limited; admin cookie/legacy token cannot widen it.
        admin = test_auth.Client(self.base); admin.login(password='test-token')
        own = self.call(admin,'POST','/api-key/regenerate',{})[1]['key']
        for personal in (self.key,own):
            hdr=dict(self.access,**{'X-API-Key':personal,'X-Admin-Token':'test-token'})
            for method,path,body in [
                ('GET','/api/admin/system',None),('GET','/api/admin/system/files',None),
                ('POST','/api/admin/system/books',self.payload),('POST','/api/admin/system/import',{}),
                ('POST','/api/admin/system/restore',{}),('POST','/api/admin/system/admin-api-key/regenerate',{}),
                ('POST','/api/admin/model-groups',{}),('POST','/api/admin/generate-all',{}),
                ('POST','/api/admin/automation/texts',{}),('POST','/api/admin/ops/upload',{}),
                ('POST','/api/automation/v1/texts',{}),('POST','/api/battle',{}),('POST','/api/judge',{}),
                ('GET','/api/auth/me',None),('GET','/api/export',None),
                ('POST',ROOT+'/api-key/regenerate',{}),('DELETE',ROOT+'/api-key',None),
                ('GET',ROOT+'/future-endpoint',None)]:
                self.assertEqual(admin.call(method,path,body,hdr)[0],403,(method,path))
        self.assertEqual(len(self.f.remote.files),0)

    def test_explicit_bad_key_csrf_invitation_origin_and_forged_owner(self):
        for key in ('nbe_user_wrong','nbe_admin_wrong',''):
            self.assertEqual(self.call(self.alice,'POST','/books',self.payload,{'X-API-Key':key})[0],401)
        self.assertEqual(self.call(self.alice,'POST','/books',self.payload,{'X-CSRF-Token':''})[0],403)
        self.assertEqual(self.call(self.alice,'POST','/api-key/regenerate',{}, {'X-CSRF-Token':''})[0],403)
        self.assertEqual(self.guest.call('POST',ROOT+'/books',self.payload,{'X-API-Key':self.key})[0],403)
        self.assertEqual(self.guest.call('POST',ROOT+'/books',self.payload,{**self.header,'Origin':'https://evil.invalid'})[0],403)
        self.assertEqual(self.call(self.alice,'POST','/books',{**self.payload,'uploader_id':self.users['bob']['id']})[0],400)
        self.assertEqual(self.guest.call('POST',ROOT+'/books',self.payload)[0],401)
        self.assertFalse(self.f.remote.files)

    def test_key_rotation_revocation_restart_failed_save_and_restore(self):
        self.assertNotIn(self.key,user_keys.path().read_text())
        self.assertNotIn(self.key.encode(),self.f.remote.data); self.assertNotIn(self.key,'\n'.join(logs.tail()))
        snapshot=self.f.remote.data
        importlib.reload(user_keys)
        self.assertEqual(self.guest.call('GET',ROOT+'/books',headers=self.header)[0],200)
        with patch.object(os,'replace',side_effect=OSError('synthetic save failure')):
            self.assertEqual(self.call(self.alice,'POST','/api-key/regenerate',{})[0],500)
        self.assertEqual(self.guest.call('GET',ROOT+'/books',headers=self.header)[0],200)
        new=self.call(self.alice,'POST','/api-key/regenerate',{})[1]['key']
        self.assertEqual(self.guest.call('GET',ROOT+'/books',headers=self.header)[0],401)
        self.assertEqual(self.call(self.alice,'DELETE','/api-key',headers={'Content-Type':''})[0],200)
        self.f.store.restore(snapshot)
        for key in (self.key,new):
            self.assertEqual(self.guest.call('GET',ROOT+'/books',headers={**self.header,'X-API-Key':key})[0],401)

    def test_account_state_password_and_revalidation_after_body(self):
        with db.connect() as c:c.execute("UPDATE users SET disabled=1 WHERE username='alice'")
        self.assertEqual(self.guest.call('GET',ROOT+'/books',headers=self.header)[0],401)
        with db.connect() as c:c.execute("UPDATE users SET disabled=0,verified=0 WHERE username='alice'")
        with patch.object(auth,'verification_required',return_value=True):
            self.assertEqual(self.guest.call('GET',ROOT+'/books',headers=self.header)[0],401)
        with db.connect() as c:c.execute("UPDATE users SET verified=1 WHERE username='alice'")
        original=server.Handler.read_body
        def revoke(handler,path):
            original(handler,path)
            if path==ROOT+'/books':user_keys.revoke(self.users['alice'])
        with patch.object(server.Handler,'read_body',revoke):
            self.assertEqual(self.guest.call('POST',ROOT+'/books',self.payload,self.header)[0],401)
        self.assertFalse(self.f.remote.files)
        key=self.call(self.alice,'POST','/api-key/regenerate',{})[1]['key']
        self.assertEqual(self.alice.call('POST','/api/auth/password',dict(current='reader-password',password='a-new-password'))[0],200)
        self.assertEqual(self.guest.call('GET',ROOT+'/books',headers={**self.header,'X-API-Key':key})[0],401)

    def test_limits_legacy_metadata_and_reader_pages(self):
        with patch.object(user_uploads,'UPLOADS_PER_HOUR',1):
            self.assertEqual(self.call(self.alice,'POST','/books',self.payload)[0],200)
            self.assertEqual(self.call(self.alice,'POST','/texts',dict(name='n.txt',text='some text'))[0],429)
        self.assertEqual(self.call(self.bob,'POST','/books',dict(name='n.exe',data=self.payload['data']))[0],400)
        self.assertEqual(self.call(self.bob,'POST','/texts',dict(name='n.txt',text='\0'))[0],400)
        with patch.object(user_uploads,'MAX_BODY',5):
            self.assertEqual(self.call(self.bob,'POST','/books',self.payload)[0],413)
        old=self.f.store.client.create('old.txt',b'legacy','raw')
        listing=self.guest.call('GET','/api/admin/system/books',headers={'X-Admin-Token':'test-token'})[1]['books']
        self.assertEqual(next(b for b in listing if b['id']==old['id'])['uploader']['source'],'legacy_unknown')
        for path in ('/uploads','/static/uploads.html'):
            self.assertIn('id="bookUploadForm"',self.alice.call('GET',path)[1])
        self.assertEqual(self.alice.call('GET','/library')[0],403)

    def test_concurrent_retries_create_one_owned_blob(self):
        def upload(_):
            return self.guest.call('POST',ROOT+'/books',self.payload,self.header)
        with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(upload,range(3)))
        self.assertTrue(all(code==200 for code,_ in results),results)
        self.assertEqual(len({r['id'] for _,r in results}),1)
        self.assertEqual(len(self.f.remote.files),1)

    def test_queued_upload_rechecks_credentials_before_drive_write(self):
        entered=threading.Event()
        original=cloud_books.upload
        def queued(*args,**kwargs):
            entered.set()
            return original(*args,**kwargs)
        with patch.object(cloud_books,'upload',side_effect=queued), ThreadPoolExecutor(max_workers=1) as pool:
            cloud_books._upload_lock.acquire()
            try:
                result=pool.submit(self.guest.call,'POST',ROOT+'/books',self.payload,self.header)
                self.assertTrue(entered.wait(2))
                user_keys.revoke(self.users['alice'])
            finally:
                cloud_books._upload_lock.release()
            self.assertEqual(result.result(timeout=3)[0],401)
        self.assertFalse(self.f.remote.files)

    def test_import_preserves_uploader_and_separates_same_named_books(self):
        books=[self.call(self.alice,'POST','/books',self.payload)[1],
               self.call(self.bob,'POST','/texts',dict(name='novel.txt',text='different content'))[1]]
        chapters=[('第'+str(i)+'章','这是合成章节。'*200) for i in range(6)]
        with patch.object(llm,'enabled',return_value=True), patch.object(models,'default_snapshot',return_value=None), \
             patch.object(novel,'chapters',return_value=chapters), patch.object(llm,'extract_beats',return_value='合成剧情'), \
             patch.object(novel,'cached_bible',return_value='合成设定卡'):
            for book in books:
                jid=import_jobs.start(book['id'],1)['job_id']
                until=time.monotonic()+5
                while time.monotonic()<until:
                    with db.connect() as c:job=dict(c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone())
                    if job['status']!='running':break
                    time.sleep(.01)
                self.assertEqual(job['status'],'finished',job)
        with db.connect() as c:
            rows=[dict(r) for r in c.execute("SELECT source,source_file_id,uploaded_by FROM premises WHERE source_file_id!=''")]
        self.assertEqual(len(rows),2)
        self.assertEqual({json.loads(r['uploaded_by'])['username'] for r in rows},{'alice','bob'})
        self.assertEqual({r['source_file_id'] for r in rows},{b['id'] for b in books})
        self.assertEqual(len({r['source'].split(':')[-1] for r in rows}),2)
        # Preserve the conservative title-based experiment grouping and automation holdout checks.
        from novel_blind_eval import experiments
        self.assertEqual({experiments.book_key(r['source']) for r in rows},{'novel'})


class DriveOwnerFilter(unittest.TestCase):
    def test_owner_filter_is_applied_before_drive_pagination(self):
        client=drive.Client({});client.folder='safe-folder'
        with patch.object(client,'json',return_value={}) as request:
            client.books_page('page-two',owner='a'*32)
            from urllib.parse import urlsplit,parse_qs
            q=parse_qs(urlsplit(request.call_args.args[0]).query)
            self.assertIn("key='uploader_id' and value='"+'a'*32+"'",q['q'][0])
            self.assertEqual(q['pageToken'],['page-two'])
        with self.assertRaises(drive.DriveError):client.books_page(owner="' or true")
