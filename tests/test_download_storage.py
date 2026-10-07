"""Download-body recovery against synthetic collectors/Drive, no external novels."""
import json
import threading
import unittest
from unittest.mock import patch

import test_cloud
import test_downloads
from novel_blind_eval import cloud, cloud_books, db, download_storage, downloads, drive, logs, runtime, server


class OriginalRecovery(unittest.TestCase):
    def setUp(self):
        self.fx = test_downloads.DownloadTest()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.site = self.fx.fx
        self.sid = self.fx.submit()
        collector = patch.object(downloads, 'request', return_value=test_downloads.TEXT)
        self.collector = collector.start()
        self.addCleanup(collector.stop)

    def item(self):
        return next(x for x in downloads.listing()['items'] if x['id'] == self.sid)

    def raw_files(self):
        return [x for x in self.site.remote.files.values() if x['kind'] == 'raw']

    def reconnect(self):
        self.assertEqual(cloud.store.active_tasks, 0)
        self.site.attach()

    def restart(self):
        # A new Store has no in-process raw body, token knowledge or probe cache.
        old = cloud.store
        for connection in (old.memory, old.read_memory):
            if connection:
                connection.close()
        self.site.store = cloud.Store()
        cloud.store = self.site.store
        self.site.attach()

    def fail_save(self, predicate, applied=False):
        client = cloud.store.client
        save = client.save_primary
        fired = []

        def write(data):
            c = cloud.Store.database(data)
            try:
                hit = predicate(c)
            finally:
                c.close()
            if hit and not fired:
                fired.append(True)
                if applied:
                    save(data)
                raise drive.DriveError('PRIVATE-BODY-FAILURE', category='network', retryable=True, uncertain=True)
            return save(data)
        return patch.object(client, 'save_primary', side_effect=write)

    def fail_lookup_once(self):
        with patch.object(cloud.store.client, 'raw_by_hash', side_effect=drive.DriveError('offline', category='network', retryable=True)):
            self.assertFalse(downloads.tick())
        self.assertEqual(self.collector.call_count, 1)
        self.assertTrue(self.item()['original_recovery']['retained'])

    def assert_saved_once(self):
        self.assertEqual(self.item()['status'], 'saved')
        self.assertEqual(self.collector.call_count, 1)
        self.assertEqual(len(self.raw_files()), 1)
        self.assertEqual(cloud.store.active_tasks, 0)
        self.assertEqual(list(self.site.root.rglob('*.txt')), [])

    def test_checkpoint_failure_before_upload_reuses_body_after_unified_recovery(self):
        with self.fail_save(lambda c: c.execute('SELECT count(*) FROM download_originals').fetchone()[0] > 0):
            self.assertFalse(downloads.tick())
        self.assertFalse(cloud.store.ready())
        self.assertEqual(len(self.raw_files()), 0)
        coordinator = cloud.store.recovery
        coordinator.client_factory = lambda cancel: test_cloud.FakeDrive(self.site.remote)
        coordinator.next_at = 0
        self.assertEqual(cloud.store.active_tasks, 0)
        self.assertTrue(coordinator.tick())
        self.assertTrue(downloads.tick())
        self.assert_saved_once()

    def test_intent_commit_reply_lost_but_create_not_sent_can_continue_in_same_process(self):
        with self.fail_save(lambda c: c.execute("SELECT count(*) FROM download_originals WHERE state='intent'").fetchone()[0], applied=True):
            self.assertFalse(downloads.tick())
        self.assertFalse(download_storage._local()['body']['sent'])
        self.assertEqual(self.raw_files(), [])
        self.reconnect()
        self.assertTrue(downloads.tick())
        self.assert_saved_once()

    def test_create_applied_reply_lost_is_verified_without_recreate(self):
        create = cloud.store.client.create
        def lost(*args, **kwargs):
            create(*args, **kwargs)
            raise drive.DriveError('PRIVATE-BODY-FAILURE', category='network', retryable=True, uncertain=True)
        with patch.object(cloud.store.client, 'create', side_effect=lost) as sent:
            self.assertFalse(downloads.tick())
            self.assertEqual(sent.call_count, 1)
        self.assertNotIn('PRIVATE-BODY-FAILURE', json.dumps(logs.recent()) + json.dumps(logs.tail()))
        self.reconnect()
        with patch.object(cloud.store.client, 'create') as duplicate:
            self.assertTrue(downloads.tick())
            duplicate.assert_not_called()
        self.assert_saved_once()

    def test_empty_search_does_not_replay_unknown_create_or_release_next_collection(self):
        with patch.object(cloud.store.client, 'create', side_effect=drive.DriveError('lost', uncertain=True)):
            self.assertFalse(downloads.tick())
        self.fx.submit(books=[dict(url='https://books.example/second')])
        self.reconnect()
        with patch.object(cloud.store.client, 'create') as create, patch.object(cloud.store.client, 'raw_by_hash', return_value=[]) as search:
            self.assertFalse(downloads.tick())
            for _ in range(3):
                self.assertFalse(downloads.tick())
            self.assertEqual(search.call_count, 1)
            downloads.action(self.sid, 'reconcile')
            self.assertFalse(downloads.tick())
            self.assertEqual(search.call_count, 2)
            create.assert_not_called()
        self.assertEqual(self.collector.call_count, 1)
        with self.assertRaises(server.ApiError):
            downloads.action(self.sid, 'retry')
        result = downloads.recover_all(dict(request_id='bounded-recovery-001'))
        self.assertEqual(result['recovered'], 0)

    def test_final_database_commit_reply_lost_does_not_repeat_any_file_operation(self):
        with self.fail_save(lambda c: c.execute("SELECT count(*) FROM download_jobs WHERE status='saved'").fetchone()[0], applied=True):
            self.assertFalse(downloads.tick())
        self.reconnect()
        with patch.object(cloud.store.client, 'create') as create, patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            downloads.tick()
            create.assert_not_called(); lookup.assert_not_called()
        self.assert_saved_once()
        self.assertIsNone(download_storage._local()['body'])

    def test_final_commit_not_applied_uses_new_original_not_previous_book_version(self):
        self.assertTrue(downloads.tick())
        previous = self.item()['file_id']
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET status='queued',checkpoint='queued' WHERE id=?", (self.sid,))
        self.collector.return_value = test_downloads.TEXT + '\n第七章 更新\n新增内容。'.encode()
        with self.fail_save(lambda c: bool(c.execute("SELECT 1 FROM download_jobs WHERE status='saved' AND attempts=2").fetchone())):
            self.assertFalse(downloads.tick())
        self.assertEqual(len(self.raw_files()), 2)
        self.reconnect()
        with patch.object(cloud.store.client, 'create') as create:
            self.assertTrue(downloads.tick())
            create.assert_not_called()
        self.assertNotEqual(self.item()['file_id'], previous)
        self.assertEqual(self.collector.call_count, 2)
        self.assertIn(previous, self.site.remote.files)

    def test_restart_finds_remote_original_without_memory(self):
        with self.fail_save(lambda c: bool(c.execute("SELECT 1 FROM download_jobs WHERE status='saved'").fetchone())):
            self.assertFalse(downloads.tick())
        self.restart()
        with patch.object(cloud.store.client, 'create') as create:
            self.assertTrue(downloads.tick())
            create.assert_not_called()
        self.assert_saved_once()

    def test_restart_without_original_requires_manual_action_not_download(self):
        self.fail_lookup_once()
        self.restart()
        with patch.object(cloud.store.client, 'create') as create:
            self.assertFalse(downloads.tick())
            downloads.action(self.sid, 'reconcile')
            self.assertFalse(downloads.tick())
            create.assert_not_called()
        self.assertEqual(self.collector.call_count, 1)
        self.assertFalse(self.item()['original_recovery']['retained'])
        self.assertIn('人工核对', self.item()['message'])

    def test_pauses_hold_body_and_cancel_releases_without_replay(self):
        self.fail_lookup_once()
        self.reconnect()
        downloads.set_scheduler_paused(True)
        with patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            self.assertFalse(downloads.tick())
            lookup.assert_not_called()
        self.assertTrue(self.item()['original_recovery']['retained'])
        downloads.action(self.sid, 'cancel')
        self.assertIsNone(download_storage._local()['body'])
        downloads.set_scheduler_paused(False)
        self.assertFalse(downloads.tick())
        self.assertEqual(self.item()['status'], 'cancelled')
        self.assertEqual(self.collector.call_count, 1)

    def test_source_archive_prevents_continuation_and_releases_retained_body(self):
        downloads.source_action('POST', '', '', dict(id='source', name='授权来源', enabled=True, rights_scope='synthetic'))
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET source_id='source',source_revision=1 WHERE id=?", (self.sid,))
        self.fail_lookup_once()
        downloads.source_action('POST', 'source', 'archive', dict(revision=1))
        self.assertIsNone(download_storage._local()['body'])
        self.reconnect()
        self.assertFalse(downloads.tick())
        self.assertEqual(self.item()['status'], 'cancelled')
        self.assertEqual(self.raw_files(), [])

    def test_changed_database_identity_drops_body_and_blocks_writes(self):
        self.fail_lookup_once()
        self.reconnect()
        cloud.store.client.file_id = 'different-database'
        with patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            self.assertFalse(downloads.tick())
            lookup.assert_not_called()
        self.assertIsNone(download_storage._local()['body'])
        self.assertEqual(self.collector.call_count, 1)

    def test_repeated_outage_checks_are_bounded_and_explicit_check_adds_one(self):
        for attempt in range(download_storage.MAX_AUTO_CHECKS):
            if attempt:
                self.reconnect()
            with patch.object(cloud.store.client, 'raw_by_hash', side_effect=drive.DriveError('offline')) as lookup:
                self.assertFalse(downloads.tick())
                self.assertEqual(lookup.call_count, 1)
        self.reconnect()
        with patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            self.assertFalse(downloads.tick())
            lookup.assert_not_called()
        downloads.action(self.sid, 'reconcile')
        self.assertTrue(downloads.tick())
        self.assert_saved_once()

    def test_waiting_upload_lock_rechecks_cancellation_and_does_not_hold_database_lock(self):
        self.fail_lookup_once()
        self.reconnect()
        entered = threading.Event()
        original = cloud_books.reconcile_original
        def wait(*args, **kwargs):
            entered.set()
            return original(*args, **kwargs)
        with patch.object(cloud_books, 'reconcile_original', side_effect=wait):
            thread = threading.Thread(target=downloads.tick)
            try:
                with cloud_books._upload_lock:
                    thread.start()
                    self.assertTrue(entered.wait(3))
                    self.assertTrue(cloud.store.lock.acquire(timeout=1))
                    cloud.store.lock.release()
                    downloads.action(self.sid, 'cancel')
            finally:
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.raw_files(), [])
        self.assertEqual(cloud.store.active_tasks, 0)

    def test_source_provenance_and_readback_are_required_for_dedup(self):
        import hashlib
        raw = test_downloads.TEXT
        cloud.store.client.create('foreign.txt', raw, 'raw', properties=dict(
            sha256=hashlib.sha256(raw).hexdigest(), **cloud_books.actor(source='discovery'), source_id='other'))
        self.assertTrue(downloads.tick())
        self.assertEqual(len(self.raw_files()), 2)
        self.assertEqual(self.item()['file_name'], '合成测试作品.txt')
        # Download errors and status never expose the synthetic failure payload.
        joined = json.dumps(downloads.listing(), ensure_ascii=False) + json.dumps(downloads.job_log(self.sid))
        self.assertNotIn('PRIVATE-BODY-FAILURE', joined)
        self.assertNotIn('fake-database', joined)

    def test_oversize_body_is_not_retained_or_uploaded(self):
        self.collector.return_value = b'x' * (cloud_books.MAX_BYTES + 1)
        self.assertFalse(downloads.tick())
        self.assertIsNone(download_storage._local()['body'])
        self.assertEqual(self.item()['error_code'], 'result_too_large')
        self.assertEqual(self.raw_files(), [])

    def test_global_pause_and_source_revision_change_prevent_storage_sends(self):
        downloads.source_action('POST', '', '', dict(id='source', name='授权来源', enabled=True, rights_scope='synthetic'))
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET source_id='source',source_revision=1 WHERE id=?", (self.sid,))
        self.fail_lookup_once()
        self.reconnect()
        with patch.object(runtime, 'paused', return_value=True), patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            self.assertFalse(downloads.tick())
            lookup.assert_not_called()
        downloads.source_action('PUT', 'source', '', dict(revision=1, name='变更后', enabled=True, rights_scope='synthetic'))
        with patch.object(cloud.store.client, 'raw_by_hash') as lookup:
            self.assertFalse(downloads.tick())
            lookup.assert_not_called()
        self.assertIsNone(download_storage._local()['body'])
        self.assertEqual(self.raw_files(), [])

    def test_cancel_after_create_keeps_audit_but_never_resurrects_job(self):
        create = cloud.store.client.create
        def cancelling(*args, **kwargs):
            result = create(*args, **kwargs)
            downloads.action(self.sid, 'cancel')
            return result
        with patch.object(cloud.store.client, 'create', side_effect=cancelling):
            self.assertFalse(downloads.tick())
        self.assertEqual(self.item()['status'], 'cancelled')
        self.assertEqual(len(self.raw_files()), 1)
        self.reconnect()
        self.assertFalse(downloads.tick())
        self.assertEqual(self.collector.call_count, 1)
        self.assertIsNone(download_storage._local()['body'])

    def test_readback_tamper_does_not_mark_saved_or_reupload(self):
        create = cloud.store.client.create
        def damaged(*args, **kwargs):
            result = create(*args, **kwargs)
            self.site.remote.files[result['id']]['data'] = b'damaged'
            return result
        with patch.object(cloud.store.client, 'create', side_effect=damaged):
            self.assertFalse(downloads.tick())
        self.reconnect()
        with patch.object(cloud.store.client, 'create') as create:
            self.assertFalse(downloads.tick())
            create.assert_not_called()
        self.assertEqual(self.item()['status'], 'interrupted')
        self.assertEqual(self.collector.call_count, 1)

    def test_additive_migration_is_repeatable_and_preserves_job_identity(self):
        with db.connect() as c:
            c.execute('DROP TABLE download_originals')
            c.execute('ALTER TABLE download_jobs DROP COLUMN body_attempt')
        db.init(); db.init()
        self.assertEqual(self.item()['id'], self.sid)
        self.assertEqual(self.item()['rights_confirmed'], 1)
        self.assertTrue(downloads.tick())
        self.assert_saved_once()


if __name__ == '__main__':
    unittest.main()
