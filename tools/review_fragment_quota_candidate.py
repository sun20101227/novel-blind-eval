"""Fixed-archive independent backend acceptance; no production or paid services.

The parent release creates the legacy database in a separate process. The target
then runs real loopback application/model HTTP and SQL/worker boundary checks.
Neither archive is edited; original failures and per-test observations are kept.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

CANDIDATE = '1cd93fd334a03ce8a9b4de572b87398032ffe1d5'
LEGACY = '6c70783'
OBSERVATIONS = {}


def prose(size=500, offset=0):
    return ''.join(chr(0x4e00 + (i + offset) % 19000) for i in range(size))


def base_class():
    import test_writing_continuation_transport as wire
    import test_auth
    from account_fixture import reader_session
    from http.server import ThreadingHTTPServer
    from novel_blind_eval import auth, config, credentials, db, models, server
    from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks

    class Base(unittest.TestCase):
        reply = wire.ContinuationTransport.reply

        def setUp(self):
            wire.ContinuationTransport.setUp(self)
            self.enterContext(patch.object(credentials, 'path', return_value=config.DB_PATH.parent / 'secrets.json'))
            self.enterContext(patch.multiple(config, PRIVATE=False, ACCESS_TOKEN='', ADMIN_TOKEN='fixture-install',
                                             RATE_LIMIT_PER_MIN=100000, LLM_CONCURRENCY=3))
            self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
            self.addCleanup(self.http.server_close)
            self.addCleanup(self.http.shutdown)
            threading.Thread(target=self.http.serve_forever, daemon=True).start()
            self.url = f'http://127.0.0.1:{self.http.server_port}'
            self.client = self.user('admin', primary=True)
            self.profiles = {}
            with db.connect() as c:
                c.execute('UPDATE premises SET active=0')
                for model in ('A', 'B'):
                    c.execute('INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,catalog_revision) '
                              'VALUES(?,?,?,\'openai\',\'fixture\',?,1)',
                              ('audit-' + model, model, self.root + '/openai', json.dumps([model])))
                    self.profiles[model] = models.bind(c, dict(group_id='audit-' + model, model=model,
                        parameters=dict(stream=False, max_tokens=4096, temperature=None)))['id']
                db.set_meta(c, 'model_routing', json.dumps(dict.fromkeys(
                    ('generation', 'analysis', 'improvement'), self.profiles['A'])))

        def user(self, role='reader', primary=False):
            client = test_auth.Client(self.url)
            client.cookie, client.csrf, client.pid = reader_session()
            with db.connect() as c:
                c.execute('UPDATE users SET role=? WHERE participant_id=?', (role, client.pid))
                if primary:
                    uid = c.execute('SELECT id FROM users WHERE participant_id=?', (client.pid,)).fetchone()[0]
                    db.set_meta(c, 'primary_admin_identity', json.dumps([uid, client.pid]))
            return client

        def source(self, source, genre='', content=None):
            with db.connect() as c:
                n = c.execute('SELECT COUNT(*) FROM texts').fetchone()[0]
                content = content if content is not None else prose(offset=n * 501)
                pid = c.execute("INSERT INTO premises(text,source,genre,active,mode) VALUES('合成',?,?,1,'standard')",
                                (source, genre)).lastrowid
                return c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                    (pid, db.human_variant_id(c), content, content, len(content))).lastrowid

        def create(self, name, model='A', **values):
            body = dict(name=name, request_key=name, enabled=True, target_inventory=4, interval_seconds=1,
                        profile_id=self.profiles[model], extraction_profile_id=self.profiles[model])
            body.update(values)
            status, result = self.client.call('POST', '/api/admin/human-ai/plans', body)
            self.assertEqual(status, 200, result)
            return result['plan']

        def update(self, plan, **values):
            return self.client.call('PUT', '/api/admin/human-ai/plans/' + plan['id'],
                                    dict(revision=plan['revision'], **values))

        def preflight(self, plan=None, client=None, headers=None, **draft):
            if plan:
                draft.setdefault('revision', plan['revision'])
            return (client or self.client).call('POST', '/api/admin/human-ai/plans/preflight',
                dict(plan_id=plan['id'] if plan else None, draft=draft), headers)

        def tick(self):
            with db.connect() as c:
                c.execute('UPDATE human_ai_plans SET next_due=0')
                db.set_meta(c, 'human_ai_inventory_next', '0')
            return plans.tick()

        def rows(self, table):
            with db.read() as c:
                return [dict(r) for r in c.execute('SELECT * FROM ' + table + ' ORDER BY rowid')]

        def dump(self):
            with db.read() as c:
                return list(c.iterdump())

        def queued(self):
            return [r for r in self.rows('human_ai_tasks') if r['status'] == 'queued']

        def finish(self, tid, *, callback=None):
            self.reply('城市夜雨里，一位旅人听见旧友来访，于是选择开门，双方重新面对当年的约定。')
            self.reply(prose(offset=15000), callback=callback)
            tasks.process(tid)

        def observe(self, **data):
            OBSERVATIONS[self._testMethodName] = data

    return Base


def capture(path):
    from novel_blind_eval import db, human_ai_tasks as tasks
    Base = base_class()
    case = Base()
    try:
        case.setUp()
        case.source('old-ready#1', '悬疑')
        case.source('old-unknown#1', '悬疑')
        plan = case.create('old-plan', target_inventory=2)
        case.assertTrue(case.tick())
        case.finish(case.queued()[0]['id'])
        case.assertTrue(case.tick())
        tid = case.queued()[0]['id']
        case.reply('响应缺少结束标记，结果不可确认。', finish=None)
        tasks.process(tid)
        case.assertEqual([r['status'] for r in case.rows('human_ai_tasks')], ['ready', 'uncertain'])
        # Exercise a real saved-content claim, so migration includes issued rows.
        code, out = case.client.call('POST', '/api/human-ai', {'request_key': 'legacy-claim'})
        case.assertEqual(code, 200, out)
        with db.read() as c, sqlite3.connect(path) as dest:
            c.backup(dest)
        evidence = dict(plan_id=plan['id'], wire_requests=len(case.seen),
                        states=[r['status'] for r in case.rows('human_ai_tasks')],
                        calls=[r['status'] for r in case.rows('blind_calls')])
        path.with_suffix('.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
    finally:
        case.doCleanups()


def suite(legacy_path):
    from novel_blind_eval import auth, blind_protocol as blind, cloud, cloud_books, config, credentials, db
    from novel_blind_eval import models, schedules, admin_keys, user_keys, model_governance as governance
    from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks
    from novel_blind_eval import public_fragments as fragments, inventory_quotas as quotas
    Base = base_class()

    class Acceptance(Base):
        def snap(self, model='A'):
            with db.read() as c:
                return models.select_snapshot(c, self.profiles[model])

        def select(self, key, genre=None):
            return blind.select_case('server', key, self.snap(), extraction_snapshot=self.snap(), source_genre=genre)

        def external(self, content, start, end, *, book='external.txt', chapter='0', file_id='raw'):
            normalized = fragments.normalize(content)
            raw = normalized[start:end]
            text = raw.strip()
            start += len(raw) - len(raw.lstrip())
            return dict(content=text, file_id=file_id, name=book, source_hash=fragments.sha(content),
                item=dict(id=file_id, name=book, size=len(content.encode()), appProperties=dict(kind='raw')),
                fragment_identity=fragments.identity(book, chapter, content, start, text))

        def choose(self, key, sample):
            with db.write(), db.connect() as c:
                return blind.choose(c, 'server', key, self.snap(), external=sample)

        def test_fragments_actual_selection_concurrent_alias_and_coordinates(self):
            body = ' \r\n' + prose(2490) + '\r\n😀' + prose(2490, 6000) + ' \r'
            self.source('same#1', ' ＡＢＣ ', body)
            self.source('alias#99', 'abc', body)
            self.source('same#2', 'abc', prose(offset=12000))
            def work(n):
                try:
                    return self.select('parallel-' + str(n), 'abc')
                except auth.AuthError as exc:
                    self.assertEqual(exc.status, 409)
            with ThreadPoolExecutor(8) as pool:
                results = [r for r in pool.map(work, range(12)) if r]
            self.assertEqual(len(results), 4)
            rows = self.rows('human_ai_public_fragments')
            self.assertEqual(len(rows), 4)
            self.assertEqual(len({r['fragment_hash'] for r in rows}), 4)
            normalized = fragments.normalize(body)
            for row in rows:
                case = next(c for c in results if c['id'] == row['case_id'])
                if row['unit_hash'] == fragments.sha(normalized):
                    self.assertEqual(normalized[row['start']:row['end']], case['fragment'])
                self.assertEqual(row['genre'], 'abc')
            for a in rows:
                for b in rows:
                    if a['case_id'] != b['case_id'] and a['unit_hash'] == b['unit_hash']:
                        self.assertTrue(a['end'] <= b['start'] or b['end'] <= a['start'])
            self.assertEqual(self.seen, [])
            self.observe(cases=len(rows), wire_requests=0)

        def test_overlap_containment_adjacency_version_and_transaction_rollback(self):
            body = prose(4000)
            first = self.choose('first', self.external(body, 0, 1000))
            for start, end in [(0, 1000), (200, 500), (0, 1500), (900, 1400)]:
                with self.subTest(start=start, end=end), self.assertRaises(auth.AuthError):
                    self.choose(f'overlap-{start}-{end}', self.external(body, start, end))
            self.choose('adjacent', self.external(body, 1000, 1500))
            with self.assertRaises(auth.AuthError):
                self.choose('version', self.external(body + '新版', 2000, 2500))
            with self.assertRaises(auth.AuthError):
                self.choose('alias', self.external(body, 0, 1000, book='alias.txt', chapter='other', file_id='new-id'))
            self.assertEqual(self.choose('first', self.external(body, 2500, 3000))['id'], first['id'])
            with db.connect() as c:
                c.execute("CREATE TRIGGER audit_abort BEFORE INSERT ON blind_cases BEGIN SELECT RAISE(ABORT,'audit rollback'); END")
            before = self.dump()
            with self.assertRaises(sqlite3.IntegrityError):
                self.choose('rollback', self.external(body, 2500, 3000))
            self.assertEqual(self.dump(), before)

        def test_actual_drive_chapter_parser_provides_distinct_reserved_cells(self):
            raw = ('第一章 雨\n' + prose(4300) + '\n第二章 风\n' + prose(600, 7000)).encode()
            item = dict(id='fake-book', name='同书.txt', size=len(raw), appProperties=dict(kind='raw', genre=' 悬疑 '))
            client = Mock()
            client.books_page.return_value = dict(files=[item])
            fake = Mock(client=client)
            with patch.object(cloud, 'store', fake), patch.object(cloud_books, 'read', return_value=(item['name'], raw)):
                for n in range(4):
                    def eligible(sample):
                        with db.read() as c:
                            return fragments.available(c, sample['fragment_identity'], 'drive:fake-book', sample['source_hash'])
                    sample = cloud_books.random_shared_fragment(n, eligible=eligible)
                    self.choose('drive-' + str(n), sample)
            rows = self.rows('human_ai_public_fragments')
            self.assertEqual(len(rows), 4)
            self.assertEqual(len({r['book_key'] for r in rows}), 1)
            self.assertEqual(len({r['chapter_key'] for r in rows}), 2)
            self.assertEqual(self.seen, [])

        def test_holdout_other_chapter_and_send_time_revocation(self):
            self.source('held#1', 'x')
            with db.connect() as c:
                c.execute("INSERT INTO book_usage VALUES('held','holdout',?)", (db.now(),))
            with self.assertRaises(auth.AuthError):
                self.select('blocked')
            self.source('live#2', 'x')
            self.create('late-isolation', target_inventory=1, quotas=[dict(genre='x', target=1)])
            self.tick()
            tid = self.queued()[0]['id']
            def revoke():
                with db.connect() as c:
                    c.execute("INSERT INTO book_usage VALUES('live','holdout',?)", (db.now(),))
            self.reply('旅人因雨归家，认出等待已久的朋友，决定面对旧日的误会。', callback=revoke)
            tasks.process(tid)
            self.assertEqual(len(self.seen), 1)
            self.assertEqual(self.rows('blind_outputs'), [])
            self.observe(wire_requests=1, state=self.rows('human_ai_tasks')[0]['status'])

        def test_model_identity_full_snapshot_and_secret_rotation(self):
            snap = self.snap()
            key = quotas.model_key(snap)
            for field, value in [('group_id', 'another'), ('profile_id', 'another'), ('revision', 99),
                                 ('endpoint_revision', 99), ('protocol', 'responses'), ('model', 'another')]:
                with self.subTest(field=field):
                    self.assertNotEqual(quotas.model_key(dict(snap, **{field: value})), key)
            for field, value in [('temperature', .9), ('max_tokens', 123), ('reasoning', 'high')]:
                self.assertNotEqual(quotas.model_key(dict(snap, parameters={**snap['parameters'], field:value})), key)
            self.assertEqual(quotas.model_key(dict(snap, key='SECRET-ONE', credential_revision=123)), key)
            self.assertEqual(quotas.model_key(dict(snap, key='SECRET-TWO', credential_revision=456)), key)
            self.create('identity', quotas=[dict(genre='x', target=1)])
            with db.connect() as c:
                c.execute("UPDATE model_groups SET secret_ref='rotated',revision=revision+1 WHERE id='audit-A'")
            with self.assertRaises(ValueError):
                self.snap()  # New credentials require a successful catalog refresh.
            with db.connect() as c:
                c.execute("UPDATE model_groups SET catalog_revision=revision WHERE id='audit-A'")
            self.assertEqual(quotas.model_key(self.snap()), key)
            with db.read() as c:
                view = quotas.summary(c)
            output = json.dumps(view)
            for forbidden in ('base_url', 'secret_ref', 'parameters', 'SECRET-', self.root):
                self.assertNotIn(forbidden, output)
            for url in ('https://proxy.test/?token=SECRET', 'https://u:p@proxy.test', 'https://proxy.test/SECRET'):
                self.assertEqual(quotas.model_key(dict(model='same', base_url=url)), quotas.UNKNOWN_MODEL)
            self.assertNotEqual(quotas.model_key(dict(model='same',base_url='https://one.test/v1')),
                                quotas.model_key(dict(model='same',base_url='https://two.test/v1')))

        def test_http_global_max_normalization_and_validation_boundaries(self):
            a = self.create('same', quotas=[dict(genre=' ＡＢＣ ', target=2)])
            self.create('same-copy', quotas=[dict(genre='abc', target=3)])
            with db.read() as c:
                view = quotas.summary(c)
            self.assertEqual(view['summary']['target'], 4)
            self.assertEqual([(g['genre'],g['target']) for g in view['groups']], [('abc',3)])
            for rows in ([dict(genre='x',target=True)], [dict(genre='x',target=0)],
                         [dict(genre='x',target=1001)], [dict(genre='*',target=1)],
                         [dict(genre='Ａ',target=1),dict(genre='a',target=1)],
                         [dict(genre=str(n),target=1) for n in range(17)]):
                with self.subTest(rows=rows):
                    code, result = self.preflight(a, quotas=rows)
                    self.assertEqual(code, 200, result)
                    self.assertFalse(result['can_save'])
                    self.assertIn(self.update(a, quotas=rows)[0], (400,409))
            self.assertEqual(self.seen, [])

        def test_two_preflights_then_atomic_http_enable_and_stale_revision(self):
            a = self.create('A-off', enabled=False, target_inventory=1, quotas=[dict(genre='x',target=1)])
            b = self.create('B-off', 'B', enabled=False, target_inventory=1, quotas=[dict(genre='x',target=1)])
            for plan in (a,b):
                self.assertTrue(self.preflight(plan, enabled=True)[1]['can_save'])
            barrier = threading.Barrier(2)
            def enable(plan):
                barrier.wait(5)
                return self.update(plan, enabled=True)
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(enable,(a,b)))
            self.assertEqual(sorted(r[0] for r in results), [200,409], results)
            winner = (a,b)[next(i for i,r in enumerate(results) if r[0] == 200)]
            self.assertFalse(self.preflight(winner, name='stale')[1]['can_save'])
            self.assertEqual(self.update(winner,name='stale')[0],409)
            self.observe(statuses=[r[0] for r in results], wire_requests=len(self.seen))

        def test_two_models_real_http_complete_fairly_and_stop_at_total(self):
            for n in range(4):
                self.source(f'book-{n}#1','x' if n<2 else 'y')
            self.create('legacy-unclassified')
            self.create('A-two',quotas=[dict(genre='x',target=2)])
            self.create('B-two','B',quotas=[dict(genre='y',target=2)])
            for _ in range(8):
                self.tick()
                for row in self.queued():
                    self.finish(row['id'])
            rows=self.rows('human_ai_tasks')
            self.assertEqual(len(rows),4)
            self.assertEqual([r['status'] for r in rows],['ready']*4)
            self.assertEqual({m:sum(r['model']==m for r in self.seen) for m in ('A','B')},{'A':4,'B':4})
            with db.read() as c:
                view=quotas.summary(c)
                self.assertEqual(governance.totals(c,db.now()[:10])['calls'],8)
            self.assertEqual(view['summary']['deficit'],0)
            self.assertEqual([g['prepared'] for g in view['groups']],[2,2])
            self.observe(models=[r['model'] for r in self.seen], summary=view['summary'])

        def test_missing_group_and_plan_budget_do_not_starve_healthy_group(self):
            self.source('source-A#1','limited')
            self.source('source-B#1','good')
            self.create('A-partial',daily_calls=1,quotas=[dict(genre='missing',target=1),dict(genre='limited',target=1)])
            self.create('B-good','B',quotas=[dict(genre='good',target=1)])
            for _ in range(10):
                self.tick()
                for row in self.queued():
                    # Per-model response routing avoids a leftover B response
                    # becoming A's extraction when A hits its one-call budget.
                    self.replies.clear()
                    self.finish(row['id'])
            with db.read() as c:
                view=quotas.summary(c)
            self.assertEqual(next(g for g in view['groups'] if g['genre']=='good')['prepared'],1)
            self.assertEqual(sum(r['model']=='A' for r in self.seen),1)
            self.assertEqual(sum(r['model']=='B' for r in self.seen),2)
            self.assertLessEqual(len(self.rows('human_ai_tasks')),3)
            self.observe(states=[r['status'] for r in self.rows('human_ai_tasks')],models=[r['model'] for r in self.seen])

        def test_site_single_call_budget_is_atomic_across_real_workers(self):
            self.source('budget-A#1','x'); self.source('budget-B#1','y')
            self.create('A','A',target_inventory=2,quotas=[dict(genre='x',target=1)])
            self.create('B','B',target_inventory=2,quotas=[dict(genre='y',target=1)])
            self.tick();self.tick()
            with db.connect() as c:
                governance.configure(c,dict(daily_calls=1))
            self.reply('旅人决定回乡，与老朋友重逢，面对没有完成的承诺。')
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(tasks.process,[r['id'] for r in self.queued()]))
            self.assertEqual(len(self.seen),1)
            with db.read() as c:
                self.assertEqual(governance.totals(c,db.now()[:10])['calls'],1)
            self.assertEqual(self.rows('blind_outputs'),[])
            self.observe(wire_requests=1,states=[r['status'] for r in self.rows('human_ai_tasks')])

        def test_emergency_disable_during_sent_final_preserves_result(self):
            self.source('sent#1','x')
            plan=self.create('inflight',target_inventory=1,quotas=[dict(genre='x',target=1)])
            self.tick(); tid=self.queued()[0]['id']
            codes=[]
            self.finish(tid,callback=lambda:codes.append(self.update(plan,enabled=False)[0]))
            self.assertEqual(codes,[200])
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'ready')
            self.assertEqual(len(self.rows('blind_outputs')),1)
            self.assertEqual(len(self.seen),2)
            self.assertFalse(self.tick())

        def test_quota_shrink_while_actually_waiting_slot_blocks_new_send(self):
            self.source('slot#1','x')
            self.source('slot-B#1','y')
            cap=self.create('high-cap',target_inventory=4)
            self.create('A','A',target_inventory=2,quotas=[dict(genre='x',target=2)])
            self.create('B','B',target_inventory=2,quotas=[dict(genre='y',target=2)])
            self.tick();tid=self.queued()[0]['id']
            with patch.object(config,'LLM_CONCURRENCY',1):
                with models.slot():
                    thread=threading.Thread(target=tasks.process,args=(tid,));thread.start()
                    self.addCleanup(lambda:thread.join(5))
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline:
                        with models._slots:
                            waiting=bool(models._waiting)
                        if waiting:break
                        time.sleep(.01)
                    self.assertTrue(waiting,'must observe an actual queued model slot')
                    self.assertEqual(self.update(cap,enabled=False)[0],200)
                thread.join(5)
                self.assertFalse(thread.is_alive())
            self.assertEqual(self.seen,[])
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'budget_wait')

        def test_preflight_http_permissions_use_real_admin_key_and_sessions(self):
            plan=self.create('permissions')
            secondary=self.user('admin');reader=self.user()
            for client,expected in [(secondary,403),(reader,403)]:
                self.assertEqual(self.preflight(plan,client=client)[0],expected)
            self.assertEqual(secondary.call('GET','/api/admin/human-ai/plans/capabilities')[0],200)
            self.assertEqual(reader.call('GET','/api/admin/human-ai/plans/capabilities')[0],403)
            for headers in ({'X-CSRF-Token':''},{'Origin':'https://evil.invalid'},
                            {'Cookie':'','X-Admin-Token':'fixture-install'}, {'Cookie':''}):
                self.assertIn(self.preflight(plan,headers=headers)[0],(401,403))
            key=admin_keys.regenerate()['key']
            self.assertEqual(self.preflight(plan,headers={'Cookie':'','X-CSRF-Token':'','X-API-Key':key})[0],200)
            admin_keys.revoke()
            self.assertEqual(self.preflight(plan,headers={'Cookie':'','X-API-Key':key})[0],401)
            with db.connect() as c:
                uid=c.execute('SELECT id FROM users WHERE participant_id=?',(self.client.pid,)).fetchone()[0]
                c.execute('UPDATE sessions SET expires=0 WHERE user_id=?',(uid,))
            self.assertEqual(self.preflight(plan)[0],401)
            self.assertEqual(self.seen,[])

        def test_preflight_all_tables_read_only_and_unknown_values(self):
            self.source('metadata-only#1','x')
            plan=self.create('readonly',quotas=[dict(genre='x',target=2)])
            before=self.dump()
            with patch.object(cloud_books,'read',side_effect=AssertionError('download forbidden')), \
                 patch.object(cloud_books,'random_shared_fragment',side_effect=AssertionError('scan forbidden')):
                for _ in range(3):
                    code,out=self.preflight(plan)
                    self.assertEqual(code,200,out)
                    self.assertTrue(out['can_save']);self.assertFalse(out['can_run'])
                    self.assertIsNone(out['cost']);self.assertIsNone(out['sources']['available'])
                    self.assertEqual(out['calls'],dict(min=8,max=16,basis='new_items_only',conditional=True))
                with patch.object(credentials,'model_secret',side_effect=AssertionError('capabilities must not read keys')):
                    self.assertEqual(self.client.call('GET','/api/admin/human-ai/plans/capabilities')[0],200)
            self.assertEqual(self.dump(),before)
            self.assertEqual(self.seen,[])

        def test_preflight_window_budget_and_unavailable_model_are_saveable(self):
            window=dict(utc_offset=480,weekdays=[0],start='22:00',end='02:00')
            plan=self.create('clock',schedule=window,quotas=[dict(genre='x',target=1)])
            now=datetime(2026,10,19,15,tzinfo=timezone.utc)  # Monday 23:00 UTC+08
            class Frozen(datetime):
                @classmethod
                def now(cls,tz=None):return now.astimezone(tz) if tz else now.replace(tzinfo=None)
            with db.connect() as c:
                governance.configure(c,dict(paused=True))
                c.execute("UPDATE model_groups SET enabled=0 WHERE id='audit-A'")
                c.execute('UPDATE sessions SET expires=?',(now.timestamp()+3600,))
            with patch.object(schedules,'datetime',Frozen), patch('novel_blind_eval.inventory_preflight.time.time',return_value=now.timestamp()):
                code,out=self.preflight(plan,name='still saveable')
            self.assertEqual(code,200,out)
            self.assertTrue(out['can_save']);self.assertFalse(out['can_run'])
            self.assertEqual(out['next_run']['utc_offset'],480)
            self.assertEqual(out['next_run']['epoch'],now.timestamp())
            self.assertEqual(datetime.fromisoformat(out['next_run']['window_end']),datetime(2026,10,19,18,tzinfo=timezone.utc))
            self.assertIn('budget_wait',{i['code'] for i in out['issues']})
            self.assertIn('model_unavailable',{i['code'] for i in out['issues']})
            self.assertEqual(self.update(plan,name='still saveable')[0],200)

        def test_different_plan_caps_use_global_max_and_fill_late_group(self):
            for n in range(2):self.source(f'early-A-{n}#1','x')
            for n in range(2):self.source(f'late-B-{n}#1','y')
            self.create('A-high',target_inventory=4,quotas=[dict(genre='x',target=2)])
            for _ in range(2):
                self.assertTrue(self.tick())
                self.finish(self.queued()[0]['id'])
            self.create('B-lower','B',target_inventory=2,quotas=[dict(genre='y',target=2)])
            for _ in range(6):
                self.tick()
                for row in self.queued():self.finish(row['id'])
            with db.read() as c:view=quotas.summary(c)
            self.observe(summary=view['summary'],groups=view['groups'],models=[r['model'] for r in self.seen])
            self.assertEqual(view['summary']['target'],4)
            self.assertEqual(view['summary']['prepared'],4,'lower-cap plan must fill its group under the shared max target')
            self.assertEqual(sum(r['model']=='B' for r in self.seen),4)

        def test_disabling_last_quota_still_blocks_over_target_unclassified_task(self):
            self.source('ready-cap#1','x');self.source('pending-plain#1','y')
            plain=self.create('plain','B',target_inventory=1)
            cap=self.create('last-quota',target_inventory=2,quotas=[dict(genre='x',target=1)])
            # Admit the unclassified plan first; this is legal spare capacity.
            with db.connect() as c:
                c.execute('UPDATE human_ai_plans SET last_served=10 WHERE id=?',(cap['id'],))
            self.assertTrue(self.tick());self.assertTrue(self.tick())
            links={r['plan_id']:r['task_id'] for r in self.rows('human_ai_plan_tasks')}
            self.finish(links[cap['id']])
            self.assertEqual(self.update(cap,enabled=False)[0],200)
            before=len(self.seen)
            self.finish(links[plain['id']])
            with db.read() as c:view=quotas.summary(c)
            self.observe(wire_before=before,wire_after=len(self.seen),summary=view['summary'],
                         states=[r['status'] for r in self.rows('human_ai_tasks')])
            self.assertEqual(len(self.seen),before,'removing the last quota must not disable the reduced total-cap guard')
            self.assertEqual(len(self.rows('blind_outputs')),1)

        def test_repeated_readers_claim_same_inventory_without_extra_generation(self):
            for n in range(3):self.source(f'reliable-{n}#1','x')
            plan=self.create('multi-round',target_inventory=3,quotas=[dict(genre='x',target=3)])
            for _ in range(3):
                self.assertTrue(self.tick())
                self.finish(self.queued()[0]['id'])
            readers=[self.user(),self.user()]
            before=len(self.seen)
            for n in range(3):
                pairs=[]
                for reader in readers:
                    request=dict(request_key='claim-'+str(n))
                    code,result=reader.call('POST','/api/human-ai',request)
                    self.assertEqual(code,200,result)
                    pairs.append({result['battle'][side]['id'] for side in ('a','b')})
                    self.assertEqual(reader.call('POST','/api/human-ai',request),(code,result))
                self.assertEqual(pairs[0],pairs[1])
                self.assertFalse(self.tick())
            self.assertEqual(len(self.seen),before)
            with db.read() as c:
                view=quotas.summary(c)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues').fetchone()[0],6)
                self.assertEqual(view['summary']['prepared'],3)
            self.observe(prepared=3,reader_issues=6,wire_requests=before)

        def test_slow_final_unknown_and_budget_resume_preserve_checkpoints(self):
            self.source('slow-first#1','x');self.source('unknown-next#1','x')
            plan=self.create('resume',target_inventory=2,daily_calls=1,quotas=[dict(genre='x',target=2)])
            self.tick();tid=self.queued()[0]['id']
            self.reply('旅人回到旧屋，听见有人呼唤他，决定完成失约多年的约定。')
            tasks.process(tid)
            self.assertEqual(len(self.seen),1)
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'budget_wait')
            db.init()
            code,view=self.update(plan,daily_calls=10)
            self.assertEqual(code,200,view)
            # Use the existing explicit administrator retry; preserve the task identity.
            path='/api/admin/human-ai/plans/'+plan['id']+'/tasks/'+tid+'/retry'
            self.assertEqual(self.client.call('POST',path,{})[0],200)
            entered,release=threading.Event(),threading.Event()
            def hold_response():
                entered.set()
                if not release.wait(5):raise TimeoutError('fixture timeout')
            self.reply(prose(offset=15000),callback=hold_response)
            thread=threading.Thread(target=tasks.process,args=(tid,));thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.rows('blind_outputs'),[])
                started=time.monotonic()
                status,progress=self.client.call('GET','/api/admin/human-ai/plans/'+plan['id'])
                self.assertEqual(status,200,progress)
                self.assertEqual(progress['quota_summary']['summary']['reserved'],1)
                self.assertEqual(progress['quota_summary']['summary']['prepared'],0)
                latency=time.monotonic()-started
            finally:
                release.set();thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'ready')
            self.assertEqual(len(self.seen),2,'confirmed extraction must not be resent after budget pause')
            self.assertTrue(self.tick());unknown=self.queued()[0]['id']
            self.reply('无结束标志的响应',finish=None)
            tasks.process(unknown)
            frozen={t:self.rows(t) for t in ('blind_cases','blind_calls','site_model_calls','blind_outputs')}
            db.init();tasks.process(unknown)
            for _ in range(10):self.tick()
            self.assertEqual(frozen,{t:self.rows(t) for t in frozen})
            self.assertEqual(len(self.seen),3)
            self.observe(wire_requests=3,status_http_seconds=round(latency,3),
                         states=[r['status'] for r in self.rows('human_ai_tasks')])

        def test_raising_budget_same_day_automatically_resumes_confirmed_step(self):
            self.source('auto-budget#1','x')
            plan=self.create('auto-budget',target_inventory=1,daily_calls=1,quotas=[dict(genre='x',target=1)])
            self.tick();tid=self.queued()[0]['id']
            self.reply('旅人回乡，决定履行曾对朋友许下的约定。')
            tasks.process(tid)
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'budget_wait')
            self.assertEqual(self.update(plan,daily_calls=10)[0],200)
            self.reply(prose(offset=15000))
            for _ in range(8):
                self.tick()
                for row in self.queued():tasks.process(row['id'])
            self.observe(wire_requests=len(self.seen),task=self.rows('human_ai_tasks')[0]['status'],
                         call_statuses=[r['status'] for r in self.rows('blind_calls')])
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'ready',
                             'same-day budget increase must resume automatically without manual task retry')
            self.assertEqual(len(self.seen),2)

        def test_window_pause_then_next_window_reuses_extraction(self):
            self.source('window#1','x')
            clock={'now':datetime(2026,10,19,15,tzinfo=timezone.utc)}
            class Frozen(datetime):
                @classmethod
                def now(cls,tz=None):
                    now=clock['now']
                    return now.astimezone(tz) if tz else now.replace(tzinfo=None)
            plan=self.create('window',target_inventory=1,quotas=[dict(genre='x',target=1)],
                schedule=dict(utc_offset=480,weekdays=[0],start='22:00',end='02:00'))
            with patch.object(schedules,'datetime',Frozen):
                self.assertTrue(self.tick());tid=self.queued()[0]['id']
                self.reply('旅人冒雨回到旧屋，决定与朋友重新开始。',
                           callback=lambda:clock.update(now=datetime(2026,10,19,19,tzinfo=timezone.utc)))
                tasks.process(tid)
                self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'budget_wait')
                self.assertEqual(len(self.seen),1)
                db.init()
                self.assertFalse(self.tick())
                clock['now']=datetime(2026,10,26,15,tzinfo=timezone.utc)
                self.assertTrue(self.tick())
                self.reply(prose(offset=15000));tasks.process(tid)
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'ready')
            self.assertEqual(len(self.seen),2)
            self.observe(clock_only_simulation=True,wire_requests=2)

        def test_explicit_model_failure_and_manual_retry_preserve_case_and_counts(self):
            self.source('explicit-failure#1','x')
            plan=self.create('failure',target_inventory=1,quotas=[dict(genre='x',target=1)])
            self.tick();tid=self.queued()[0]['id']
            tasks.process(tid)  # The loopback server returns a definite HTTP 400.
            old=self.rows('human_ai_tasks')[0]
            self.assertEqual(old['status'],'failed')
            self.assertEqual(len(self.seen),1)
            for _ in range(8):self.tick()
            self.assertEqual(len(self.rows('human_ai_tasks')),1)
            self.assertEqual(len(self.seen),1)
            path='/api/admin/human-ai/plans/'+plan['id']+'/tasks/'+tid+'/retry'
            self.assertEqual(self.client.call('POST',path,{})[0],200)
            self.finish(tid)
            self.assertEqual(self.rows('human_ai_tasks')[0]['case_id'],old['case_id'])
            self.assertEqual(self.rows('human_ai_tasks')[0]['status'],'ready')
            self.assertEqual(len(self.rows('blind_outputs')),1)
            self.assertEqual(len(self.rows('blind_cases')),1)
            self.assertEqual(len(self.seen),3)

        def test_drive_preflight_has_zero_upload_download_and_offline_is_not_success(self):
            import test_cloud
            fx=test_cloud.CloudTest();fx.setUp();self.addCleanup(fx.doCleanups)
            fx.attach()
            key=admin_keys.regenerate()['key']
            headers={'Cookie':'','X-CSRF-Token':'','X-API-Key':key}
            version=fx.remote.version
            before=fx.remote.data
            files={k:v.copy() for k,v in fx.remote.files.items()}
            with patch.object(cloud_books,'read',side_effect=AssertionError('No Drive download')), \
                 patch.object(cloud_books,'random_shared_fragment',side_effect=AssertionError('No scan')):
                for _ in range(3):
                    code,result=self.preflight(headers=headers,enabled=False)
                    self.assertEqual(code,200,result)
                    self.assertTrue(result['can_save'])
                    self.assertIsNone(result['sources']['available'])
                    self.assertIsNone(result['cost'])
                self.assertEqual(fx.remote.version,version)
                self.assertEqual(fx.remote.data,before)
                self.assertEqual(fx.remote.files,files)
                fx.store.error='synthetic outage'
                self.assertEqual(self.preflight(headers=headers,enabled=False)[0],503)
                self.assertEqual(fx.remote.data,before)
            fx.assert_no_business_files()
            self.assertEqual(self.seen,[])

        def test_real_legacy_database_migration_rows_and_unknown_not_replayed(self):
            copied=config.DB_PATH.parent/'actual-old.db'
            shutil.copyfile(legacy_path,copied)
            with patch.object(config,'DB_PATH',copied):
                with db.read() as c:
                    tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                    frozen={t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY rowid')] for t in tables}
                db.init();db.init()
                for name,rows in frozen.items():
                    self.assertEqual(self.rows(name),rows,name)
                legacy_plan=next(r for r in self.rows('human_ai_plans') if r['name']=='old-plan')
                with db.read() as c:
                    self.assertEqual(plans.settings(c,legacy_plan['id'])['quotas'],[])
                    self.assertEqual(fragments.metadata(c)['legacy_book_lock'],2)
                    for old in c.execute('SELECT * FROM blind_cases'):
                        sample=fragments.identity(old['source_ref'],'another chapter',prose(5000),3000,prose(500,3000))
                        self.assertFalse(fragments.available(c,sample,999999,'different'))
                unknown=next(r for r in self.rows('human_ai_tasks') if r['status']=='uncertain')
                tasks.process(unknown['id'])
                for name in ('blind_cases','blind_calls','site_model_calls','human_ai_tasks','blind_outputs','issues'):
                    self.assertEqual(self.rows(name),frozen[name],name)
                with db.connect() as c:
                    value=plans.save(c,dict(revision=legacy_plan['revision'],name='renamed'),legacy_plan['id'],require_revision=True)['plan']
                original=json.loads(legacy_plan['spec'])
                self.assertEqual(value['model_snapshot'],original['model_snapshot'])
                self.assertEqual(value['extraction_snapshot'],original['extraction_snapshot'])
                self.assertEqual(self.seen,[])
                self.observe(old_tables=len(tables),legacy_book_lock=2,unknown_id_preserved=True,wire_requests=0)

    return unittest.defaultTestLoader.loadTestsFromTestCase(Acceptance)


def hashes(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def archive(repo, ref, root):
    sha=subprocess.check_output(['git','rev-parse',ref+'^{commit}'],cwd=repo,text=True).strip()
    destination=root.with_suffix('.zip')
    with destination.open('wb') as out:
        subprocess.run(['git','archive','--format=zip',sha],cwd=repo,stdout=out,check=True)
    with zipfile.ZipFile(destination) as zipped:
        for entry in zipped.infolist():
            if not (root/entry.filename).resolve().is_relative_to(root.resolve()):
                raise RuntimeError('Unsafe archive path')
        zipped.extractall(root)
    return sha


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref',default=CANDIDATE)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--tree',type=Path)
    parser.add_argument('--capture',type=Path)
    parser.add_argument('--legacy-db',type=Path)
    parser.add_argument('--tests',default='')
    args=parser.parse_args()
    args.output=args.output.resolve()
    if args.tree:
        sys.dont_write_bytecode=True
        sys.path[:0]=[str(args.tree),str(args.tree/'tests')]
        connect=socket.socket.connect
        dns=socket.getaddrinfo
        def loopback(sock,address):
            if not isinstance(address,tuple) or address[0] not in ('127.0.0.1','::1'):
                raise AssertionError('Only loopback network permitted')
            return connect(sock,address)
        def local_dns(host,*values,**kw):
            if host not in ('127.0.0.1','::1'):raise AssertionError('External DNS forbidden')
            return dns(host,*values,**kw)
        with patch.object(socket.socket,'connect',loopback),patch.object(socket,'getaddrinfo',local_dns), \
             patch.object(socket.socket,'connect_ex',side_effect=AssertionError('connect_ex forbidden')):
            if args.capture:
                capture(args.capture)
                return 0
            started=time.monotonic()
            selected=suite(args.legacy_db)
            if args.tests:
                selected=unittest.TestSuite(t for t in selected if t._testMethodName in args.tests.split(','))
            ids=[t.id() for t in selected]
            result=unittest.TextTestRunner(verbosity=2).run(selected)
            report=dict(tests=result.testsRun,ids=ids,passed=result.wasSuccessful(),
                        failures=[dict(test=t.id(),trace=trace) for t,trace in result.failures],
                        errors=[dict(test=t.id(),trace=trace) for t,trace in result.errors],
                        observations=OBSERVATIONS,seconds=round(time.monotonic()-started,3))
            args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            return 0 if result.wasSuccessful() else 1
    repo=Path(__file__).resolve().parents[1]
    args.output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fragment-quota-independent-') as temp:
        temp=Path(temp)
        old=temp/'old';new=temp/'candidate'
        old_sha=archive(repo,LEGACY,old);new_sha=archive(repo,args.ref,new)
        before={str(p):hashes(p) for p in (old,new)}
        env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',STORAGE_BACKEND='local',
                 DATA_DIR=str(temp/'data'),SECRETS_FILE=str(temp/'secrets.json'),PYTHONPATH='')
        common=[sys.executable,'-X','utf8','-B',str(Path(__file__).resolve())]
        legacy_db=temp/'legacy.db'
        with (args.output/'legacy-capture.txt').open('w',encoding='utf-8') as log:
            old_result=subprocess.run(common+['--tree',str(old),'--capture',str(legacy_db),'--output',str(args.output/'unused.json')],
                                      stdout=log,stderr=subprocess.STDOUT,env=env,cwd=temp)
        if old_result.returncode:
            print('Legacy capture failed; see legacy-capture.txt')
            return old_result.returncode
        with (args.output/'independent.txt').open('w',encoding='utf-8') as log:
            final=subprocess.run(common+['--tree',str(new),'--legacy-db',str(legacy_db),'--output',str(args.output/'independent.json'),
                                         '--tests',args.tests],stdout=log,stderr=subprocess.STDOUT,env=env,cwd=temp)
        manifest=dict(candidate=new_sha,legacy=old_sha,legacy_capture=json.loads(legacy_db.with_suffix('.json').read_text()),
                      original_archives_unchanged=all(before[str(p)]==hashes(p) for p in (old,new)),
                      candidate_files=len(before[str(new)]),returncode=final.returncode,
                      tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      scope='Independent backend only; real loopback model/application HTTP, no external services',
                      production_writes=0,real_google_requests=0,paid_model_requests=0)
        (args.output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(manifest,ensure_ascii=False,indent=2))
        print((args.output/'independent.txt').read_text(encoding='utf-8'))
        return final.returncode if manifest['original_archives_unchanged'] else 2


if __name__=='__main__':
    raise SystemExit(main())
