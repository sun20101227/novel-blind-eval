"""Independent public-stock acceptance. Temporary stores and loopback only.

Run explicitly, outside unittest discovery: some requirements are intentionally
red on the pre-change baseline. Never weaken these assertions to bless it.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
os.environ['STORAGE_BACKEND'] = 'local'
os.environ['ADMIN_TOKEN'] = 'test-token'

import test_auth
import test_human_ai as human_fixture
import test_long_context_http as long_fixture
import test_user_uploads as upload_fixture
from novel_blind_eval import (
    config, db, human_ai_plans as plans, human_ai_tasks as tasks,
    llm, model_transport, schedules, workspace_inventory,
)

OBSERVATIONS = []
SYNTHETIC_ENDPOINT = dict(model='GPT6astra', base_url='http://127.0.0.1:1/v1', key='synthetic-only')


def observe(test, **values):
    OBSERVATIONS.append(dict(test=test.id(), **values))


def connect_loopback_only(original):
    def connect(sock, address):
        if not isinstance(address, tuple) or address[0] != '127.0.0.1':
            raise AssertionError('Independent acceptance blocks external sockets')
        return original(sock, address)
    return connect


class HumanPublic(unittest.TestCase):
    storage = human_fixture.HumanAITest.storage
    reader = human_fixture.HumanAITest.reader

    def setUp(self):
        human_fixture.HumanAITest.setUp(self)
        self.enterContext(patch.object(llm, 'endpoint', return_value=SYNTHETIC_ENDPOINT))
        self.other = self.reader()
        with db.connect() as c:
            c.execute("UPDATE users SET role='reader' WHERE participant_id IN (?,?)", (self.client.pid, self.other.pid))

    def prepare(self):
        code, response = self.client.call('POST', '/api/human-ai', {'request_key': 'public-a'})
        self.assertEqual(code, 202, response)
        with patch.object(llm, 'chat', side_effect=[human_fixture.PROMPT, human_fixture.DRAFT]) as model:
            tasks.process(response['task']['id'])
        self.assertEqual(model.call_count, 2)
        with db.read() as c:
            row = dict(c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (response['task']['id'],)).fetchone())
        self.assertEqual(row['status'], 'ready', row['error'])
        return row

    def test_a_prepared_group_is_reusable_by_b_without_generation(self):
        row = self.prepare()
        with patch.object(llm, 'chat', side_effect=AssertionError('Reading shared stock must not generate')) as model:
            code_a, a = self.client.call('POST', '/api/human-ai', {'request_key': 'public-a'})
            code_b, b = self.other.call('POST', '/api/human-ai', {'request_key': 'public-b'})
        observe(self, a_status=code_a, b_status=code_b, b_queued=b.get('queued', False), read_model_calls=model.call_count)
        self.assertEqual(code_a, 200, a)
        self.assertEqual(code_b, 200, 'B must receive the existing public group, not a new owner-bound queued task: ' + json.dumps(b, ensure_ascii=False))
        self.assertEqual(model.call_count, 0)
        self.assertEqual({a['battle'][s]['content'] for s in ('a', 'b')}, {b['battle'][s]['content'] for s in ('a', 'b')})
        for response in (a, b):
            encoded = json.dumps(response, ensure_ascii=False)
            for private in ('synthetic-only', human_fixture.PROMPT, row['owner'], self.other.pid):
                self.assertNotIn(private, encoded)
        with db.connect() as c:
            c.execute('UPDATE issues SET issued_at=issued_at-120')
        for client, response in ((self.client, a), (self.other, b)):
            battle = response['battle']
            vote = dict(a=battle['a']['id'], b=battle['b']['id'], winner='a', seconds=60)
            first = client.call('POST', '/api/battle', vote)
            self.assertEqual(first[0], 200, first)
            self.assertEqual(client.call('POST', '/api/battle', vote), first)
            self.assertEqual(client.call('POST', '/api/battle', dict(vote, winner='b'))[0], 409)
        with db.read() as c:
            counts = {r[0]: r[1] for r in c.execute('SELECT participant_id,COUNT(*) FROM battles GROUP BY participant_id')}
            self.assertEqual(counts, {self.client.pid: 1, self.other.pid: 1})
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 1)

    def test_existing_login_and_csrf_policy_remains_enforced(self):
        guest = test_auth.Client(self.client.base)
        with patch.object(llm, 'chat', side_effect=AssertionError('Unauthorized request must not generate')):
            self.assertEqual(guest.call('POST', '/api/human-ai', {'request_key': 'guest'})[0], 401)
            self.assertEqual(self.client.call('POST', '/api/human-ai', {'request_key': 'csrf'}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(self.client.call('GET', '/api/admin/human-ai/plans')[0], 403)


class LongPublic(unittest.TestCase):
    setUp = long_fixture.LongContextHttpTest.setUp
    client = long_fixture.LongContextHttpTest.client
    comparison = long_fixture.LongContextHttpTest.comparison

    def test_same_published_group_two_readers_have_independent_history(self):
        self.enterContext(patch.object(llm, 'endpoint', return_value=SYNTHETIC_ENDPOINT))
        group = self.comparison()
        self.assertEqual(self.admin.call('POST', '/api/admin/long-context/comparisons/' + group['comparison_id'] + '/publish', {})[0], 200)
        b = self.client()
        with patch.object(llm, 'chat', side_effect=AssertionError('Public evaluation must reuse saved chapters')):
            code_a, a_pair = self.reader.call('POST', '/api/long-context/next', {})
            code_b, b_pair = b.call('POST', '/api/long-context/next', {})
            self.assertEqual((code_a, code_b), (200, 200))
            self.assertEqual((a_pair['chapter'], b_pair['chapter']), (1, 1))
            self.assertNotEqual(a_pair['id'], b_pair['id'])
            self.assertEqual({a_pair[s]['content'] for s in ('a', 'b')}, {b_pair[s]['content'] for s in ('a', 'b')})
            for pair in (a_pair, b_pair):
                encoded = json.dumps(pair)
                for field in ('model_snapshot', 'key', 'source_evidence', 'participant', 'comparison_id'):
                    self.assertNotIn('"' + field + '"', encoded)
            score = dict.fromkeys(long_fixture.lc.DIMENSIONS, 4)
            a_vote = dict(id=a_pair['id'], a=score, b=score)
            self.assertEqual(b.call('POST', '/api/long-context/vote', a_vote)[0], 403)
            self.assertEqual(self.reader.call('POST', '/api/long-context/vote', a_vote), (200, {'counted': True}))
            self.assertEqual(self.reader.call('POST', '/api/long-context/vote', a_vote), (200, {'counted': True}))
            self.assertEqual(self.reader.call('POST', '/api/long-context/vote', dict(a_vote, a=dict(score, causality=0)))[0], 409)
            self.assertEqual(self.reader.call('POST', '/api/long-context/next', {})[1]['chapter'], 2)
            self.assertEqual(b.call('POST', '/api/long-context/next', {})[1], b_pair)
            self.assertEqual(b.call('POST', '/api/long-context/vote', dict(a_vote, id=b_pair['id'])), (200, {'counted': True}))
        with db.read() as c:
            issues = list(c.execute('SELECT participant,comparison_id,ballot FROM long_context_review_issues WHERE id IN (?,?)', (a_pair['id'], b_pair['id'])))
            self.assertEqual({r['comparison_id'] for r in issues}, {group['comparison_id']})
            self.assertEqual(len({r['participant'] for r in issues}), 2)
            self.assertTrue(all(r['ballot'] for r in issues))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_reader_scores').fetchone()[0], 4)
        observe(self, shared_comparison=True, independent_reader_issues=2, score_rows=4, duplicate_vote_rows=0)


class LegacyInventory(unittest.TestCase):
    storage = human_fixture.HumanAITest.storage
    reader = human_fixture.HumanAITest.reader

    def setUp(self):
        human_fixture.HumanAITest.setUp(self)
        self.enterContext(patch.object(llm, 'endpoint', return_value=SYNTHETIC_ENDPOINT))

    def seed_old_pool(self):
        readers = [self.client] + [self.reader() for _ in range(10)]
        owners = [reader.pid for reader in readers]
        with db.connect() as c:
            plans.save(c, dict(enabled=True, owners=owners, max_pending=12, interval_seconds=1, daily_calls=100))
        expected = ['ready'] * 7 + ['failed'] * 3 + ['uncertain']
        for index, state in enumerate(expected):
            with db.connect() as c:
                db.set_meta(c, 'human_ai_inventory_next', '0')
            self.assertTrue(plans.tick(), 'Legacy fixture could not admit its next owner')
            with db.read() as c:
                rows = c.execute("SELECT * FROM human_ai_tasks WHERE status='queued'").fetchall()
            self.assertEqual(len(rows), 1)
            if state == 'ready':
                response = [human_fixture.PROMPT, human_fixture.DRAFT]
            elif state == 'failed':
                failure = llm.LLMError('synthetic known rejection')
                failure.uncertain = False
                response = [failure]
            else:
                response = [TimeoutError('synthetic unknown result')]
            with patch.object(llm, 'chat', side_effect=response):
                tasks.process(rows[0]['id'])
            with db.read() as c:
                actual = c.execute('SELECT status FROM human_ai_tasks WHERE id=?', (rows[0]['id'],)).fetchone()[0]
            self.assertEqual(actual, state, f'Legacy fixture row {index}')
        return owners

    def frozen(self):
        with db.read() as c:
            tables = ('human_ai_tasks', 'blind_cases', 'blind_outputs', 'blind_calls', 'site_model_calls')
            return {table: [dict(r) for r in c.execute('SELECT * FROM ' + table + ' ORDER BY id')] for table in tables}

    def test_restarting_legacy_ready_failed_unknown_preserves_all_rows_and_output(self):
        self.seed_old_pool()
        before = self.frozen()
        with patch.object(llm, 'chat', side_effect=AssertionError('Migration must not call a model')) as model:
            db.init()
            db.init()
        after = self.frozen()
        self.assertEqual(before, after)
        self.assertEqual(len(after['blind_outputs']), 7)
        self.assertEqual(sum(row['status'] == 'uncertain' for row in after['blind_calls']), 1)
        observe(self, old_ready=7, old_failed=3, old_uncertain=1, repeated_initialization_preserved=True, model_calls=model.call_count,
                frozen_rows_sha256=hashlib.sha256(json.dumps(after, sort_keys=True).encode()).hexdigest(),
                limitation='Application-level synthetic llm.chat; site budget/transport acceptance is separate')

    def test_seven_ready_and_failed_unknown_do_not_permanently_block_healthy_refill(self):
        self.seed_old_pool()
        before = self.frozen()
        with db.connect() as c:
            db.set_meta(c, 'human_ai_inventory_next', '0')
            status = plans.status(c)
        with patch.object(llm, 'chat', side_effect=AssertionError('Admission must not resend failed/unknown calls')) as model:
            admitted = plans.tick()
        after = self.frozen()
        observe(self, ready=7, failed=3, uncertain=1, configured_max=12, service_state=status['service_state'],
                admitted=admitted, model_calls=model.call_count, task_count_before=len(before['human_ai_tasks']), task_count_after=len(after['human_ai_tasks']))
        self.assertEqual(before['blind_calls'], after['blind_calls'], 'Unknown and failed attempts must be preserved')
        self.assertEqual(before['blind_outputs'], after['blind_outputs'], 'Ready prose must not be lost')
        self.assertTrue(admitted, 'Server stock below target must admit a distinct healthy task instead of being limited to one slot per account')
        self.assertEqual(len(after['human_ai_tasks']), len(before['human_ai_tasks']) + 1)


class WindowBoundary(unittest.TestCase):
    def test_beijing_17_to_21_is_start_inclusive_end_exclusive(self):
        spec = dict(utc_offset=480, weekdays=list(range(7)), start='17:00', end='21:00')
        cases = [('08:59:59', False), ('09:00:00', True), ('12:59:59', True), ('13:00:00', False)]
        for clock, expected in cases:
            moment = datetime.fromisoformat('2026-10-11T' + clock).replace(tzinfo=timezone.utc)
            with self.subTest(utc=clock):
                self.assertEqual(bool(schedules.current_window(spec, moment)), expected)
        observe(self, utc_offset=480, start='17:00', end='21:00', boundary_cases=4,
                limitation='Window helper only; post-slot send boundary must be tested on fixed public-stock implementation')


LIBRARY_TESTS = (
    'test_cross_user_library_reads_are_anonymous_for_cookie_and_personal_key',
    'test_all_upload_sources_share_reads_but_only_admins_see_attribution',
    'test_shared_library_still_requires_login_invitation_and_csrf',
    'test_shared_reading_never_grants_mutation_or_admin_access',
    'test_shared_catalog_paginates_across_owners_and_strips_internal_metadata',
)


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.checks = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.checks.append(dict(test=test.id(), result='pass'))

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.checks.append(dict(test=test.id(), result='fail', reason=str(err[1])))

    def addError(self, test, err):
        super().addError(test, err)
        self.checks.append(dict(test=test.id(), result='error', reason=str(err[1])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--suite', choices=('all', 'library', 'human', 'long', 'legacy', 'window'), default='all')
    args = parser.parse_args()
    suite = unittest.TestSuite()
    if args.suite in ('all', 'library'):
        suite.addTests(upload_fixture.UserUploads(name) for name in LIBRARY_TESTS)
    for label, cls in (('human', HumanPublic), ('long', LongPublic), ('legacy', LegacyInventory), ('window', WindowBoundary)):
        if args.suite in ('all', label):
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(cls))
    candidate = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=ROOT, text=True).strip()
    with patch.object(socket.socket, 'connect', connect_loopback_only(socket.socket.connect)), \
         patch.object(model_transport, 'open_request', side_effect=AssertionError('Real model transport forbidden')):
        result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    report = dict(candidate=candidate, tree=tree, suite=args.suite,
                  script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  tests=result.testsRun, failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                  checks=result.checks, observations=OBSERVATIONS,
                  scope='Temporary stores, real loopback HTTP, synthetic llm.chat and FakeDrive; no production or paid model calls',
                  pending=['fixed backend/frontend SHA', 'public migration contract', 'global budget and concurrent slots',
                           'post-slot time-window boundary', 'model binding IDs', 'browser and public count contract'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
