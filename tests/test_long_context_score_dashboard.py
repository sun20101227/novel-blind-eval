import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, long_context_arena


class LongContextScoreDashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(self.tmp.name) / 'arena.db')
        self.cfg.start(); self.addCleanup(self.cfg.stop)
        db.init()

    def _run(self, strategy, status='finished', retry_count=0, score=True):
        request = {'name': 'synthetic', 'source': '隐藏正文', 'turns': 2, 'strategy': strategy,
                   'task': '续写', 'model_snapshot': {'model': 'hidden-model'}}
        with db.connect() as c:
            rid = c.execute("INSERT INTO long_context_runs(name,status,request,source_digest,model_snapshot,retry_count,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                            ('synthetic', status, json.dumps(request), 'secret-hash', json.dumps(request['model_snapshot']), retry_count, db.now(), db.now())).lastrowid
            c.execute("INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,result,status,model_meta,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (rid, 0, strategy, 'hidden-context', 'hidden-compressed', 'hidden-prompt', 'hidden-response', json.dumps({'continuity_hint': True, 'repeated_80': False}), 'succeeded', '{"api_key":"must-not-return"}', db.now()))
            if score:
                long_context_arena.score(c, rid, 0, {'causality': 4, 'motivation': 3, 'foreshadowing': 5, 'timeline': 4})
        return rid

    def test_dashboard_aggregates_scores_consistency_and_recovery_without_source_data(self):
        self._run('tail')
        self._run('rolling_summary', status='finished', retry_count=1)
        with db.connect() as c:
            out = long_context_arena.dashboard(c)
        self.assertTrue(out['redacted'])
        self.assertEqual([x['strategy'] for x in out['strategies']], list(long_context_arena.ALL_STRATEGIES))
        tail = next(x for x in out['strategies'] if x['strategy'] == 'tail')
        self.assertEqual(tail['logic']['causality'], 4)
        self.assertEqual(tail['consistency']['continuity_rate'], 1)
        self.assertEqual(tail['consistency']['non_repetition_rate'], 1)
        rolling = next(x for x in out['strategies'] if x['strategy'] == 'rolling_summary')
        self.assertEqual(rolling['recovered_runs'], 1)
        self.assertEqual(rolling['recovery_rate'], 1)
        forbidden = {'source', 'source_digest', 'model_snapshot', 'prompt', 'response', 'compressed_context', 'error', 'name'}
        self.assertFalse(forbidden & set(json.dumps(out).lower().split('"')))

    def test_scores_require_completed_turn_and_integer_dimensions(self):
        rid = self._run('hierarchical', score=False)
        with db.connect() as c:
            with self.assertRaises(ValueError):
                long_context_arena.score(c, rid, 1, {'causality': 4, 'motivation': 4, 'foreshadowing': 4, 'timeline': 4})
            with self.assertRaises(ValueError):
                long_context_arena.score(c, rid, 0, {'causality': 4.5, 'motivation': 4, 'foreshadowing': 4, 'timeline': 4})


if __name__ == '__main__':
    unittest.main()
