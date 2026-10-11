"""Fixed-candidate HTTP source classification probe; no external calls."""
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import test_public_server_inventory as fixture
from novel_blind_eval import cloud_books, db, human_ai_plans, human_ai_tasks as tasks, llm
from novel_blind_eval import public_inventory as stock


class HttpSource(fixture.PublicInventoryTest):
    def test_http_source_wait_keeps_failed_and_reports_reason(self):
        plan = self.plan()
        pid = plan['plan']['id']
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
        self.assertTrue(self.tick())
        tid = self.task()['id']
        with patch.object(llm, 'chat', side_effect=AssertionError('No model call')) as model:
            tasks.process(tid)
            with db.read() as c:
                before = [tuple(r) for r in c.execute('SELECT * FROM human_ai_tasks')]
                calls = c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0]
            with patch.object(tasks, '_thread', Mock(is_alive=lambda: True)), patch.object(cloud_books, 'read', side_effect=AssertionError('No remote source read')):
                code, view = self.client.call('GET', '/api/admin/human-ai/plans/' + pid)
                status_code, task = self.client.call('GET', '/api/human-ai/tasks/' + tid)
                list_code, listing = self.client.call('GET', '/api/admin/human-ai/plans')
            self.assertEqual((code, status_code, list_code), (200, 200, 200))
            self.assertEqual(view['service_state'], 'source_wait', view)
            self.assertEqual(view['stop_reason'], '没有新的合格公共书源，退避后再次检查')
            self.assertIsInstance(view['retry_at'], (int, float))
            self.assertEqual(task['task']['status'], 'failed')
            self.assertEqual(task['task']['error_code'], 'source_unavailable')
            self.assertEqual(view['public_inventory']['budget_wait'], 0)
            self.assertEqual(view['public_inventory']['failed'], 1)
            self.assertEqual(view['public_inventory']['available'], 0)
            self.assertEqual(next(v for v in listing['plans'] if v['plan']['id'] == pid)['service_state'], 'source_wait')
            with db.read() as c:
                self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM human_ai_tasks')], before)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], calls)
            model.assert_not_called()
            for _ in range(3):
                self.assertFalse(self.tick())
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 1)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 0)
            self.source('fresh-after-no-source')
            with patch.object(stock.time, 'time', return_value=time.time() + 61):
                self.assertTrue(self.tick())
            new_tid = self.task()['id']
            self.assertNotEqual(new_tid, tid)
            with patch.object(llm, 'chat', side_effect=[fixture.fixture.PROMPT, fixture.fixture.DRAFT]) as healthy_model:
                tasks.process(new_tid)
                self.assertEqual(healthy_model.call_count, 2)
            self.assertEqual(self.task(new_tid)['status'], 'ready')
            self.assertEqual(self.task(tid)['status'], 'failed')
            print(json.dumps(dict(candidate=subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
                                  http=[code,status_code,list_code], task_status=task['task']['status'], error_code=task['task']['error_code'],
                                  service_state=view['service_state'], stop_reason=view['stop_reason'], calls=calls,
                                  repeated_ticks=3, no_source_model_calls=0, new_source_task='ready', new_source_calls=2,
                                  limitation='Temporary SQLite and real HTTP handler; endpoint, open window, backoff clock and live-worker heartbeat are synthetic'), ensure_ascii=True))


if __name__ == '__main__':
    unittest.main(defaultTest='HttpSource.test_http_source_wait_keeps_failed_and_reports_reason', verbosity=2)
