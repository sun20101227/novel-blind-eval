"""Bounded source lifecycle and library ingestion; synthetic content only."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_downloads
import test_user_uploads
from novel_blind_eval import cloud, db, downloads, llm, server
from tools import fanqie_bridge, upload_user_book


class SourceLifecycle(unittest.TestCase):
    def setUp(self):
        self.fx = test_downloads.DownloadTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.body = dict(id='hot', name='合成来源', enabled=True, rights_scope='合成验收',
                         category='hot', max_batch=1, interval_seconds=300, auto_retry_limit=2)
        self.items = dict(items=[dict(url='https://books.example/book/1', title='合成作品', item_id='one')])

    def create(self, **updates):
        downloads.source_action('POST', '', '', {**self.body, **updates})
        return self.source(updates.get('id', 'hot'))

    def source(self, sid='hot'):
        return next(s for s in downloads.discovery_status()['sources'] if s['id'] == sid)

    def discover(self):
        with db.connect() as c:
            c.execute('UPDATE download_sources SET next_run_at=0')
        with patch.object(downloads, 'request_json', return_value=self.items):
            return downloads.discover_due()

    def test_single_source_crud_copy_archive_and_optimistic_conflicts(self):
        first = self.create()
        self.create(id='other', name='另一来源')
        self.create()  # Response-loss retry does not create a third source.
        self.assertEqual(len(downloads.discovery_status()['sources']), 2)
        body = {**self.body, 'name': '已修改', 'revision': first['revision']}
        downloads.source_action('PUT', 'hot', '', body)
        self.assertEqual(self.source('other')['name'], '另一来源')
        with self.assertRaises(server.ApiError) as ctx:
            downloads.source_action('PUT', 'hot', '', body)
        self.assertEqual(ctx.exception.status, 409)
        copy = dict(id='copy', name='副本', revision=self.source()['revision'])
        downloads.source_action('POST', 'hot', 'copy', copy)
        downloads.source_action('POST', 'hot', 'copy', copy)
        self.assertFalse(self.source('copy')['enabled'])
        self.assertEqual(self.discover()['queued'], 1)
        archive = dict(revision=self.source()['revision'])
        downloads.source_action('POST', 'hot', 'archive', archive)
        downloads.source_action('POST', 'hot', 'archive', archive)
        self.assertTrue(self.source()['archived_at'])
        self.assertEqual(downloads.listing()['items'][0]['status'], 'cancelled')
        with self.assertRaises(server.ApiError):
            downloads.action(downloads.listing()['items'][0]['id'], 'retry')
        self.assertEqual(self.source()['job_counts'], {'cancelled': 1})
        self.fx.fx.attach()
        self.assertTrue(self.source()['archived_at'])

    def test_legacy_replacement_archives_instead_of_deleting_audit(self):
        self.create(); self.discover()
        downloads.configure_discovery(dict(sources=[]))
        self.assertTrue(self.source()['archived_at'])
        self.assertEqual(len(downloads.listing()['items']), 1)

    def test_legacy_database_migration_preserves_source_jobs_and_files(self):
        self.create(); self.discover()
        jid = downloads.listing()['items'][0]['id']
        with patch.object(downloads, 'request', return_value=test_downloads.TEXT):
            self.assertTrue(downloads.tick())
        file_id = downloads.listing()['items'][0]['file_id']
        new_columns = {'download_sources': ['revision', 'archived_at', 'last_success_at', 'last_import_at',
                        'last_discovered', 'last_queued', 'last_skipped'],
                       'download_jobs': ['source_revision', 'auto_retry_count', 'retry_at', 'last_success_at']}
        # Build a pre-change fixture in the synthetic Drive store, then migrate twice.
        with db.connect() as c:
            c.execute('DROP INDEX ix_download_retry')
            for table, columns in new_columns.items():
                for column in columns:
                    c.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
        self.fx.fx.attach(); self.fx.fx.attach()
        item = downloads.listing()['items'][0]
        self.assertEqual((item['id'], item['file_id'], item['status']), (jid, file_id, 'saved'))
        self.assertEqual(self.source()['revision'], 1)
        self.assertFalse(self.source()['archived_at'])
        self.assertIn(file_id, self.fx.fx.remote.files)

    def test_edit_during_discovery_discards_stale_results(self):
        self.create()
        def upstream(*args):
            downloads.source_action('PUT', 'hot', '', {**self.body, 'category': 'new', 'revision': self.source()['revision']})
            return self.items
        with patch.object(downloads, 'request_json', side_effect=upstream):
            self.assertEqual(downloads.discover_due()['state'], 'paused')
        self.assertFalse(downloads.listing()['items'])

    def test_bounded_transient_retry_and_restart_preserve_wait(self):
        self.create(); self.discover()
        def unavailable(*args):
            downloads.fail('collector_unavailable')
        with patch.object(downloads, 'request', side_effect=unavailable) as request:
            for count in (1, 2, 2):
                self.assertFalse(downloads.tick())
                item = downloads.listing()['items'][0]
                self.assertEqual(item['auto_retry_count'], count)
                if request.call_count < 3:
                    self.assertGreater(item['retry_at'], 0)
                    self.assertFalse(downloads.tick())  # Not due; no tight loop.
                    self.fx.fx.attach()
                    with db.connect() as c:
                        c.execute('UPDATE download_jobs SET retry_at=1')
            self.assertEqual(request.call_count, 3)
            self.assertEqual(downloads.listing()['items'][0]['retry_at'], 0)
            self.assertFalse(downloads.tick())

    def test_pause_cancel_and_config_change_prevent_automatic_retry(self):
        self.create(); self.discover()
        with patch.object(downloads, 'request', side_effect=lambda *a: downloads.fail('collector_busy')):
            downloads.tick()
        jid = downloads.listing()['items'][0]['id']
        with db.connect() as c:
            c.execute('UPDATE download_jobs SET retry_at=1')
        with patch.object(downloads, 'request') as request:
            downloads.set_scheduler_paused(True)
            self.assertFalse(downloads.tick())
            request.assert_not_called()
        downloads.set_scheduler_paused(False)
        downloads.source_action('PUT', 'hot', '', {**self.body, 'revision': self.source()['revision'], 'category': 'new'})
        self.assertEqual(downloads.listing()['items'][0]['retry_at'], 0)
        downloads.action(jid, 'retry')
        downloads.action(jid, 'cancel')
        self.assertFalse(downloads.tick())

    def test_validation_and_upload_failures_never_auto_replay(self):
        self.create(); self.discover()
        with patch.object(downloads, 'request', return_value=b'<html>error</html>'):
            self.assertFalse(downloads.tick())
        item = downloads.listing()['items'][0]
        self.assertEqual(item['error_stage'], 'validation')
        self.assertEqual(item['retry_at'], 0)
        downloads.action(item['id'], 'retry')
        with patch.object(downloads, 'request', return_value=test_downloads.TEXT), \
                patch.object(downloads.cloud_books, 'reconcile_original', side_effect=RuntimeError('PRIVATE-RESPONSE')):
            self.assertFalse(downloads.tick())
        item = downloads.listing()['items'][0]
        self.assertEqual((item['checkpoint'], item['error_stage'], item['retry_at']), ('validated', 'upload', 0))
        self.assertNotIn('PRIVATE-RESPONSE', json.dumps(item))
        self.assertFalse(downloads.tick())

    def test_incremental_same_bytes_dedupe_changed_bytes_keep_old_file(self):
        self.create(); self.discover()
        with patch.object(downloads, 'request', return_value=test_downloads.TEXT), patch.object(llm, 'chat') as model:
            self.assertTrue(downloads.tick())
            first = downloads.listing()['items'][0]['file_id']
            self.assertTrue(self.source()['last_import_at'])
            self.assertEqual(self.source()['last_queued'], 1)
            self.discover(); self.assertTrue(downloads.tick())
            self.assertEqual(downloads.listing()['items'][0]['file_id'], first)
            self.discover()
            with patch.object(downloads, 'request', return_value=test_downloads.TEXT + '\n第七章 新内容\n新章节。'.encode()):
                self.assertTrue(downloads.tick())
            self.assertNotEqual(downloads.listing()['items'][0]['file_id'], first)
            self.assertIn(first, self.fx.fx.remote.files)
            model.assert_not_called()


class LibraryBridgeHTTP(unittest.TestCase):
    def setUp(self):
        self.fx = test_user_uploads.UserUploads()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()

    def test_real_local_http_upload_public_read_audit_and_no_model(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / '合成作品.txt'
            file.write_bytes(self.fx.raw)
            args = SimpleNamespace(directory=temp, url=self.fx.base, mode='library', source_prefix='synthetic',
                source_kind='human', genre='', encoding='auto', samples=1, max_rounds=1, min_readers=5,
                manual_improve=False, settle_seconds=0, require_ready=False, dry_run=False, batch_size=10)
            output = []
            with patch.dict(os.environ, NOVEL_USER_API_KEY=self.fx.key, NOVEL_ACCESS_TOKEN='invited'), patch.object(llm, 'chat') as model:
                watcher = fanqie_bridge.Bridge(args, emit=output.append)
                watcher.scan()
                self.assertEqual(len(watcher.delivered), 1, output)
                restarted = fanqie_bridge.Bridge(args, emit=output.append)
                restarted.scan()
                self.assertTrue(json.loads(output[-1])['existing'])
                model.assert_not_called()
            code, books = self.fx.call(self.fx.bob, 'GET', '/books')
            self.assertEqual(code, 200); self.assertEqual(len(books['books']), 1)
            self.fx.assert_public_book(books)
            remote = next(iter(self.fx.f.remote.files.values()))
            self.assertEqual(remote['appProperties']['upload_source'], 'user_api')
            self.assertEqual(remote['appProperties']['uploader_name'], 'alice')
            self.assertNotIn(self.fx.key, ''.join(output))
            self.assertTrue(file.exists())

    def test_source_endpoints_admin_only_and_single_source_http_contract(self):
        root = '/api/admin/system/downloads/discovery/sources'
        body = dict(id='http-source', name='HTTP 验收', enabled=False, category='hot')
        for path, method, data in [(root, 'POST', body), (root + '/http-source', 'PUT', {**body, 'revision': 1}),
                                   (root + '/http-source/copy', 'POST', dict(id='copy', name='copy', revision=1)),
                                   (root + '/http-source/archive', 'POST', dict(revision=1)),
                                   ('/api/admin/system/downloads/unprivileged/reconcile', 'POST', {})]:
            self.assertIn(self.fx.guest.call(method, path, data, self.fx.header)[0], (401, 403))
        admin = {'X-Admin-Token': 'test-token'}
        code, created = self.fx.guest.call('POST', root, body, admin)
        self.assertEqual(code, 200, created)
        rev = created['sources'][0]['revision']
        code, edited = self.fx.guest.call('PUT', root + '/http-source', {**body, 'name': '编辑', 'revision': rev}, admin)
        self.assertEqual(code, 200, edited)
        self.assertEqual(edited['sources'][0]['name'], '编辑')

    def test_uncertain_library_response_blocks_file_without_auto_replay(self):
        with patch.object(upload_user_book.urllib.request.OpenerDirector, 'open', side_effect=TimeoutError('PRIVATE')):
            with self.assertRaises(upload_user_book.DeliveryError) as ctx:
                upload_user_book.send_text(self.fx.base + '/api/user/texts', self.fx.key, dict(name='x.txt', text='x'))
        self.assertIsNone(ctx.exception.retry_seconds)
        self.assertNotIn('PRIVATE', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
