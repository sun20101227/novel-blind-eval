"""Dashboard units, session isolation and snapshot-only aggregation."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_studio_api as fixture
from novel_blind_eval import auth, cloud_books, config, db, llm
from novel_blind_eval import blind_protocol, human_ai_tasks, human_ai_inventory, human_ai_plans, long_context_arena, long_context_review, long_context_supply
from novel_blind_eval import workspace_inventory as inventory


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(':memory:')
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        for module in (db, blind_protocol, human_ai_tasks, human_ai_inventory, long_context_arena, long_context_review, long_context_supply):
            self.c.executescript(module.SCHEMA)
        self.c.execute("INSERT INTO premises(id,text,source) VALUES(1,'SYNTHETIC PREMISE','book#1')")
        self.spec = llm.spec(dict(self.c.execute('SELECT * FROM premises').fetchone()))
        for vid in (1, 2, 3):
            self.c.execute("INSERT INTO variants(id,name,kind,status) VALUES(?,?,'prompt','approved')", (vid, str(vid)))
        self.c.execute("INSERT INTO variants(id,name,kind,status) VALUES(4,'human','human','approved')")

    def text(self, tid, vid, **kw):
        self.c.execute('INSERT INTO texts(id,premise_id,variant_id,content,spec) VALUES(?,1,?,?,?)', (tid, vid, 'SECRET PROSE', self.spec))
        for key, val in kw.items():
            self.c.execute(f'UPDATE texts SET {key}=? WHERE id=?', (val, tid))

    def read(self, pid='me'):
        self.c.commit()
        before = self.c.total_changes
        self.c.execute('PRAGMA query_only=ON')
        try:
            with patch.object(cloud_books, 'read', side_effect=AssertionError('no Drive text reads')), patch.object(llm, 'chat', side_effect=AssertionError('no model calls')):
                saved = inventory.snapshot(self.c, pid)
                out = inventory.response(saved)
            self.assertEqual(self.c.total_changes, before)
            for secret in ('SECRET', 'book#1', 'private-model', 'private-owner'):
                self.assertNotIn(secret, json.dumps(out))
            return out
        finally:
            self.c.execute('PRAGMA query_only=OFF')

    def human(self, tid, owner='me', state='ready', content=True, **kw):
        self.c.execute("INSERT INTO human_ai_tasks(id,owner,status,stage,target,case_id,created_at,updated_at) VALUES(?,?,?,'stage','{}',?,'now','now')", (tid, owner, state, tid))
        self.c.execute("INSERT INTO human_ai_public_tasks VALUES(?,'legacy','')", (tid,))
        self.c.execute("INSERT INTO blind_cases(id,owner,request_key,source_id,source_hash,source_ref,source_text,fragment_start,fragment,source_file_id,protocol,prompt_version,context_version,generator) VALUES(?,?,?,99,'hash',?,'SECRET',0,'SECRET',?,'public-blind-v1','p','c','private-model')", (tid, owner, tid, kw.get('source', 'book#1'), kw.get('file_id', 'cloud-file')))
        if content:
            self.c.execute("INSERT INTO blind_outputs VALUES(?,?,'{}','SECRET','now')", (tid, tid))

    def add_run(self, rid, cid='group', state='finished', chapters=2, **kw):
        req = dict(comparison_id=cid, turns=2, split='training', review_scope='chapter_and_overall', source='SECRET', model='private-model', **kw)
        self.c.execute("INSERT INTO long_context_runs(id,name,status,request,source_digest,model_snapshot) VALUES(?,'SECRET',?,?,'hash','{}')", (rid, state, json.dumps(req)))
        for turn in range(chapters):
            self.c.execute("INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,status) VALUES(?,?,'full','SECRET','SECRET','SECRET','SECRET','succeeded')", (rid, turn))

    def publish(self, cid, ids):
        self.c.execute("INSERT INTO long_context_publications VALUES(?,?,'now')", (cid, json.dumps(ids)))

    def test_standard_pool_stale_archive_private_holdout_and_pairs(self):
        for tid, vid in ((1, 1), (2, 1), (3, 2), (4, 3), (5, 4)):
            self.text(tid, vid)
        self.text(6, 2, archived=1)
        self.text(7, 2, spec='old')
        self.text(8, 2, active=0)
        data = self.read()['standard']
        self.assertEqual((data['articles'], data['possible_pairs']), (4, 5))
        self.c.execute("UPDATE variants SET internal=1 WHERE id=3")
        self.assertEqual(self.read()['standard']['possible_pairs'], 2)
        self.c.execute("INSERT INTO book_usage VALUES('book','holdout','now')")
        self.assertEqual(self.read()['standard']['articles'], 0)
        self.c.execute('DELETE FROM book_usage')
        self.c.execute("INSERT INTO batch_premises VALUES(1,1,'development','book','spec')")
        self.assertEqual(self.read()['standard']['possible_pairs'], 0)

    def test_current_reader_reveals_skips_and_duplicate_pair_history(self):
        for tid, vid in ((1, 1), (2, 2), (3, 3)):
            self.text(tid, vid)
        self.c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner) VALUES('me',1,1,2,'tie')")
        self.c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner) VALUES('me',1,2,1,'a')")
        with patch.object(config, 'ARENA_REVEAL', False):
            self.assertEqual(self.read()['standard']['personal']['available'], 2)
        with patch.object(config, 'ARENA_REVEAL', True):
            self.assertEqual(self.read()['standard']['personal']['available'], 0)
            self.assertEqual(self.read('someone')['standard']['personal']['available'], 3)
        self.c.execute("INSERT INTO skips(participant_id,premise_id,text_a,text_b,reason) VALUES('me',1,1,3,'情境看不懂')")
        self.assertEqual(self.read()['standard']['personal']['articles'], 0)

    def test_human_claimed_stays_public_but_not_automatically_readable(self):
        self.human('a'); self.human('b', 'private-owner')
        self.human('missing-output', content=False)
        self.human('claimed', state='claimed')
        self.human('already-issued')
        self.c.execute("INSERT INTO blind_battles VALUES('already-issued','me',1,1,2)")
        for state in ('queued', 'running', 'failed', 'uncertain', 'budget_wait', 'cancelled', 'future'):
            self.human(state, state=state)
        data = self.read()['human_ai']
        self.assertEqual(data['prepared'], 4)
        self.assertEqual(data['personal']['prepared'], 4)
        self.assertIsNone(data['personal']['available'])
        self.assertEqual(data['tasks']['generating'], 2)
        self.assertEqual(data['tasks']['unknown'], 1)
        self.c.execute("INSERT INTO book_usage VALUES('book','holdout','now')")
        self.assertEqual(self.read()['human_ai']['personal']['available'], 0)

    def test_human_missing_local_source_and_no_session(self):
        self.human('a', file_id='')
        self.assertEqual(self.read()['human_ai']['personal']['available'], 0)
        data = self.read(None)
        for name in ('standard', 'human_ai', 'long_form'):
            self.assertEqual(data[name]['personal']['state'], 'no_reader')
            self.assertIsNone(data[name]['personal']['available'])

    def test_singleton_inventory_scope_not_recent_fifty_or_reader_warm(self):
        self.c.execute('DROP TABLE IF EXISTS human_ai_plan_tasks')
        self.c.execute('DROP TABLE IF EXISTS human_ai_plans')
        for i in range(51):
            tid = 'plan-' + str(i)
            self.human(tid)
            self.c.execute("INSERT INTO human_ai_inventory_tasks VALUES(?,1,'now')", (tid,))
        self.human('warm')
        # One saved case counts once, even if legacy tasks reference it twice.
        self.c.execute("INSERT INTO human_ai_tasks SELECT 'duplicate',owner,status,stage,target,case_id,error,error_code,created_at,updated_at,started FROM human_ai_tasks WHERE id='plan-0'")
        self.human('already-claimed', state='claimed')
        self.c.execute("INSERT INTO human_ai_inventory_tasks VALUES('already-claimed',1,'now')")
        data = self.read()['human_ai']
        self.assertEqual(data['plan_mode'], 'singleton')
        self.assertEqual((data['prepared'], data['plan_prepared'], data['other_prepared']), (53, 52, 1))
        self.assertEqual(data['personal']['prepared'], 53)

    def test_multiple_plans_count_tasks_not_overlapping_audiences_or_default(self):
        self.c.executescript(human_ai_plans.SCHEMA)
        for pid in ('default', 'a', 'archived'):
            self.c.execute("INSERT INTO human_ai_plans(id,name,spec,revision,request_key,request_body,archived,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'now','now')",
                           (pid, 'SECRET', json.dumps({'owners': ['me', 'other']}), 1, pid, '{}', int(pid == 'archived')))
        for tid, pid in (('one', 'a'), ('two', 'archived')):
            self.human(tid)
            self.c.execute("INSERT INTO human_ai_plan_tasks VALUES(?,?,'')", (tid, pid))
            # The legacy association remains too; it is not a second inventory.
            self.c.execute("INSERT INTO human_ai_inventory_tasks VALUES(?,1,'now')", (tid,))
        self.human('warm')
        for state in ('running', 'failed', 'uncertain', 'claimed'):
            self.human(state, state=state)
            self.c.execute("INSERT INTO human_ai_plan_tasks VALUES(?,'default','')", (state,))
        data = self.read()['human_ai']
        self.assertEqual(data['plan_mode'], 'multiple')
        self.assertEqual((data['plan_count'], data['archived_plan_count']), (3, 1))
        self.assertEqual((data['prepared'], data['plan_prepared'], data['default_plan_prepared'], data['other_prepared']), (4, 3, 1, 1))
        self.assertEqual(data['personal']['prepared'], 4)
        self.assertEqual(self.read('other')['human_ai']['personal']['prepared'], 4)
        self.c.execute('DROP TABLE human_ai_plans')
        self.assertEqual(self.read()['human_ai'], {'state': 'unavailable'})

    def test_long_units_two_arms_not_two_books_scores_never_counted(self):
        self.add_run(1); self.add_run(2); self.add_run(3, cid=None, state='running', chapters=1)
        self.publish('group', [1, 2])
        self.c.execute("INSERT INTO long_context_scores(run_id,turn,causality,motivation,foreshadowing,timeline,total) VALUES(1,0,4,4,4,4,4)")
        data = self.read()['long_form']
        self.assertEqual((data['groups'], data['versions'], data['standalone_versions'], data['generated_chapters']), (1, 3, 1, 5))
        self.assertEqual(data['group_states']['completed'], 1)
        self.assertEqual(data['personal']['pending_validation'], 1)
        self.assertIsNone(data['personal']['available'])
        # Historical ratings do not re-open a completed reader assignment.
        for turn in (0, 1, -1):
            self.c.execute("INSERT INTO long_context_review_issues(id,participant,comparison_id,run_a,run_b,turn,ballot) VALUES(?,'me','group',1,2,?,'done')", (str(turn), turn))
        self.assertEqual(self.read()['long_form']['personal']['available'], 0)
        self.assertEqual(self.read('someone')['long_form']['personal']['pending_validation'], 1)

    def test_long_group_states_incomplete_chapters_and_revocation(self):
        for i, state in enumerate(('finished', 'running', 'failed', 'paused', 'uncertain', 'future')):
            self.add_run(i*2+1, str(i), state, chapters=1)
            self.add_run(i*2+2, str(i), state)
        states = self.read()['long_form']['group_states']
        self.assertEqual(states['completed'], 0)
        self.assertEqual(states['unknown'], 2)  # incomplete finished group and future state
        for s in ('generating', 'failed', 'paused', 'uncertain'):
            self.assertEqual(states[s], 1)
        self.publish('0', [1, 2])
        self.c.execute("INSERT INTO long_context_reviews(id,request_key,fingerprint,comparison_id,baseline_run,candidate_run,manifest,enabled,created_at,updated_at) VALUES('r','r','hash','0',1,2,'{}',0,'now','now')")
        self.assertEqual(self.read()['long_form']['personal']['available'], 0)

    def test_unknown_records_and_category_errors_do_not_become_zero(self):
        self.add_run(1); self.add_run(2); self.publish('group', [1, 2])
        self.c.execute("UPDATE long_context_runs SET request='bad JSON' WHERE id=1")
        data = self.read()['long_form']
        self.assertEqual(data['unknown_versions'], 1)
        self.assertEqual(data['personal']['state'], 'needs_validation')
        self.c.execute('DROP TABLE human_ai_tasks')
        data = self.read()
        self.assertEqual(data['human_ai'], {'state': 'unavailable'})
        self.assertEqual(data['standard']['state'], 'ok')

    def test_snapshot_is_detached_and_queries_are_batched(self):
        for i in range(100):
            self.add_run(2*i+1, str(i)); self.add_run(2*i+2, str(i))
        queries = []
        self.c.set_trace_callback(queries.append)
        saved = inventory.snapshot(self.c, 'me')
        self.c.set_trace_callback(None)
        self.assertLess(len(queries), 25)
        self.c.execute('DELETE FROM long_context_steps')
        self.assertEqual(inventory.response(saved)['long_form']['generated_chapters'], 400)
        self.assertEqual(self.read()['long_form']['generated_chapters'], 0)


class InventoryHTTP(unittest.TestCase):
    setUp = fixture.StudioAPI.setUp

    def test_admin_reader_key_only_and_readonly_route(self):
        version = self.fixture.remote.version
        with patch.object(db, 'connect', side_effect=AssertionError('must use confirmed snapshot')):
            status, data = self.client.call('GET', '/api/admin/workspace/inventory')
        self.assertEqual(status, 200, data)
        self.assertEqual(self.fixture.remote.version, version)
        self.assertEqual(data['human_ai']['plan_mode'], 'multiple')
        self.assertNotEqual(data['human_ai']['personal']['state'], 'no_reader')
        self.client.cookie = ''
        status, data = self.client.call('GET', '/api/admin/workspace/inventory', headers={'X-Admin-Token': 'test-token'})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['human_ai']['personal']['state'], 'no_reader')
        with db.connect() as c:
            auth.create_user(c, 'reader', 'reader@example.invalid', 'reader-password', verified=True)
        self.client.login('reader', 'reader-password')
        self.assertEqual(self.client.call('GET', '/api/admin/workspace/inventory')[0], 403)


if __name__ == '__main__':
    unittest.main()
