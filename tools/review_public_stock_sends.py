"""Actual loopback model HTTP, real slots and ledgers; no llm.chat replacement."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'tests'), str(ROOT)]
import review_public_stock as base
import test_writing_continuation_transport as wire_fixture
import test_human_ai as human_fixture
from account_fixture import reader_session
from novel_blind_eval import db, llm, models, config, schedules
from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks
from novel_blind_eval import model_governance as governance, long_context_tasks as long_tasks

WINDOW = dict(utc_offset=480, weekdays=list(range(7)), start='17:00', end='21:00')


class SendBoundary(unittest.TestCase):
    reply = wire_fixture.ContinuationTransport.reply
    statuses = wire_fixture.ContinuationTransport.statuses

    def setUp(self):
        wire_fixture.ContinuationTransport.setUp(self)
        self.clock = {'now': datetime(2026, 10, 11, 9, 0, tzinfo=timezone.utc)}
        clock = self.clock
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                current = clock['now']
                return current.astimezone(tz) if tz else current.replace(tzinfo=None)
        self.enterContext(patch.object(schedules, 'datetime', Frozen))
        self.enterContext(patch.object(config, 'LLM_CONCURRENCY', 1))
        self.ep = dict(model='gpt-6-astra', base_url=self.root + '/openai', protocol='openai',
                       key='synthetic', parameters=dict(stream=False, max_tokens=1000, temperature=None))
        with db.connect() as c:
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,catalog_revision) VALUES('window-group','synthetic',?,'openai','fake','[\"gpt-6-astra\"]',1)", (self.ep['base_url'],))
            profile = models.bind(c, dict(group_id='window-group', model='gpt-6-astra', parameters=self.ep['parameters']))
            self.profile = profile['id']
            self.snap = models.select_snapshot(c, self.profile)
            db.set_meta(c, 'model_routing', json.dumps(dict.fromkeys(('analysis', 'generation', 'improvement'), self.profile)))
            c.execute('UPDATE premises SET active=0')
            vid = db.human_variant_id(c)
            premise = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by,created_at) VALUES('合成公共原文','window-book#1',1,'standard','{}',?)", (db.now(),)).lastrowid
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars,created_at) VALUES(?,?,?,?,?,?)',
                      (premise, vid, human_fixture.SOURCE, human_fixture.SOURCE, len(human_fixture.SOURCE), db.now()))
        self.enterContext(patch.object(llm, 'endpoint', return_value=self.ep))
        _, _, self.owner = reader_session()

    def at(self, hour, minute=0, second=0):
        self.clock['now'] = datetime(2026, 10, 11, hour, minute, second, tzinfo=timezone.utc)

    def row(self, tid):
        with db.read() as c:
            return dict(c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (tid,)).fetchone())

    def admit(self, count=1):
        owners = [self.owner]
        for _ in range(count - 1):
            owners.append(reader_session()[2])
        with db.connect() as c:
            plans.save(c, dict(enabled=True, owners=owners, max_pending=count, schedule=WINDOW,
                               profile_id=self.profile, extraction_profile_id=self.profile, interval_seconds=1))
        admitted = []
        for _ in range(count):
            with db.connect() as c:
                db.set_meta(c, 'human_ai_inventory_next', '0')
            self.assertTrue(plans.tick())
            with db.read() as c:
                admitted = [r[0] for r in c.execute("SELECT id FROM human_ai_tasks WHERE status='queued' ORDER BY id")]
        self.assertEqual(len(admitted), count)
        return admitted

    def assert_no_slot_leak(self):
        with models._slots:
            self.assertEqual(models._inflight, 0)
            self.assertEqual(len(models._waiting), 0)

    def closed_after_queue(self, work):
        errors = []
        def run():
            try:
                work()
            except BaseException as exc:
                errors.append(exc)
        with models.slot():
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 5
            waiting = False
            while thread.is_alive() and time.monotonic() < deadline:
                with models._slots:
                    waiting = bool(models._waiting)
                if waiting:
                    break
                time.sleep(.01)
            self.at(13)
        thread.join(10)
        self.assertFalse(thread.is_alive(), 'worker failed to release after window closed')
        self.assertFalse(errors, errors)
        self.assertTrue(waiting, 'test must observe actual slot contention')
        self.assert_no_slot_leak()

    def test_human_normal_two_steps_use_only_confirmed_model_binding(self):
        tid = self.admit()[0]
        self.reply(human_fixture.PROMPT)
        self.reply(human_fixture.DRAFT)
        tasks.process(tid)
        self.assertEqual(self.row(tid)['status'], 'ready', self.row(tid))
        self.assertEqual([r['model'] for r in self.seen], ['gpt-6-astra'] * 2)
        self.assertEqual(self.statuses(), ['succeeded'] * 2)
        self.assert_no_slot_leak()

    def test_human_actual_slot_wait_crossing_21_sends_nothing(self):
        tid = self.admit()[0]
        self.reply(human_fixture.PROMPT)
        self.closed_after_queue(lambda: tasks.process(tid))
        base.observe(self, wire_requests=len(self.seen), task_status=self.row(tid)['status'], site_statuses=self.statuses())
        self.assertEqual(len(self.seen), 0)
        self.assertNotIn('uncertain', self.statuses())
        self.assertEqual(self.row(tid)['status'], 'budget_wait', 'time-window Paused must stay resumable, not become failed')

    def test_human_pause_after_durable_reservation_preserves_budget_wait(self):
        tid = self.admit()[0]
        begin = governance.begin
        def reserve(*args, **kwargs):
            result = begin(*args, **kwargs)
            self.at(13)
            return result
        with patch.object(governance, 'begin', side_effect=reserve):
            tasks.process(tid)
        base.observe(self, wire_requests=len(self.seen), task_status=self.row(tid)['status'], site_statuses=self.statuses())
        self.assertEqual(self.seen, [])
        self.assertEqual(self.statuses(), ['not_sent'])
        with db.read() as c:
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 0)
        self.assert_no_slot_leak()
        self.assertEqual(self.row(tid)['status'], 'budget_wait')

    def test_human_extraction_finishes_outside_window_then_resumes_without_replay(self):
        tid = self.admit()[0]
        self.reply(human_fixture.PROMPT, callback=lambda: self.at(13))
        tasks.process(tid)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.row(tid)['status'], 'budget_wait', self.row(tid))
        with db.read() as c:
            self.assertEqual(c.execute('SELECT hidden_prompt FROM blind_cases WHERE id=?', (self.row(tid)['case_id'],)).fetchone()[0], human_fixture.PROMPT)
        self.at(9)
        with db.connect() as c:
            db.set_meta(c, 'human_ai_inventory_next', '0')
        self.assertTrue(plans.tick())
        self.reply(human_fixture.DRAFT)
        tasks.process(tid)
        self.assertEqual(self.row(tid)['status'], 'ready', self.row(tid))
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.statuses(), ['succeeded'] * 2)

    def test_human_final_sent_generation_can_save_ready_after_21(self):
        tid = self.admit()[0]
        self.reply(human_fixture.PROMPT)
        self.reply(human_fixture.DRAFT, callback=lambda: self.at(13))
        tasks.process(tid)
        with db.read() as c:
            outputs = c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0]
        base.observe(self, wire_requests=len(self.seen), saved_outputs=outputs, task_status=self.row(tid)['status'])
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(outputs, 1)
        self.assertEqual(self.statuses(), ['succeeded'] * 2)
        self.assertEqual(self.row(tid)['status'], 'ready', 'Window closing cannot hide a fully confirmed public result')

    def test_two_human_workers_share_last_site_call_and_resume_as_budget_wait(self):
        from concurrent.futures import ThreadPoolExecutor
        tids = self.admit(2)
        with db.connect() as c:
            governance.configure(c, dict(daily_calls=1))
        self.reply(human_fixture.PROMPT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(tasks.process, tids))
        with db.read() as c:
            spent = governance.totals(c, db.now()[:10])
            saved = [dict(r) for r in c.execute('SELECT * FROM site_model_calls')]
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
            row = self.row(tid)
            tasks.control(row['owner'], tid, 'retry')
            tasks.process(tid)
        self.assertEqual(len(self.seen), 1, 'Retries cannot buy another allowance or replay confirmed extraction')
        with db.read() as c:
            self.assertEqual([dict(r) for r in c.execute('SELECT * FROM site_model_calls')], saved)
        self.assertEqual(states, ['budget_wait', 'budget_wait'], 'Global budget Paused must not strand healthy tasks as failed')
        self.assertTrue(all(self.row(tid)['status'] == 'budget_wait' for tid in tids))

    def long_plan(self, *, source_mode='manual', enabled=True, **extra):
        spec = dict(source_mode=source_mode, source='信使走进城门，递出了书信。', turns=1,
                    profile_id=self.profile, memory_profile_id=self.profile, output_tokens=100,
                    schedule=WINDOW, interval_seconds=1, **extra)
        with db.connect() as c:
            return long_tasks.save(c, dict(name='window-test', request_key='window-test', enabled=enabled, spec=spec))

    def test_long_model_topic_slot_crossing_21_prevents_send(self):
        self.long_plan(source_mode='model')
        self.reply('一个虚构世界的信使故事。')
        self.closed_after_queue(long_tasks.tick)
        self.assertEqual(self.seen, [])
        self.assertNotIn('uncertain', self.statuses())

    def test_long_confirmed_topic_saved_and_chapter_waits_for_window(self):
        plan = self.long_plan(source_mode='model')
        self.reply('信使带来一封神秘书信。', callback=lambda: self.at(13))
        long_tasks.tick()
        self.assertEqual(len(self.seen), 1)
        with db.read() as c:
            topic = dict(c.execute('SELECT * FROM long_context_calls WHERE turn=-1').fetchone())
            self.assertEqual(topic['status'], 'succeeded')
            self.assertIn('神秘书信', topic['response'])
        long_tasks.tick()
        self.assertEqual(len(self.seen), 1)
        self.at(9)
        with db.connect() as c:
            c.execute('UPDATE long_context_tasks SET next_due=0 WHERE id=?', (plan['id'],))
        self.reply('信使循着约定走到了河边。')
        long_tasks.tick()
        self.assertEqual(len(self.seen), 2)
        self.assertEqual([r['model'] for r in self.seen], ['gpt-6-astra'] * 2)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM long_context_steps WHERE status='succeeded'").fetchone()[0], 1)

    def test_disabled_long_plan_and_out_of_window_tick_never_send(self):
        plan = self.long_plan(enabled=False)
        self.assertFalse(long_tasks.tick())
        with db.connect() as c:
            self.assertFalse(long_tasks.get(c, plan['id'])['enabled'])
            long_tasks.save(c, dict(enabled=True), plan['id'])
        self.at(13)
        self.assertFalse(long_tasks.tick())
        self.assertEqual(self.seen, [])

    def test_long_memory_slot_crossing_21_prevents_compression_send(self):
        self.long_plan(strategy='model_summary', context_limit=1200)
        self.closed_after_queue(long_tasks.tick)
        self.assertEqual(self.seen, [])
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_memories').fetchone()[0], 0)

    def test_long_memory_saved_after_21_and_not_regenerated_on_resume(self):
        plan = self.long_plan(strategy='model_summary', context_limit=1200)
        memory = json.dumps(dict(records=[dict(subject='信使', fact='带来书信', quote='信使走进城门')]))
        self.reply(memory, callback=lambda: self.at(13))
        long_tasks.tick()
        self.assertEqual(len(self.seen), 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_memories').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_steps').fetchone()[0], 0)
        long_tasks.tick()
        self.assertEqual(len(self.seen), 1)
        self.at(9)
        with db.connect() as c:
            c.execute('UPDATE long_context_tasks SET next_due=0 WHERE id=?', (plan['id'],))
        self.reply('信使随后走到了河边。')
        long_tasks.tick()
        self.assertEqual(len(self.seen), 2)
        self.assertEqual([r['model'] for r in self.seen], ['gpt-6-astra'] * 2)
        self.assertIn('可核对的记忆', self.seen[0]['messages'][-1]['content'])
        self.assertNotIn('可核对的记忆', self.seen[1]['messages'][-1]['content'])

    def test_long_comparison_arms_share_window_and_keep_completed_branch(self):
        plan = self.long_plan(strategy='full', review_policy=dict(enabled=True, strategy='tail', scope='chapter', minimum_readers=1, max_pending=2))
        self.reply('第一条对照分支已经完成。', callback=lambda: self.at(13))
        long_tasks.tick()
        long_tasks.tick()
        self.assertEqual(len(self.seen), 1)
        with db.read() as c:
            saved = [tuple(r) for r in c.execute("SELECT run_id,response FROM long_context_steps WHERE status='succeeded'")]
            self.assertEqual(len(saved), 1)
        self.at(9)
        with db.connect() as c:
            c.execute('UPDATE long_context_tasks SET next_due=0 WHERE id=?', (plan['id'],))
        self.reply('第二条对照分支同样完成。')
        long_tasks.tick()
        self.assertEqual(len(self.seen), 2)
        with db.read() as c:
            after = [tuple(r) for r in c.execute("SELECT run_id,response FROM long_context_steps WHERE status='succeeded'")]
            self.assertEqual(len(after), 2)
            self.assertIn(saved[0], after)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_publications').fetchone()[0], 1)

    def evolution_plan(self, enabled=True):
        from novel_blind_eval import evolution, evolution_plans as evolution_plans, evolution_worker
        user = {'id': 1, 'username': 'admin', 'role': 'admin'}
        with db.connect() as c:
            evolution_worker.configure(c, user, {'enabled': False})
            vid = c.execute("INSERT INTO variants(kind,name,status,system_prompt,model_snapshot) VALUES('prompt','窗口基线','approved','BASELINE',?)", (models.encode(self.snap),)).lastrowid
            pid = c.execute("INSERT INTO premises(text,source,genre) VALUES('开发情境','window-development','fiction')").lastrowid
            tid = c.execute("INSERT INTO texts(premise_id,variant_id,content,source_note) VALUES(?,?,?,'开发情境')", (pid, vid, '历史合成正文。' * 20)).lastrowid
            c.execute("INSERT INTO judgments(participant_id,text_id,human,read,comment,quality_source,split,created_at) VALUES('synthetic-reader',?,1,1,'保留因果','issued-v1','development',?)", (tid, db.now()))
            datasets = []
            for name in ('model', 'reader'):
                premise = c.execute('INSERT INTO premises(text,source,genre) VALUES(?,?,?)', ('SEALED_' + name, 'window-unseen-' + name, 'fiction')).lastrowid
                ds = evolution.create_holdout(c, user, {'premise_ids': [premise]})['dataset']['id']
                evolution.approve_dataset(c, user, ds)
                datasets.append(ds)
            return evolution_plans.save(c, user, dict(request_key='window-evolution', name='合成演进', enabled=enabled,
                spec=dict(base_variant_id=vid, holdout_dataset_id=datasets[0], reader_dataset_id=datasets[1],
                          output_tokens=100, interval_seconds=1, schedule=WINDOW)))

    def test_evolution_real_slot_wait_crossing_21_never_sends_proposal(self):
        from novel_blind_eval import evolution_plans
        self.evolution_plan()
        self.closed_after_queue(evolution_plans.tick)
        self.assertEqual(self.seen, [])
        self.assertNotIn('uncertain', self.statuses())

    def test_evolution_sent_proposal_saves_then_later_steps_wait(self):
        from novel_blind_eval import evolution_plans, evolution_runtime
        plan = self.evolution_plan()
        self.reply(json.dumps(dict(name='合成候选', system_prompt='CANDIDATE', workflow='classic')), callback=lambda: self.at(13))
        evolution_plans.tick()
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.seen[0]['model'], 'gpt-6-astra')
        with db.read() as c:
            current = evolution_plans.get(c, plan['id'])
            cycle = evolution_plans.cycle(c, current['current_cycle'])
            _, state = evolution_runtime.load(c, cycle['evaluation_run_id'])
            self.assertTrue(state['proposed'])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM model_calls WHERE status='succeeded'").fetchone()[0], 1)
        with db.connect() as c:
            c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?', (plan['id'],))
        self.assertFalse(evolution_plans.tick())
        self.assertEqual(len(self.seen), 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--filter', action='append', default=[])
    args = parser.parse_args()
    if args.filter:
        unittest.defaultTestLoader.testNamePatterns = ['*' + value + '*' for value in args.filter]
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SendBoundary)
    with patch.object(socket.socket, 'connect', base.connect_loopback_only(socket.socket.connect)):
        result = unittest.TextTestRunner(verbosity=2, resultclass=base.Result).run(suite)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(candidate=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                  script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), tests=result.testsRun,
                  failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                  checks=result.checks, observations=base.OBSERVATIONS,
                  scope='Actual loopback HTTP model transport; real llm.chat, models.slot, governance and request guards; only schedules clock is synthetic')
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
