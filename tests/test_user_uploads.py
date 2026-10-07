"""HTTP permission matrix, provenance and Drive-only user submissions; no external services."""
import base64
import copy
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

    def assert_public_book(self, value):
        """Reader responses must never expose Drive provenance or account data."""
        forbidden = {'uploader', 'uploader_id', 'uploader_user_id', 'uploader_name',
                     'user_id', 'participant_id', 'username', 'email', 'sha256', 'uploaded_at',
                     'appProperties', 'upload_source', 'uploaded_by', 'parents', 'modifiedTime'}
        if isinstance(value, dict):
            self.assertFalse(forbidden.intersection(value), value)
            for item in value.values():
                self.assert_public_book(item)
        elif isinstance(value, list):
            for item in value:
                self.assert_public_book(item)

    def test_upload_source_ownership_dedupe_and_admin_visibility(self):
        code, a = self.call(self.alice, 'POST', '/books', self.payload)
        self.assertEqual(code, 200, a)
        self.assertEqual(set(a), {'id', 'name', 'size', 'existing'})
        self.assertFalse(a['existing'])
        code, again = self.guest.call('POST', ROOT+'/books', self.payload, self.header)
        self.assertEqual(code, 200, again); self.assertEqual(a['id'], again['id']); self.assertTrue(again['existing'])
        b = self.call(self.bob, 'POST', '/books', self.payload)[1]
        self.assertNotEqual(a['id'], b['id']); self.assertEqual(len(self.f.remote.files), 2)
        for client in (self.alice, self.bob):
            books = self.call(client, 'GET', '/books')[1]['books']
            self.assertEqual({x['id'] for x in books}, {a['id'], b['id']})
            for book in books:
                self.assertEqual(set(book), {'id', 'name', 'size'})
                self.assert_public_book(book)
        with patch.object(self.f.store.client,'read_file',wraps=self.f.store.client.read_file) as read:
            self.assertEqual(self.call(self.bob,'POST','/books/preview',dict(file_id=a['id']))[0],200)
            self.assertGreaterEqual(read.call_count, 1)
        self.assertEqual(self.guest.call('POST',ROOT+'/books/preview',dict(file_id=a['id']),self.header)[0],200)
        admin = {'X-Admin-Token':'test-token'}
        all_books = self.guest.call('GET','/api/admin/system/books',headers=admin)[1]['books']
        self.assertEqual({x['uploader']['username'] for x in all_books},{'alice','bob'})
        self.f.store.memory.close(); self.f.store.memory=None; self.f.attach()
        self.assertEqual({x['id'] for x in self.call(self.alice,'GET','/books')[1]['books']}, {a['id'], b['id']})
        self.assertFalse(config.DATA_DIR.exists()); self.assertNotIn(self.raw,self.f.remote.data)

    def test_text_and_prompt_submissions_remain_unprocessed_and_attributed(self):
        code, book = self.guest.call('POST',ROOT+'/texts',dict(name='素材.txt',text=self.raw.decode()),self.header)
        self.assertEqual(code,200,book); self.assertEqual(set(book), {'id', 'name', 'size', 'existing'})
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

    def test_human_ai_library_selection_is_shared_and_does_not_schedule_model_work(self):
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
        code, fragment = self.call(self.alice, 'POST', '/books/fragment',
                                   {'file_id': other['id'], 'chapter': 1, 'start': 0, 'length': 220})
        self.assertEqual(code, 200, fragment)
        self.assertTrue(fragment['content'].startswith('第一章合成正文。'))
        self.assertNotIn('uploader', fragment)
        self.assertNotIn('uploaded_at', fragment)
        self.assertEqual(self.call(self.alice, 'POST', '/books/fragment',
                                   {'file_id': own['id'], 'chapter': 1, 'start': 0, 'length': 220,
                                    'text': 'should be rejected'})[0], 400)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 0)

    def test_cross_user_library_reads_are_anonymous_for_cookie_and_personal_key(self):
        code, uploaded = self.call(self.bob, 'POST', '/books', self.payload)
        self.assertEqual(code, 200, uploaded)
        self.assert_public_book(uploaded)
        requests = [('GET', '/books', None),
                    ('POST', '/books/preview', {'file_id': uploaded['id']}),
                    ('POST', '/books/chapters', {'file_id': uploaded['id']}),
                    ('POST', '/books/fragment', {'file_id': uploaded['id'], 'chapter': 0, 'length': 220})]
        with patch.object(llm, 'chat', side_effect=AssertionError('reading must not call a model')):
            for client, headers in ((self.alice, {}), (self.guest, self.header)):
                for method, path, body in requests:
                    with self.subTest(path=path, api_key=bool(headers)):
                        code, result = self.call(client, method, path, body, headers)
                        self.assertEqual(code, 200, result)
                        self.assert_public_book(result)
                        encoded = json.dumps(result, ensure_ascii=False)
                        for name in ('alice', 'bob'):
                            self.assertNotIn(self.users[name]['participant_id'], encoded)
                            self.assertNotIn(self.users[name]['email'], encoded)
                        if path == '/books':
                            self.assertEqual([b['id'] for b in result['books']], [uploaded['id']])
                        elif path == '/books/fragment':
                            expected = self.raw.decode().split('\n', 1)[1]
                            self.assertTrue(result['content'].startswith(expected[:40]))
                            self.assertLessEqual(len(result['content']), 220)
        admin = test_auth.Client(self.base)
        self.assertEqual(admin.login(password='test-token')[0], 200)
        code, catalog = admin.call('GET', '/api/admin/system/books')
        self.assertEqual(code, 200, catalog)
        record = next(b for b in catalog['books'] if b['id'] == uploaded['id'])
        self.assertEqual(record['uploader'], dict(user_id=self.users['bob']['id'], username='bob', source='user_web'))
        self.assertTrue(record['sha256'])
        self.assertTrue(record['uploaded_at'])
        self.assertEqual(self.alice.call('GET', '/api/admin/system/books', headers=self.access)[0], 403)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 0)

    def test_shared_reading_never_grants_mutation_or_admin_access(self):
        uploaded = self.call(self.bob, 'POST', '/books', self.payload)[1]
        before = copy.deepcopy(self.f.remote.files)
        for client, headers in ((self.alice, {}), (self.guest, self.header)):
            for method, path, body in [
                ('PUT', '/books', {'file_id': uploaded['id'], **self.payload}),
                ('DELETE', '/books', {'file_id': uploaded['id']}),
                ('PUT', '/books/' + uploaded['id'], self.payload),
                ('DELETE', '/books/' + uploaded['id'], None),
                ('POST', '/books', {'file_id': uploaded['id'], **self.payload}),
                ('POST', '/books/delete', {'file_id': uploaded['id']}),
                ('POST', '/books/fragment', {'file_id': uploaded['id'], 'chapter': 0, 'uploader_id': 'forged'})]:
                with self.subTest(method=method, path=path, api_key=bool(headers)):
                    code, result = self.call(client, method, path, body, headers)
                    self.assertIn(code, (400, 403, 404, 405), result)
                    self.assert_public_book(result)
            for path in ('/api/admin/system/books', '/api/admin/system/files', '/api/admin/export'):
                self.assertEqual(client.call('GET', path, headers={**self.access, **headers})[0], 403)
            self.assertEqual(client.call('POST', '/api/admin/system/import', {'file_id': uploaded['id']},
                                         {**self.access, **headers})[0], 403)
        self.assertEqual(self.f.remote.files, before)
        self.assertEqual(self.f.store.client.read_file(uploaded['id'], ('raw',)), self.raw)

    def test_closed_invitation_allows_registered_readers_to_use_shared_library(self):
        uploaded = self.call(self.bob, 'POST', '/books', self.payload)[1]
        admin = test_auth.Client(self.base)
        self.assertEqual(admin.login(password='test-token')[0], 200)
        self.assertEqual(admin.call('PUT', '/api/admin/system/settings', {'INVITE_REQUIRED': False, 'ACCESS_TOKEN': ''})[0], 200)
        self.assertEqual(admin.call('PUT', '/api/admin/settings', {'EMAIL_VERIFICATION_REQUIRED': '0'})[0], 200)
        reader = test_auth.Client(self.base)
        code, result = reader.call('POST', '/api/auth/register', {
            'username': 'open-reader', 'email': 'open@example.test', 'password': 'reader-password'})
        self.assertEqual(code, 200, result)
        self.assertEqual(reader.login('OPEN@EXAMPLE.TEST', 'reader-password')[0], 200)
        for method, path, body in [('GET', '/api/me', None), ('GET', ROOT + '/books', None),
                                    ('POST', ROOT + '/books/preview', {'file_id': uploaded['id']})]:
            code, result = reader.call(method, path, body)
            self.assertEqual(code, 200, result)
            if path.startswith(ROOT):
                self.assert_public_book(result)
        self.assertEqual(reader.call('DELETE', ROOT + '/books', {'file_id': uploaded['id']})[0], 404)
        self.assertEqual(reader.call('GET', '/api/admin/system/books')[0], 403)

    def test_all_upload_sources_share_reads_but_only_admins_see_attribution(self):
        sources = ('user_web', 'user_api', 'admin_web', 'download', 'legacy_unknown')
        ids = set()
        for source in sources:
            properties = cloud_books.actor(self.users['bob'], source)
            item = self.f.store.client.create(source + '.txt', self.raw, 'raw', properties=properties)
            ids.add(item['id'])
        code, catalog = self.call(self.alice, 'GET', '/books')
        self.assertEqual(code, 200, catalog)
        self.assertEqual({b['id'] for b in catalog['books']}, ids)
        self.assert_public_book(catalog)
        for fid in ids:
            code, content = self.call(self.alice, 'POST', '/books/fragment', {'file_id': fid, 'chapter': 0})
            self.assertEqual(code, 200, content)
            self.assert_public_book(content)
        code, audit = self.guest.call('GET', '/api/admin/system/books', headers={'X-Admin-Token': 'test-token'})
        self.assertEqual(code, 200, audit)
        self.assertEqual({b['uploader']['source'] for b in audit['books']}, set(sources))

    def test_shared_library_still_requires_login_invitation_and_csrf(self):
        uploaded = self.call(self.bob, 'POST', '/books', self.payload)[1]
        for method, path, body in [('GET', '/books', None),
                                   ('POST', '/books/preview', {'file_id': uploaded['id']}),
                                   ('POST', '/books/chapters', {'file_id': uploaded['id']}),
                                   ('POST', '/books/fragment', {'file_id': uploaded['id'], 'chapter': 0})]:
            self.assertEqual(self.call(self.guest, method, path, body)[0], 401)
            self.assertEqual(self.alice.call(method, ROOT+path, body)[0], 403)
            self.assertEqual(self.call(self.alice, method, path, body, {'X-API-Key': 'nbe_user_invalid'})[0], 401)
            if method == 'POST':
                self.assertEqual(self.call(self.alice, method, path, body, {'X-CSRF-Token': ''})[0], 403)
        user_keys.revoke(self.users['alice'])
        self.assertEqual(self.guest.call('GET', ROOT+'/books', headers=self.header)[0], 401)

    def test_shared_catalog_paginates_across_owners_and_strips_internal_metadata(self):
        for i in range(52):
            user = self.users['alice' if i % 2 else 'bob']
            self.f.store.client.create(f'book-{i}.txt', b'synthetic', 'raw', properties={
                **cloud_books.actor(user, 'user_web'), 'sha256': 'synthetic-digest',
                'uploaded_at': 'synthetic-time', 'email': user['email'], 'private_future_field': 'secret'})
        code, first = self.call(self.alice, 'GET', '/books')
        self.assertEqual(code, 200, first)
        self.assertEqual(len(first['books']), 50)
        code, second = self.call(self.alice, 'GET', '/books?page='+first['next_page'])
        self.assertEqual(code, 200, second)
        self.assertEqual(len(second['books']), 2)
        self.assertFalse(second['next_page'])
        self.assertEqual(len({b['id'] for b in first['books']+second['books']}), 52)
        for page in (first, second):
            self.assert_public_book(page)
            for book in page['books']:
                self.assertEqual(set(book), {'id', 'name', 'size'})

    def test_shared_library_rejects_backup_files_and_changed_originals(self):
        uploaded = self.call(self.bob, 'POST', '/books', self.payload)[1]
        backup = self.f.store.client.create('internal.db', b'internal-backup-secret', 'backup')
        self.f.remote.files[uploaded['id']]['data'] = b'changed-original-secret'
        for file_id in (uploaded['id'], backup['id']):
            for path, extra in (('/books/preview', {}), ('/books/chapters', {}),
                                ('/books/fragment', {'chapter': 0})):
                code, result = self.call(self.alice, 'POST', path, {'file_id': file_id, **extra})
                self.assertGreaterEqual(code, 400, result)
                self.assert_public_book(result)
                self.assertNotIn('internal-backup-secret', json.dumps(result))
                self.assertNotIn('changed-original-secret', json.dumps(result))

    def test_public_export_omits_imported_book_provenance(self):
        uploaded = self.call(self.bob, 'POST', '/books', self.payload)[1]
        with db.connect() as c:
            premise = c.execute('INSERT INTO premises(text,source_file_id,uploaded_by) VALUES(?,?,?)',
                                ('public premise', uploaded['id'], json.dumps(cloud_books.actor(self.users['bob'])))).lastrowid
            c.execute('INSERT INTO texts(premise_id,variant_id,content,chars,active,created_at) VALUES(?,?,?,?,0,?)',
                      (premise, db.human_variant_id(c), 'retired public prose', 200, db.now()))
        code, result = self.alice.call('GET', '/api/export', headers=self.access)
        self.assertEqual(code, 200, result)
        self.assertTrue(result['texts'])
        self.assert_public_book(result)
        encoded = json.dumps(result)
        self.assertNotIn(uploaded['id'], encoded)
        for field in ('participant_id', 'email', 'username'):
            self.assertNotIn(self.users['bob'][field], encoded)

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
