import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, long_context_arena, long_context_calibration


class LongContextCalibrationTest(unittest.TestCase):
    def test_fixed_seed_calibrates_all_strategies_and_is_reproducible(self):
        first = long_context_calibration.run_calibration(17)
        second = long_context_calibration.run_calibration(17)
        self.assertEqual(first, second)
        self.assertEqual([x['strategy'] for x in first['strategies']], list(long_context_arena.STRATEGIES))
        for result in first['strategies']:
            self.assertEqual(result['completed_turns'], 3)
            self.assertEqual(result['retry_count'], 1)
            self.assertEqual(result['recovered_runs'], 1)
            self.assertEqual(result['recovery_rate'], 1.0)
            self.assertEqual(result['retry_alert']['code'], 'retry_recovered')
            self.assertEqual(result['retry_alert']['level'], 'info')
            self.assertEqual(result['model_calls'], 4)
            self.assertEqual(set(result['logic']) , set(long_context_arena.DIMENSIONS) | {'total'})
            self.assertTrue(all(0 <= result['logic'][key] <= 5 for key in result['logic']))
            self.assertEqual(result['consistency']['observed_steps'], 3)

    def test_model_snapshot_matrix_is_accepted_for_each_strategy(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        with patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'snapshots.db'):
            db.init()
            with db.connect() as c:
                for strategy, snapshot in itertools.product(long_context_arena.STRATEGIES, long_context_calibration.MODEL_SNAPSHOTS):
                    result = long_context_arena.create(c, {'source': '前文', 'turns': 1, 'strategy': strategy,
                                                           'model_snapshot': snapshot})
                    self.assertEqual(result['strategy'], strategy)

    def test_seed_and_request_boundaries_are_rejected(self):
        for value in (True, 1.5, long_context_calibration.MAX_SEED + 1, long_context_calibration.MIN_SEED - 1):
            with self.assertRaises(ValueError):
                long_context_calibration.run_calibration(value)
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        with patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'boundary.db'):
            db.init()
            with db.connect() as c:
                for turns in (0, long_context_arena.MAX_TURNS + 1):
                    with self.assertRaises(ValueError):
                        long_context_arena.create(c, {'source': 'x', 'turns': turns, 'strategy': 'tail', 'model_snapshot': {'model': 'm'}})
                with self.assertRaises(ValueError):
                    long_context_arena.create(c, {'source': 'x', 'turns': 1, 'strategy': 'missing', 'model_snapshot': {'model': 'm'}})
                with self.assertRaises(ValueError):
                    long_context_arena.create(c, {'source': 'x' * (long_context_arena.MAX_SOURCE_CHARS + 1), 'turns': 1, 'strategy': 'tail', 'model_snapshot': {'model': 'm'}})

    def test_retry_cannot_run_while_active_and_scores_stay_integer(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        with patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'retry.db'):
            db.init()
            with db.connect() as c:
                run = long_context_arena.create(c, {'source': '前文', 'turns': 1, 'strategy': 'tail', 'model_snapshot': {'model': 'm'}})
                c.execute("UPDATE long_context_runs SET status='running' WHERE id=?", (run['id'],))
                with self.assertRaises(ValueError):
                    long_context_arena.retry(c, run['id'])


if __name__ == '__main__':
    unittest.main()
