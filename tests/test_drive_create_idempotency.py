"""Drive ID uniqueness with delayed creates, invisible lists, and fresh clients.

The remote implements pre-generated ID uniqueness and folder If-Match; it never
assumes an absent list result or direct 404 means the pending POST was cancelled.
"""
import copy
import hashlib
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from novel_blind_eval import drive


def lost():
    return drive.DriveError('synthetic lost reply', category='network', retryable=True, uncertain=True)


class CreationGoogle:
    def __init__(self, actions=()):
        self.actions = list(actions)
        self.properties, self.files, self.pending = {}, {}, {}
        self.revision, self.generated = 0, 0
        self.posts, self.requests = [], []
        self.invisible = False
        self.lose_reservation = False
        self.before_reserve = None

    def folder(self):
        return dict(id='folder', etag=f'folder-{self.revision}', properties=[
            dict(key=k, value=v, visibility='PRIVATE') for k, v in self.properties.items()])

    def complete_pending(self):
        self.files.update(self.pending)
        self.pending.clear()

    def call(self, path, *, method='GET', data=None, headers=None):
        self.requests.append((method, path))
        if '/drive/v2/files/folder?' in path:
            if method == 'PATCH':
                if self.before_reserve:
                    hook, self.before_reserve = self.before_reserve, None
                    hook()
                if headers['If-Match'] != f'folder-{self.revision}':
                    raise drive.Conflict('folder changed')
                self.properties.update({p['key']: p['value'] for p in json.loads(data)['properties']})
                self.revision += 1
                if self.lose_reservation:
                    self.lose_reservation = False
                    raise lost()
            return json.dumps(self.folder()).encode(), {}
        if path.startswith('/files/generateIds?'):
            self.generated += 1
            return json.dumps(dict(ids=[f'reserved-{self.generated}'])).encode(), {}
        if method == 'POST':
            boundary = data.split(b'\r\n', 1)[0]
            meta, media = data.split(boundary)[1:3]
            meta = json.loads(meta.split(b'\r\n\r\n', 1)[1].removesuffix(b'\r\n'))
            media = media.split(b'\r\n\r\n', 1)[1].removesuffix(b'\r\n')
            file_id = meta['id']
            self.posts.append(file_id)
            action = self.actions.pop(0) if self.actions else 'ok'
            if action == 'finish-prior':
                self.complete_pending()
            # Drive enforces this even if a GET/list has yet to see the file.
            if file_id in self.files or file_id in self.pending:
                raise drive.DriveError('already exists', status=409)
            item = {**meta, 'md5Checksum': hashlib.md5(media).hexdigest(), 'data': media}
            item['etag'] = 'file-0'
            if action == 'pending':
                self.pending[file_id] = item
            elif action in ('ok', 'lost-applied', 'malformed'):
                self.files[file_id] = item
            if action == 'ok':
                return json.dumps(dict(id=file_id, name=meta['name'])).encode(), {}
            if action == 'malformed':
                return b'not JSON', {}
            if action == 'denied':
                raise drive.DriveError('permission denied', status=403)
            raise lost()
        if path.startswith('/files/'):
            file_id = path.split('/files/', 1)[1].split('?')[0]
            if file_id not in self.files or self.invisible:
                raise drive.DriveError('not visible yet', status=404)
            item = self.files[file_id]
            if 'alt=media' in path:
                return item['data'], {}
            return json.dumps({k: v for k, v in item.items() if k != 'data'}).encode(), {}
        if '/drive/v2/files/' in path:
            file_id = path.split('/files/', 1)[1].split('?')[0]
            item = self.files[file_id]
            if method == 'PUT':
                if headers['If-Match'] != item['etag']:
                    raise drive.Conflict('file changed')
                item['data'], item['md5Checksum'] = data, hashlib.md5(data).hexdigest()
                item['etag'] = 'file-' + str(int(item['etag'].split('-')[1]) + 1)
            return json.dumps(dict(id=file_id, etag=item['etag'], md5Checksum=item['md5Checksum'])).encode(), {}
        if path.startswith('/files?'):
            # Deliberately NEVER exposes created files in list queries.
            return json.dumps(dict(files=[])).encode(), {}
        raise AssertionError((method, path))

    def client(self):
        client = drive.Client({'google_refresh_token': 'synthetic'})
        client.folder = 'folder'
        client.call = self.call
        client._backoff = lambda *a: None
        return client


