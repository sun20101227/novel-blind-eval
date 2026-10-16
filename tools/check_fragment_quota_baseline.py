"""Independent observations of the frozen public-stock baseline, not a feature gate.

Runs a git archive in a temporary directory. It neither merges the candidate nor
changes business code. Only loopback sockets and synthetic model replies are used.
The first test intentionally records the old whole-book deduplication limitation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

BASELINE = '66ec40e824943fa369dddeb9b295350d856a2450'


def make_suite():
    # Imports must resolve to the archive, never this checkout or another worktree.
    import test_human_ai as fixture
    from novel_blind_eval import auth, blind_protocol as blind, cloud_books, db, llm
    from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks
    from novel_blind_eval import public_inventory as stock
    from concurrent.futures import ThreadPoolExecutor

    class Baseline(unittest.TestCase):
        storage = fixture.HumanAITest.storage
        reader = fixture.HumanAITest.reader

        def setUp(self):
            fixture.HumanAITest.setUp(self)
            self.no_model = self.enterContext(patch.object(
                llm, 'chat', side_effect=AssertionError('Unexpected model request')))
            self.no_download = self.enterContext(patch.object(
                cloud_books, 'read', side_effect=AssertionError('Unexpected book download')))
            with db.connect() as c:
                uid = c.execute('SELECT id FROM users WHERE participant_id=?',
                                (self.client.pid,)).fetchone()[0]
                db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))

        def create_plan(self, name, **values):
            code, result = self.client.call('POST', '/api/admin/human-ai/plans', dict(
                name=name, request_key=name, enabled=True, interval_seconds=1,
                target_inventory=2, **values))
            self.assertEqual(code, 200, result)
            return result

        def rows(self, table):
            # Table names below are fixed test constants, not HTTP input.
            with db.read() as c:
                return [tuple(r) for r in c.execute('SELECT * FROM ' + table + ' ORDER BY rowid')]

        def dump(self):
            with db.read() as c:
                return '\n'.join(c.iterdump())

        def external(self, content, name='audit-book.txt', digest='a' * 64):
            return dict(content=content, file_id='audit-raw', name=name, source_hash=digest,
                        item=dict(id='audit-raw', name=name, size=5000,
                                  appProperties=dict(kind='raw', source_kind='human')))

        def test_01_observe_whole_book_lock_and_request_identity(self):
            """Known baseline limit: distinct content with the same raw hash is rejected."""
            snap = blind.snapshot(fixture.ENDPOINT)
            a = self.external('山中的雨停了，旅人收起湿伞，顺着石阶回到旧屋。' * 20)
            b = self.external('海上起了风，船长走向船头，远处的灯塔终于亮了。' * 20)
            self.assertNotEqual(a['content'], b['content'])
            with db.write(), db.connect() as c:
                first = blind.choose(c, 'owner-A', 'key-A', snap, external=a)
                same = blind.choose(c, 'owner-A', 'key-A', snap, external=b)
                self.assertEqual(first['id'], same['id'])
                for owner, key, sample in [('owner-B', 'same', a), ('owner-C', 'distinct', b)]:
                    with self.subTest(owner=owner), self.assertRaises(auth.AuthError) as err:
                        blind.choose(c, owner, key, snap, external=sample)
                    self.assertEqual(err.exception.status, 409)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_cases').fetchone()[0], 1)
            self.no_model.assert_not_called()
            self.no_download.assert_not_called()

        def test_02_holdout_excludes_other_chapter_before_reservation(self):
            with db.write(), db.connect() as c:
                c.execute('INSERT INTO book_usage VALUES(?,?,?)', ('audit-book', 'holdout', db.now()))
                with self.assertRaises(auth.AuthError) as err:
                    blind.choose(c, 'new-owner', 'new-key', blind.snapshot(fixture.ENDPOINT),
                                 external=self.external(fixture.SOURCE, 'audit-book#chapter-2.txt'))
                self.assertEqual(err.exception.status, 409)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_cases').fetchone()[0], 0)
            self.no_model.assert_not_called()

        def test_03_concurrent_plans_share_total_and_both_reserve(self):
            a, b = self.create_plan('A'), self.create_plan('B')
            with ThreadPoolExecutor(max_workers=8) as pool:
                # A nonblocking tick drops contending calls by design. Give the
                # scheduler later rounds to progress, checking the cap each time.
                for _ in range(4):
                    with db.connect() as c:
                        c.execute('UPDATE human_ai_plans SET next_due=0')
                    list(pool.map(lambda _: plans.tick(), range(8)))
                    with db.read() as c:
                        self.assertLessEqual(stock.summary(c)['healthy_reserved'], 2)
            with db.read() as c:
                self.assertEqual(stock.summary(c)['healthy_reserved'], 2)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 2)
                served = {r[0] for r in c.execute('SELECT plan_id FROM human_ai_plan_tasks')}
                self.assertEqual(served, {a['plan']['id'], b['plan']['id']})
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 0)
            self.no_model.assert_not_called()

        def test_04_unknown_survives_reinitialization_without_replay(self):
            self.create_plan('unknown')
            self.assertTrue(plans.tick())
            with db.read() as c:
                tid = c.execute('SELECT id FROM human_ai_tasks').fetchone()[0]
            with patch.object(llm, 'chat', side_effect=TimeoutError('synthetic transport uncertainty')) as call:
                tasks.process(tid)
                self.assertEqual(call.call_count, 1)
            before = {table: self.rows(table) for table in
                      ('blind_cases', 'blind_calls', 'human_ai_tasks', 'human_ai_plan_tasks')}
            with db.read() as c:
                self.assertEqual(c.execute('SELECT status FROM human_ai_tasks').fetchone()[0], 'uncertain')
                self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0], 'uncertain')
            db.init()
            db.init()
            tasks.process(tid)
            self.assertEqual(before, {table: self.rows(table) for table in before})
            self.no_model.assert_not_called()

        def test_05_status_http_is_read_only_and_availability_stays_unknown(self):
            plan = self.create_plan('status')
            self.assertTrue(plans.tick())
            with db.read() as c:
                tid = c.execute('SELECT id FROM human_ai_tasks').fetchone()[0]
            with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]) as call:
                tasks.process(tid)
                self.assertEqual(call.call_count, 2)
            before = self.dump()
            for _ in range(3):
                code, result = self.client.call('GET', '/api/admin/human-ai/plans/' + plan['plan']['id'])
                self.assertEqual(code, 200, result)
                self.assertEqual(result['public_inventory']['prepared'], 1)
                self.assertIsNone(result['public_inventory']['available'])
                self.assertEqual(result['public_inventory']['validation_state'], 'needs_validation')
                self.assertEqual(result['public_inventory']['pending_validation'], 1)
            self.assertEqual(self.dump(), before)
            self.no_model.assert_not_called()
            self.no_download.assert_not_called()

        def test_06_existing_http_permission_csrf_and_revision_boundary(self):
            plan = self.create_plan('access')
            path = '/api/admin/human-ai/plans/' + plan['plan']['id']
            secondary = self.reader()  # Fixture returns an ordinary administrator.
            code, data = secondary.call('GET', path)
            self.assertEqual(code, 200, data)
            self.assertFalse(data['can_edit'])
            change = dict(revision=plan['plan']['revision'], enabled=False)
            self.assertEqual(secondary.call('PUT', path, change)[0], 403)
            self.assertEqual(self.client.call('PUT', path, change, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(self.client.call('PUT', path, change)[0], 200)
            self.assertEqual(self.client.call('PUT', path, change)[0], 409)
            with db.connect() as c:
                c.execute("UPDATE users SET role='reader' WHERE participant_id=?", (secondary.pid,))
            self.assertEqual(secondary.call('GET', path)[0], 403)
            self.no_model.assert_not_called()

    return unittest.defaultTestLoader.loadTestsFromTestCase(Baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Write the concise evidence JSON here')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    resolved = subprocess.check_output(['git', 'rev-parse', BASELINE + '^{commit}'], cwd=repo, text=True).strip()
    if resolved != BASELINE:
        raise RuntimeError('Frozen baseline does not match')
    with tempfile.TemporaryDirectory(prefix='fragment-quota-baseline-') as temp:
        folder = Path(temp)
        archive = folder / 'baseline.zip'
        root = folder / 'source'
        with archive.open('wb') as out:
            subprocess.run(['git', 'archive', '--format=zip', BASELINE], cwd=repo, stdout=out, check=True)
        with zipfile.ZipFile(archive) as source:
            for entry in source.infolist():
                if not (root / entry.filename).resolve().is_relative_to(root.resolve()):
                    raise RuntimeError('Archive entry leaves the temporary source directory')
            source.extractall(root)
        def source_hashes():
            return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in root.rglob('*') if p.is_file()}
        before = source_hashes()
        sys.dont_write_bytecode = True
        sys.path[:0] = [str(root), str(root / 'tests')]
        os.environ.update(STORAGE_BACKEND='local', DATA_DIR=str(folder / 'data'),
                          CREDENTIALS_FILE=str(folder / 'credentials.json'))
        original_connect = socket.socket.connect
        original_dns = socket.getaddrinfo

        def local_connect(sock, address):
            if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
                raise AssertionError('Audit permits loopback sockets only')
            return original_connect(sock, address)

        def local_dns(host, *values, **kwargs):
            if host not in ('127.0.0.1', '::1'):
                raise AssertionError('Audit permits loopback name resolution only')
            return original_dns(host, *values, **kwargs)

        started = time.monotonic()
        with patch.object(socket.socket, 'connect', local_connect), \
                patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('No connect_ex permitted')), \
                patch.object(socket, 'getaddrinfo', local_dns):
            result = unittest.TextTestRunner(verbosity=2).run(make_suite())
        unchanged = before == source_hashes()
        report = dict(baseline=BASELINE, tests=result.testsRun,
                      failures=[test.id() for test, _ in result.failures],
                      errors=[test.id() for test, _ in result.errors],
                      elapsed_seconds=round(time.monotonic() - started, 3),
                      archive_unchanged=unchanged, passed=result.wasSuccessful() and unchanged,
                      scope='Frozen baseline observations; not next-feature or release acceptance',
                      known_limit='Distinct fragments with the same whole-book hash are still blocked',
                      real_model_requests=0, real_google_requests=0, production_writes=0)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
