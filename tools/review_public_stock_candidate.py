"""Fixed-candidate public inventory contract checks; synthetic local fixtures only.

The sends suite inherits the frozen 388b28e methods. Its budget fixture supplies
two distinct sources for two workers and uses explicit admin maintenance;
separate HTTP tests verify authority. Original logs are preserved separately.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys

import review_public_stock_migration as migration

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--application', type=Path, required=True)
parser.add_argument('--candidate', required=True)
parser.add_argument('--fixtures', type=Path, required=True)
parser.add_argument('--suite', choices=('sends', 'contract', 'all'), default='all')
parser.add_argument('--filter', action='append', default=[])
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
application = args.application.resolve()
verified = migration.verify_application(application, args.candidate)
sys.path[:0] = [str(application / 'tools'), str(application / 'tests'), str(application)]
import review_public_stock as base
import review_public_stock_sends as sends
import test_human_ai as fixture
import test_auth
from novel_blind_eval import config, credentials, db, llm, models, server, cloud_books
from novel_blind_eval import human_ai_tasks as tasks, human_ai_plans as plans, public_inventory as stock
from novel_blind_eval import model_governance as governance, workspace_inventory, blind_protocol as blind

assert Path(db.__file__).resolve().is_relative_to(application)
assert migration.digest(Path(sends.__file__).read_bytes()) == 'a4afd2ed6118a572cc29b6d6e49d0a6346497bd1c23db1de24e14e5d9f9e412a'


class AdminRetrySends(sends.SendBoundary):
    def test_two_human_workers_share_last_site_call_and_resume_as_budget_wait(self):
        # Public source dedupe intentionally prevents two cases from one source.
        # Give both workers eligible material before testing their shared budget.
        with db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by) VALUES('另一来源','budget-second#1',1,'standard','{}')").lastrowid
            body = '另一本书。' + fixture.SOURCE
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                      (pid, db.human_variant_id(c), body, body, len(body)))
        tids = self.admit(2)
        with db.connect() as c:
            governance.configure(c, dict(daily_calls=1))
        self.reply(fixture.PROMPT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(tasks.process, tids))
        with db.read() as c:
            spent = governance.totals(c, db.now()[:10])
            saved = [dict(r) for r in c.execute('SELECT * FROM site_model_calls')]
            blind_saved = [dict(r) for r in c.execute('SELECT * FROM blind_calls ORDER BY id')]
        states = [self.row(tid)['status'] for tid in tids]
        base.observe(self, wire_requests=len(self.seen), site_calls=spent['calls'], task_states=states,
                     site_statuses=[row['status'] for row in saved])
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.seen[0]['model'], 'gpt-6-astra')
        self.assertEqual(spent['calls'], 1)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]['status'], 'succeeded')
        self.assert_no_slot_leak()
        for tid in tids:
            tasks.control('', tid, 'retry', admin=True)
            tasks.process(tid)
        self.assertEqual(len(self.seen), 1, 'Retries cannot buy another allowance or replay confirmed extraction')
        with db.read() as c:
            self.assertEqual([dict(r) for r in c.execute('SELECT * FROM site_model_calls')], saved)
            self.assertEqual([dict(r) for r in c.execute('SELECT * FROM blind_calls ORDER BY id')], blind_saved)
        self.assertEqual(states, ['budget_wait', 'budget_wait'], 'Global budget Paused must not strand healthy tasks as failed')
        self.assertTrue(all(self.row(tid)['status'] == 'budget_wait' for tid in tids))


class HTTPHelpers:
    reader = fixture.HumanAITest.reader

    def http(self):
        self.http_server = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http = self.http_server
        threading.Thread(target=self.http_server.serve_forever, daemon=True).start()
        self.addCleanup(self.http_server.server_close)
        self.addCleanup(self.http_server.shutdown)

    def admin(self):
        client = test_auth.Client(self.client.base)
        self.assertEqual(client.login()[0], 200)
        return client

    def frozen(self):
        with db.read() as c:
            return {name: [dict(r) for r in c.execute('SELECT * FROM ' + name + ' ORDER BY id')]
                    for name in ('human_ai_tasks', 'blind_cases', 'blind_outputs', 'blind_calls', 'site_model_calls')}

    def source(self):
        body = ('风雪中的小舟靠了岸，老人从舱里取出一盏灯。他把灯交给岸边等候的孩子。\n' * 20)
        with db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by) VALUES('独立新素材','independent-new-book#1',1,'standard','{}')").lastrowid
            sid = c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                            (pid, db.human_variant_id(c), body, body, len(body))).lastrowid
        return sid


class PublicHTTP(HTTPHelpers, unittest.TestCase):
    storage = fixture.HumanAITest.storage
    prepare = base.HumanPublic.prepare

    def setUp(self):
        base.HumanPublic.setUp(self)

    def test_ready_reuse_with_disabled_model_and_public_personal_counts(self):
        self.prepare()
        with db.read() as c:
            before = stock.summary(c)
        with (patch.object(llm, 'enabled', return_value=False), patch.object(llm, 'endpoint', side_effect=ValueError('disabled')),
              patch.object(llm, 'chat', side_effect=AssertionError('No generation')) as model):
            a = self.client.call('POST', '/api/human-ai', {'request_key': 'public-a'})
            b = self.other.call('POST', '/api/human-ai', {'request_key': 'public-b'})
        self.assertEqual((a[0], b[0]), (200, 200), (a, b))
        model.assert_not_called()
        with db.read() as c:
            after = stock.summary(c)
            self.assertEqual((before['generated'], after['generated'], after['prepared']), (1, 1, 1))
            self.assertIsNone(after['available'])
            self.assertEqual(after['pending_validation'], 1)
            self.assertEqual(after['validation_state'], 'needs_validation')
            for pid in (self.client.pid, self.other.pid):
                view = workspace_inventory.response(workspace_inventory.snapshot(c, pid))['human_ai']
                self.assertEqual((view['generated'], view['prepared'], view['personal']['prepared']), (1, 1, 0))
                self.assertEqual(view['personal']['available'], 0)
                self.assertIsNone(view['available'])
        for client, pair in ((self.client, a), (self.other, b)):
            key = 'public-a' if client is self.client else 'public-b'
            self.assertEqual(client.call('POST', '/api/human-ai', {'request_key': key}), pair)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues').fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 1)

    def test_http_control_requires_primary_admin_and_rejects_forged_fields(self):
        code, result = self.client.call('POST', '/api/human-ai', {'request_key': 'control-fixture'})
        self.assertEqual(code, 202)
        tid = result['task']['id']
        with db.connect() as c:
            plans.save(c, dict(enabled=True, interval_seconds=1))
            c.execute('INSERT INTO human_ai_plan_tasks VALUES(?,?,?)', (tid, 'default', ''))
            c.execute("UPDATE human_ai_tasks SET status='budget_wait',stage='budget_wait' WHERE id=?", (tid,))
        admin = self.admin()
        guest = test_auth.Client(self.client.base)
        ordinary_admin = self.reader()
        before = self.frozen()
        for action in ('retry', 'cancel'):
            user_path = '/api/human-ai/tasks/' + tid + '/' + action
            admin_path = '/api/admin/human-ai/plans/default/tasks/' + tid + '/' + action
            self.assertEqual(guest.call('POST', user_path, {})[0], 401)
            for client in (self.client, self.other):
                self.assertEqual(client.call('POST', user_path, {})[0], 403)
                self.assertEqual(client.call('POST', user_path, {'admin': True})[0], 400)
                self.assertEqual(client.call('POST', admin_path, {'admin': True})[0], 403)
            self.assertEqual(ordinary_admin.call('POST', admin_path, {})[0], 403)
            self.assertEqual(admin.call('POST', admin_path, {}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(admin.call('POST', admin_path, {'admin': True})[0], 400)
        self.assertEqual(self.frozen(), before)
        path = '/api/admin/human-ai/plans/default/tasks/' + tid
        self.assertEqual(admin.call('POST', path + '/retry', {})[0], 200)
        self.assertEqual(self.frozen()['human_ai_tasks'][0]['status'], 'queued')
        self.assertEqual(admin.call('POST', path + '/cancel', {})[0], 200)
        self.assertEqual(self.frozen()['human_ai_tasks'][0]['status'], 'cancelled')
        self.assertEqual(self.frozen()['site_model_calls'], before['site_model_calls'])

    def test_status_is_readonly_and_damaged_schema_never_reports_zero(self):
        self.prepare()
        with db.read() as c:
            before = migration.connection_contents(c)
        with (patch.object(llm, 'chat', side_effect=AssertionError('read generated')),
             patch.object(cloud_books, 'read', side_effect=AssertionError('read downloaded')),
             patch.object(tasks, 'validate_remote', side_effect=AssertionError('read validated remote')),
             patch.object(tasks, 'validate_source', side_effect=AssertionError('read validated source')),
              patch.object(plans, 'tick', side_effect=AssertionError('read replenished'))):
            with db.read() as c:
                changes = c.total_changes
                for _ in range(3):
                    view = plans.status(c)
                    for pid in (self.client.pid, self.other.pid):
                        workspace_inventory.response(workspace_inventory.snapshot(c, pid))
                self.assertEqual(changes, c.total_changes)
                self.assertEqual(before, migration.connection_contents(c))
                self.assertIsNone(view['public_inventory']['available'])
        with db.connect() as c:
            c.execute('DROP TABLE human_ai_public_tasks')
        with db.read() as c:
            view = workspace_inventory.response(workspace_inventory.snapshot(c, self.client.pid))['human_ai']
        self.assertEqual(view['state'], 'unavailable')
        self.assertNotIn('available', view)

    def test_multiple_plans_share_last_target_slot_and_single_source_is_not_regenerated(self):
        with db.connect() as c:
            for key in ('A', 'B'):
                plans.create(c, dict(request_key=key, name=key, enabled=True, target_inventory=1, max_pending=1, interval_seconds=1))
        with ThreadPoolExecutor(max_workers=8) as pool:
            admitted = list(pool.map(lambda _: plans.tick(), range(8)))
        self.assertEqual(sum(admitted), 1)
        with db.read() as c:
            rows = list(c.execute('SELECT * FROM human_ai_tasks'))
        self.assertEqual(len(rows), 1)
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]) as model:
            tasks.process(rows[0]['id'])
        self.assertEqual(model.call_count, 2)
        with db.connect() as c:
            plans.create(c, dict(request_key='C', name='C', enabled=True, target_inventory=2, max_pending=1, interval_seconds=1))
        self.assertTrue(plans.tick())
        with db.read() as c:
            second = c.execute("SELECT id FROM human_ai_tasks WHERE status='queued'").fetchone()[0]
            before = [dict(r) for r in c.execute('SELECT * FROM blind_calls ORDER BY id')]
        with patch.object(llm, 'chat', side_effect=AssertionError('Same source cannot be regenerated')) as model:
            tasks.process(second)
        model.assert_not_called()
        with db.read() as c:
            self.assertEqual([dict(r) for r in c.execute('SELECT * FROM blind_calls ORDER BY id')], before)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_cases').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 1)
            self.assertEqual(stock.summary(c)['prepared'], 1)

    def test_no_source_has_explicit_reason_durable_backoff_and_daily_attempt_cap(self):
        clock = {'now': datetime(2026, 10, 11, tzinfo=timezone.utc).timestamp()}
        fake_time = SimpleNamespace(time=lambda: clock['now'])
        with (patch.object(stock, 'time', fake_time), patch.object(plans, 'time', fake_time),
              patch.object(db, 'now', side_effect=lambda: datetime.fromtimestamp(clock['now'], timezone.utc).isoformat(timespec='seconds')),
              patch.object(tasks, '_thread', Mock(is_alive=lambda: True)),
              patch.object(llm, 'chat', side_effect=AssertionError('No source must never call model')) as model):
            with db.connect() as c:
                c.execute('UPDATE premises SET active=0')
                plans.save(c, dict(enabled=True, interval_seconds=1))
            for attempt in range(1, 21):
                self.assertTrue(plans.tick(), f'Expected eligible retry after backoff at attempt {attempt}')
                with db.read() as c:
                    tid = c.execute("SELECT id FROM human_ai_tasks WHERE status='queued'").fetchone()[0]
                tasks.process(tid)
                with db.read() as c:
                    view = plans.status(c)
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], attempt)
                self.assertEqual(view['public_inventory']['prepared'], 0)
                self.assertEqual(view['public_inventory']['reserved'], 0)
                self.assertEqual(view['public_inventory']['available'], 0)
                if attempt < 20:
                    self.assertEqual(view['service_state'], 'source_wait')
                    self.assertIn('书源', view['stop_reason'])
                    delay = view['retry_at'] - clock['now']
                    self.assertEqual(delay, min(3600, 60 * 2 ** min(attempt - 1, 6)))
                    clock['now'] += 2  # interval elapsed, but still inside backoff
                    self.assertFalse(plans.tick())
                    clock['now'] = view['retry_at'] + 1
                else:
                    self.assertEqual(view['service_state'], 'attempt_limit')
            before = self.frozen()
            db.init()
            clock['now'] += 2
            self.assertFalse(plans.tick())
            self.assertEqual(self.frozen(), before)
            model.assert_not_called()


class LegacyContract(HTTPHelpers, unittest.TestCase):
    snapshot_name = 'old-one-claimed.db'
    manifest_name = 'legacy-capture-manifest.json'

    def setUp(self):
        capture = json.loads((migration.ROOT / 'docs/evidence/public-stock' / self.manifest_name).read_text(encoding='utf-8'))
        record = next(x for x in capture['snapshots'] if x['file'] == self.snapshot_name)
        self.original = (args.fixtures / record['file']).resolve()
        self.original_hash = record['sha256']
        self.assertEqual(migration.digest(self.original.read_bytes()), self.original_hash)
        self.addCleanup(lambda: self.assertEqual(migration.digest(self.original.read_bytes()), self.original_hash))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name) / 'migrated.db'
        shutil.copyfile(self.original, target)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=target, PRIVATE=False,
                                        ACCESS_TOKEN='', RATE_LIMIT_PER_MIN=100000, ARENA_REVEAL=True))
        db.init()
        self.http()
        self.client = self.reader()
        with db.connect() as c:
            c.execute("UPDATE users SET role='reader' WHERE participant_id=?", (self.client.pid,))
        self.ep = dict(fixture.ENDPOINT, model='gpt-6-astra')
        self.enterContext(patch.object(llm, 'endpoint', return_value=self.ep))

    def test_claimed_pair_is_reused_and_original_owner_cannot_manage_public_task(self):
        before = self.frozen()
        with db.read() as c:
            original = dict(c.execute('SELECT * FROM blind_battles').fetchone())
            task = dict(c.execute('SELECT * FROM human_ai_tasks WHERE case_id=?', (original['case_id'],)).fetchone())
            session = c.execute('SELECT u.username FROM users u WHERE u.participant_id=?', (task['owner'],)).fetchone()
        legacy_owner = test_auth.Client(self.client.base)
        self.assertEqual(legacy_owner.login(session['username'], 'test-password')[0], 200)
        for action in ('retry', 'cancel'):
            self.assertEqual(legacy_owner.call('POST', '/api/human-ai/tasks/' + task['id'] + '/' + action, {})[0], 403)
        # Bind the original case explicitly: seven old cases share one source;
        # normal random stock ordering is not evidence of claimed reuse.
        with db.connect() as c:
            c.execute('INSERT INTO human_ai_requests VALUES(?,?,?)', (self.client.pid, 'claimed-migration', task['id']))
        with (patch.object(llm, 'enabled', return_value=False), patch.object(llm, 'endpoint', side_effect=ValueError('missing')),
              patch.object(llm, 'chat', side_effect=AssertionError('read regenerated'))):
            code, result = self.client.call('POST', '/api/human-ai', {'request_key': 'claimed-migration'})
        self.assertEqual(code, 200, result)
        self.assertEqual({result['battle'][s]['id'] for s in ('a', 'b')}, {original['text_a'], original['text_b']})
        self.assertEqual(self.frozen(), before)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues WHERE case_id=?', (original['case_id'],)).fetchone()[0], 2)
            self.assertEqual(stock.summary(c)['generated'], 7)

    def test_old_model_wait_new_binding_and_distinct_source_refill_keep_old_rows(self):
        before = self.frozen()
        with patch.object(tasks, '_thread', Mock(is_alive=lambda: True)):
            with db.read() as c:
                status = plans.status(c)
        self.assertEqual(status['service_state'], 'model_wait')
        self.assertEqual(status['plan']['target_inventory'], 12)
        self.assertFalse(plans.tick())
        self.assertEqual(self.frozen(), before)
        source_id = self.source()
        # Register a new synthetic profile; authenticated HTTP explicitly saves
        # it for new generation without rewriting any frozen old case/target.
        with db.connect() as c:
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,catalog_revision) VALUES('migration-new','new',?,'openai','fake','[\"gpt-6-astra\"]',1)", (self.ep['base_url'],))
            profile = models.bind(c, dict(group_id='migration-new', model='gpt-6-astra'))['id']
        admin = self.admin()
        response = admin.call('PUT', '/api/admin/human-ai/plans/default', dict(revision=status['plan']['revision'],
                              profile_id=profile, extraction_profile_id=profile))
        self.assertEqual(response[0], 200, response)
        self.assertEqual(response[1]['plan']['target_inventory'], 12)
        self.assertEqual(response[1]['plan']['max_pending'], 12)
        with patch.object(llm, 'chat', side_effect=AssertionError('Admission must not send')):
            self.assertTrue(plans.tick())
        with db.read() as c:
            fresh = dict(c.execute("SELECT * FROM human_ai_tasks WHERE status='queued'").fetchone())
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]) as model:
            tasks.process(fresh['id'])
        self.assertEqual(model.call_count, 2)
        after = self.frozen()
        for name, records in before.items():
            self.assertEqual([r for r in after[name] if r['id'] in {old['id'] for old in records}], records)
        with db.read() as c:
            new = c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (fresh['id'],)).fetchone()
            self.assertEqual(new['status'], 'ready', new['error'])
            case = c.execute('SELECT * FROM blind_cases WHERE id=?', (new['case_id'],)).fetchone()
            self.assertEqual(str(case['source_id']), str(source_id))
            self.assertEqual(json.loads(case['target'])['model'], 'gpt-6-astra')
            self.assertEqual(stock.summary(c)['generated'], 8)


class UnknownContract(HTTPHelpers, unittest.TestCase):
    snapshot_name = 'old-site-unknown.db'
    manifest_name = 'site-unknown-capture-manifest.json'
    setUp = LegacyContract.setUp

    def test_real_old_site_unknown_is_not_cleared_replayed_or_bypassed_by_reader_keys(self):
        before = self.frozen()
        self.assertEqual(len(before['site_model_calls']), 1)
        self.assertEqual(before['site_model_calls'][0]['status'], 'uncertain')
        task = before['human_ai_tasks'][0]
        with patch.object(llm, 'chat', side_effect=AssertionError('Unknown must not replay')) as model:
            db.init()
            db.init()
            other = self.reader()
            for client in (self.client, other):
                for key in ('new-key-one', 'new-key-two'):
                    code, response = client.call('POST', '/api/human-ai', {'request_key': key})
                    self.assertEqual(code, 202, response)
                    self.assertEqual(response['task']['id'], task['id'])
                    self.assertEqual(response['task']['status'], 'uncertain')
            tasks.process(task['id'])
            admin = self.admin()
            route = '/api/admin/human-ai/tasks/' + task['id'] + '/retry'
            self.assertEqual(admin.call('POST', route, {})[0], 400)
            self.assertEqual(self.frozen(), before)
            route = '/api/admin/human-ai/plans/default/tasks/' + task['id'] + '/cancel'
            self.assertEqual(admin.call('POST', route, {})[0], 200)
            tasks.process(task['id'])
            model.assert_not_called()
        after = self.frozen()
        self.assertEqual(after['site_model_calls'], before['site_model_calls'])
        self.assertEqual(after['blind_calls'], before['blind_calls'])
        self.assertEqual(after['blind_cases'], before['blind_cases'])
        self.assertEqual(after['human_ai_tasks'][0]['status'], 'uncertain')
        self.assertEqual(len(after['human_ai_tasks']), 1)


def main():
    suite = unittest.TestSuite()
    classes = ([AdminRetrySends] if args.suite == 'sends' else [PublicHTTP, LegacyContract, UnknownContract] if args.suite == 'contract'
               else [AdminRetrySends, PublicHTTP, LegacyContract, UnknownContract])
    for cls in classes:
        for name in unittest.defaultTestLoader.getTestCaseNames(cls):
            if not args.filter or any(word in name for word in args.filter):
                suite.addTest(cls(name))
    assert suite.countTestCases(), 'No matching tests'
    with (tempfile.TemporaryDirectory() as temporary,
         patch.object(credentials, 'path', return_value=Path(temporary) / 'credentials.json'),
         patch.object(credentials, 'model_secret', return_value='synthetic'),
          patch.object(socket.socket, 'connect', base.connect_loopback_only(socket.socket.connect))):
        result = unittest.TextTestRunner(verbosity=2, resultclass=base.Result).run(suite)
    report = dict(candidate=args.candidate, application=verified, application_after=migration.verify_application(application, args.candidate),
                  tool_sha256=migration.digest(Path(__file__).read_bytes()), inherited_sends_sha256=migration.digest(Path(sends.__file__).read_bytes()),
                  tests=result.testsRun, failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                  checks=result.checks, observations=base.OBSERVATIONS,
                  scope='Fixed archive, isolated SQLite, synthetic credentials/model replies; sends suite uses real loopback model HTTP; contract suite uses synthetic llm.chat for setup/refill')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