class CreateIdempotency(unittest.TestCase):
    def test_first_request_finishes_late_without_duplicate(self):
        remote = CreationGoogle(['pending', 'finish-prior'])
        made = remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(made['id'], 'reserved-1')
        self.assertEqual(len(remote.files), 1)
        self.assertEqual(remote.posts, ['reserved-1', 'reserved-1'])

    def test_all_lookups_invisible_retain_unknown_even_after_conflict(self):
        remote = CreationGoogle(['pending'])
        remote.invisible = True
        with self.assertRaises(drive.DriveError) as caught:
            remote.client().create('book.txt', b'novel', 'raw')
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(remote.posts, ['reserved-1'] * drive.WRITE_ATTEMPTS)
        remote.complete_pending()
        self.assertEqual(len(remote.files), 1)
        with self.assertRaises(drive.DriveError) as restarted:
            remote.client().create('book.txt', b'novel', 'raw')
        self.assertTrue(restarted.exception.uncertain)
        self.assertEqual(len(remote.files), 1)
        self.assertEqual(remote.generated, 1)
        remote.invisible = False
        made = remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(made['id'], 'reserved-1')
        self.assertEqual(len(remote.posts), drive.WRITE_ATTEMPTS * 2)

    def test_restart_before_late_completion_reuses_cloud_reservation(self):
        remote = CreationGoogle(['pending'])
        with self.assertRaises(drive.DriveError):
            remote.client().create('book.txt', b'novel', 'raw', {'uploaded_at': 'first'})
        # No Python Client state is retained; only simulated Drive survives.
        restarted = CreationGoogle(['finish-prior'])
        restarted.properties = copy.deepcopy(remote.properties)
        restarted.pending = copy.deepcopy(remote.pending)
        restarted.revision, restarted.generated = remote.revision, remote.generated
        made = restarted.client().create('book.txt', b'novel', 'raw', {'uploaded_at': 'later'})
        self.assertEqual(made['id'], 'reserved-1')
        self.assertEqual(restarted.generated, 1)
        self.assertEqual(len(restarted.files), 1)

    def test_last_attempt_lost_reply_is_reconciled(self):
        remote = CreationGoogle(['lost'] * (drive.WRITE_ATTEMPTS - 1) + ['lost-applied'])
        made = remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(made['id'], 'reserved-1')
        self.assertEqual(remote.posts, ['reserved-1'] * drive.WRITE_ATTEMPTS)
        self.assertEqual(len(remote.files), 1)

    def test_last_lost_reply_can_be_resolved_after_restart(self):
        remote = CreationGoogle(['lost'] * (drive.WRITE_ATTEMPTS - 1) + ['lost-applied'])
        remote.invisible = True
        with self.assertRaises(drive.DriveError):
            remote.client().create('book.txt', b'novel', 'raw')
        remote.invisible = False
        made = remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(made['id'], 'reserved-1')
        self.assertEqual(len(remote.posts), drive.WRITE_ATTEMPTS)

    def test_unknown_other_upload_cannot_replace_reservation(self):
        remote = CreationGoogle(['pending'])
        with self.assertRaises(drive.DriveError):
            remote.client().create('first.txt', b'first', 'raw')
        with self.assertRaises(drive.DriveError) as caught:
            remote.client().create('second.txt', b'second', 'raw')
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(remote.generated, 1)
        remote.complete_pending()
        with self.assertRaises(drive.DriveError):
            remote.client().create('second.txt', b'second', 'raw')
        self.assertEqual(remote.client().create('first.txt', b'first', 'raw')['id'], 'reserved-1')
        self.assertEqual(remote.client().create('second.txt', b'second', 'raw')['id'], 'reserved-2')
        self.assertEqual(len(remote.files), 2)

    def test_lost_reservation_ack_never_sends_content_and_restart_recovers_id(self):
        remote = CreationGoogle()
        remote.lose_reservation = True
        with self.assertRaises(drive.DriveError):
            remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(remote.posts, [])
        self.assertEqual(remote.client().create('book.txt', b'novel', 'raw')['id'], 'reserved-1')
        self.assertEqual(remote.generated, 1)

    def test_competing_reservation_is_rejected_by_folder_etag(self):
        remote = CreationGoogle()
        remote.before_reserve = lambda: remote.client().create('second.txt', b'second', 'raw')
        with self.assertRaises(drive.Conflict):
            remote.client().create('first.txt', b'first', 'raw')
        self.assertEqual(remote.posts, ['reserved-2'])
        self.assertEqual(len(remote.files), 1)

    def test_existing_reserved_file_must_match_content_and_provenance(self):
        for corrupt in ('checksum', 'signature', 'parent', 'trashed'):
            with self.subTest(corrupt=corrupt):
                remote = CreationGoogle(['lost-applied'])
                remote.invisible = True
                with self.assertRaises(drive.DriveError):
                    remote.client().create('book.txt', b'novel', 'raw')
                item = remote.files['reserved-1']
                if corrupt == 'checksum':
                    item['md5Checksum'] = 'other'
                elif corrupt == 'signature':
                    item['appProperties']['nbe_create_sig'] = 'other'
                elif corrupt == 'parent':
                    item['parents'] = ['elsewhere']
                else:
                    item['trashed'] = True
                remote.invisible = False
                count = len(remote.posts)
                with self.assertRaises(drive.Conflict):
                    remote.client().create('book.txt', b'novel', 'raw')
                self.assertEqual(len(remote.posts), count)

    def test_primary_restart_does_not_treat_empty_list_as_new_database(self):
        remote = CreationGoogle(['pending'])
        client = remote.client()
        with self.assertRaises(drive.DriveError):
            client.save_primary(b'database')
        self.assertEqual(remote.properties[drive.DATABASE_ID], 'reserved-1')
        restarted = remote.client()
        def find(query):
            return [{'id': 'folder'}] if 'mimeType=' in query else []
        with patch.object(restarted, 'find', side_effect=find):
            with self.assertRaises(drive.DriveError) as caught:
                restarted.open()
            self.assertTrue(caught.exception.uncertain)
            self.assertEqual(remote.generated, 1)
            remote.complete_pending()
            self.assertEqual(restarted.open(), b'database')
            self.assertEqual(restarted.file_id, 'reserved-1')
        self.assertEqual(len(remote.files), 1)

    def test_malformed_success_reply_is_checked_using_reserved_id(self):
        remote = CreationGoogle(['malformed'])
        self.assertEqual(remote.client().create('book.txt', b'novel', 'raw')['id'], 'reserved-1')
        self.assertEqual(len(remote.posts), 1)

    def test_failed_reconciliation_read_keeps_original_reservation(self):
        remote = CreationGoogle(['pending'])
        client = remote.client()
        original = client._created_file
        def read(*args, **kwargs):
            if remote.posts:
                raise lost()
            return original(*args, **kwargs)
        with patch.object(client, '_created_file', side_effect=read):
            with self.assertRaises(drive.DriveError) as caught:
                client.create('book.txt', b'novel', 'raw')
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(remote.posts, ['reserved-1'])
        remote.complete_pending()
        self.assertEqual(remote.client().create('book.txt', b'novel', 'raw')['id'], 'reserved-1')
        self.assertEqual(remote.posts, ['reserved-1'])

    def test_same_primary_id_does_not_allow_changed_retry_content(self):
        remote = CreationGoogle(['pending'])
        with self.assertRaises(drive.DriveError):
            remote.client().save_primary(b'first database')
        remote.complete_pending()
        with self.assertRaises(drive.Conflict):
            remote.client().save_primary(b'new unrelated database')
        self.assertEqual(remote.files['reserved-1']['data'], b'first database')
        self.assertEqual(remote.generated, 1)

    def test_deleted_confirmed_upload_does_not_block_unrelated_new_file(self):
        remote = CreationGoogle()
        remote.client().create('old.txt', b'old', 'raw')
        del remote.files['reserved-1']
        self.assertEqual(remote.client().create('new.txt', b'new', 'raw')['id'], 'reserved-2')
        self.assertEqual(len(remote.files), 1)

    def test_definite_create_rejection_never_retries_or_reports_success(self):
        remote = CreationGoogle(['denied'])
        with self.assertRaises(drive.DriveError) as caught:
            remote.client().create('book.txt', b'novel', 'raw')
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(remote.files, {})
        self.assertEqual(remote.posts, ['reserved-1'])
        self.assertNotIn(drive.CREATE_CONFIRMED, remote.properties)

    def test_real_store_failed_initial_creation_reconnects_without_second_database(self):
        import test_cloud
        from novel_blind_eval import cloud, db
        fixture = test_cloud.CloudTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        remote = CreationGoogle(['pending'])
        def client():
            value = remote.client()
            value.find = lambda q: [{'id': 'folder'}] if 'mimeType=' in q else []
            return value
        with self.assertRaises(cloud.Unavailable):
            fixture.store.attach(client())
        self.assertFalse(fixture.store.ready())
        self.assertEqual(len(remote.pending), 1)
        original = remote.pending['reserved-1']['data']
        with self.assertRaises(drive.DriveError) as caught:
            fixture.store.attach(client())
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(remote.generated, 1)
        remote.complete_pending()
        fixture.store.attach(client())
        self.assertTrue(fixture.store.ready())
        self.assertEqual(fixture.store.client.file_id, 'reserved-1')
        self.assertEqual(len(remote.files), 1)
        self.assertTrue(original.startswith(b'SQLite format 3'))
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM users').fetchone()[0], 1)
        fixture.assert_no_business_files()

    def test_new_interpreter_reconciles_without_client_memory_or_local_journal(self):
        remote = CreationGoogle(['pending'])
        with self.assertRaises(drive.DriveError):
            remote.client().create('book.txt', b'novel', 'raw')
        # Only the synthetic remote survives. The new process gets it over
        # stdin, as a real client would obtain it via folder metadata and GET.
        pending = copy.deepcopy(remote.pending['reserved-1'])
        pending['data'] = pending['data'].hex()
        snapshot = dict(properties=remote.properties, revision=remote.revision,
                        generated=remote.generated, pending=pending)
        program = '''import json,sys
from test_drive_create_idempotency import CreationGoogle
state=json.load(sys.stdin)
remote=CreationGoogle(['finish-prior'])
remote.properties=state['properties']
remote.revision,remote.generated=state['revision'],state['generated']
item=state['pending'];item['data']=bytes.fromhex(item['data'])
remote.pending[item['id']]=item
made=remote.client().create('book.txt',b'novel','raw')
print(json.dumps(dict(id=made['id'],files=len(remote.files),generated=remote.generated,posts=remote.posts)))
'''
        result = subprocess.run([sys.executable, '-B', '-c', program], input=json.dumps(snapshot),
                                capture_output=True, text=True, timeout=10,
                                env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path), 'STORAGE_BACKEND': 'local'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(id='reserved-1', files=1, generated=1, posts=['reserved-1']))


if __name__ == '__main__':
    unittest.main()
