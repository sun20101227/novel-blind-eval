"""Deterministic lock contention, later refill and global target checks.

Uses an immutable candidate archive and temporary synthetic database. The sole
observer waits inside settings after the real scheduler lock is held; neither
the lock nor admission/target logic is replaced. Original tests stay unchanged.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import review_public_stock_migration as migration

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--application', type=Path, required=True)
parser.add_argument('--candidate', required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
application = args.application.resolve()
before = migration.verify_application(application, args.candidate)
sys.path[:0] = [str(application / 'tools'), str(application / 'tests'), str(application)]
import review_public_stock as base
import test_public_server_inventory as fixture
from novel_blind_eval import credentials, db, llm, human_ai_plans as plans, public_inventory as stock


class TickLiveness(unittest.TestCase):
    storage = fixture.PublicInventoryTest.storage
    reader = fixture.PublicInventoryTest.reader
    setUp = fixture.PublicInventoryTest.setUp
    plan = fixture.PublicInventoryTest.plan

    def test_skipped_contenders_refill_on_later_tick_and_never_exceed_target(self):
        self.plan('A', target_inventory=2)
        self.plan('B', target_inventory=2)
        entered, release = threading.Event(), threading.Event()
        original_settings = plans.settings

        def observe_settings(*a, **kw):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('scheduler observation was not released')
            return original_settings(*a, **kw)

        with patch.object(llm, 'chat') as model:
            with patch.object(plans, 'settings', side_effect=observe_settings):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    leader = pool.submit(plans.tick)
                    try:
                        self.assertTrue(entered.wait(5), 'leader must hold the real scheduler lock')
                        contenders = [pool.submit(plans.tick) for _ in range(7)]
                        skipped = [item.result(timeout=2) for item in contenders]
                        self.assertEqual(skipped, [False] * 7)
                    finally:
                        release.set()
                    self.assertTrue(leader.result(timeout=5))
            with db.read() as c:
                first = [dict(r) for r in c.execute('SELECT * FROM human_ai_tasks ORDER BY id')]
                self.assertEqual(len(first), 1)
                self.assertEqual(stock.summary(c)['healthy_reserved'], 1)
            self.assertTrue(plans.tick(), 'a later uncontended tick must fill the remaining slot')
            with db.read() as c:
                filled = [dict(r) for r in c.execute('SELECT * FROM human_ai_tasks ORDER BY id')]
                self.assertEqual(len(filled), 2)
                self.assertEqual(len({r[0] for r in c.execute('SELECT plan_id FROM human_ai_plan_tasks')}), 2)
                self.assertEqual(stock.summary(c)['healthy_reserved'], 2)
                self.assertIn(first[0], filled, 'subsequent admission must preserve the first reservation')
            # Make both plans due again without waiting for wall-clock intervals.
            # Eight eligible scheduler calls still cannot create a third task.
            with db.connect() as c:
                c.execute('UPDATE human_ai_plans SET next_due=0')
                db.set_meta(c, 'human_ai_inventory_next', '0')
            with ThreadPoolExecutor(max_workers=8) as pool:
                capped = list(pool.map(lambda _: plans.tick(), range(8)))
            self.assertEqual(capped, [False] * 8)
            with db.read() as c:
                self.assertEqual([dict(r) for r in c.execute('SELECT * FROM human_ai_tasks ORDER BY id')], filled)
                self.assertEqual(stock.summary(c)['healthy_reserved'], 2)
            model.assert_not_called()
        base.observe(self, first_wave_reserved=1, skipped_contenders=7,
                     next_tick_reserved=2, further_calls=8, final_reserved=2,
                     model_calls=0, original_assertions_modified=False)


with (tempfile.TemporaryDirectory() as temporary,
      patch.object(credentials, 'path', return_value=Path(temporary) / 'credentials.json'),
      patch.object(credentials, 'model_secret', return_value='synthetic'),
      patch.object(socket.socket, 'connect', base.connect_loopback_only(socket.socket.connect))):
    result = unittest.TextTestRunner(verbosity=2, resultclass=base.Result).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(TickLiveness))
report = dict(candidate=args.candidate, application=before,
              application_after=migration.verify_application(application, args.candidate),
              tool_sha256=migration.digest(Path(__file__).read_bytes()),
              tests=result.testsRun, failures=len(result.failures), errors=len(result.errors),
              skipped=len(result.skipped), checks=result.checks, observations=base.OBSERVATIONS,
              scope='Deterministic real scheduler lock contention; synthetic local fixtures; no model transport')
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
raise SystemExit(0 if result.wasSuccessful() else 1)
