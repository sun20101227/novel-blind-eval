"""Read-only review probes: isolated database and mocked models, no source patches."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import threading
import unittest
from collections import defaultdict
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__, add_help=False)
parser.add_argument('--checkout', type=Path, required=True, help='Read-only candidate checkout or git archive directory')
options, test_args = parser.parse_known_args()
ROOT = options.checkout.resolve()
if not (ROOT / 'novel_blind_eval/evolution_worker.py').is_file():
    parser.error('checkout must contain the continuous evolution implementation (49dbdaa or its successor)')
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import test_auth
import test_continuous_evolution as fixture
import test_evolution_feedback as feedback_fixture
from novel_blind_eval import auth, config, db, evolution, evolution_feedback, evolution_worker as worker, llm, server


class SafetyProbes(unittest.TestCase):
    setUp = fixture.ContinuousEvolution.setUp
    feedback = fixture.ContinuousEvolution.feedback
    reply = fixture.ContinuousEvolution.reply
    last = fixture.ContinuousEvolution.last

    def release(self):
        with patch.object(llm, 'chat', side_effect=self.reply):
            worker.tick()
        row, _ = self.last()
        with db.connect() as c:
            evolution.approve(c, self.user, row['candidate_id'])
            return evolution.publish(c, self.user, row['candidate_id'])['release']

    def test_unrevoked_release_still_generates_and_queued_evolution_runs(self):
        release = self.release()
        with db.read() as c:
            variant = db.row(c.execute('SELECT * FROM variants WHERE id=?', (release['variant_id'],)).fetchone())
            self.assertGreater(llm.generation_plan(c, release['variant_id'], [self.dev])['total'], 0)
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            _, output, _ = llm.generate(variant, {'text': '正常写法生成对照', 'target_chars': 100})
            self.assertTrue(output)
            self.assertGreater(calls.call_count, 0)
        with db.connect() as c:
            self.feedback(c, 'reader2')
            worker.configure(c, self.user, {'base_variant_id': release['variant_id']})
            db.set_meta(c, 'evolution_loop_state', '{}')
            rid = worker.enqueue(c)
            self.assertIsNotNone(rid)
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.tick()
            row, _ = self.last()
            print('CONTROL unrevoked-queued', json.dumps(dict(new_model_calls=calls.call_count, run_status=row['status'])))
            self.assertEqual(row['id'], rid)
            self.assertEqual(row['status'], 'succeeded')
            self.assertGreater(calls.call_count, 0)

    def test_normal_strategy_status_api_remains_usable_by_secondary_admin(self):
        with db.connect() as c:
            c.execute("UPDATE variants SET status='pending' WHERE id=?", (self.base,))
            auth.create_user(c, 'audit-operator', 'operator@example.test', 'synthetic-password', role='admin', verified=True)
        http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(server, '_rate', defaultdict(list)), patch.object(config, 'PUBLIC_URL', ''):
                client = test_auth.Client(f'http://127.0.0.1:{http.server_port}')
                self.assertEqual(client.login('audit-operator', 'synthetic-password')[0], 200)
                code, result = client.call('POST', f'/api/admin/variants/{self.base}/status', {'status': 'approved'})
                self.assertEqual(code, 200, result)
                with db.read() as c:
                    self.assertGreater(llm.generation_plan(c, self.base, [self.dev])['total'], 0)
                print('CONTROL normal-status', json.dumps(dict(http=code, generation_allowed=True)))
        finally:
            http.shutdown()
            http.server_close()
            thread.join(3)

    def test_rollback_cannot_be_undone_by_generic_secondary_admin_status_api(self):
        release = self.release()
        with db.connect() as c:
            evolution.rollback(c, self.user, release['id'], 'review regression')
            auth.create_user(c, 'audit-operator', 'operator@example.test', 'synthetic-password', role='admin', verified=True)
        http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(server, '_rate', defaultdict(list)), patch.object(config, 'PUBLIC_URL', ''):
                client = test_auth.Client(f'http://127.0.0.1:{http.server_port}')
                self.assertEqual(client.login('audit-operator', 'synthetic-password')[0], 200)
                code, result = client.call('POST', f"/api/admin/variants/{release['variant_id']}/status", {'status': 'approved'})
                with db.read() as c:
                    accepted = llm.generation_plan(c, release['variant_id'], [self.dev])['total'] if code == 200 else 0
                    release_status = c.execute('SELECT status FROM evolution_releases WHERE id=?', (release['id'],)).fetchone()[0]
                print('PROBE rollback-reactivation', json.dumps(dict(http=code, release_status=release_status, generation_items=accepted)))
                self.assertIn(code, (400, 403, 409), 'secondary admin reactivated rolled-back release via generic status API')
        finally:
            http.shutdown()
            http.server_close()
            thread.join(3)

    def test_queued_evolution_stops_using_a_rolled_back_baseline(self):
        release = self.release()
        with db.connect() as c:
            self.feedback(c, 'reader2')
            worker.configure(c, self.user, {'base_variant_id': release['variant_id']})
            db.set_meta(c, 'evolution_loop_state', '{}')
            rid = worker.enqueue(c)
            self.assertIsNotNone(rid)
            evolution.rollback(c, self.user, release['id'], 'review regression')
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.tick()
            print('PROBE rollback-queued', json.dumps(dict(new_model_calls=calls.call_count, run_status=self.last()[0]['status'])))
            self.assertEqual(calls.call_count, 0, 'queued evolution used revoked baseline after rollback')

    def test_long_context_training_cannot_reuse_sealed_evolution_holdout(self):
        with db.connect() as c:
            c.execute('DELETE FROM judgments')
            secret = c.execute('SELECT text FROM premises WHERE id=?', (self.hold,)).fetchone()[0]
            feedback_fixture.FeedbackContracts.seed_reviews(self, c, 'training', secret, hashlib.sha256(secret.encode()).hexdigest())
            records = evolution_feedback.collect(c)
            rid = worker.enqueue(c)
        captured = []
        def reply(messages, **kwargs):
            if '提出可复用小说写作策略' in messages[0]['content']:
                captured.append(json.dumps(messages, ensure_ascii=False))
                return json.dumps({'name': 'candidate', 'system_prompt': 'CANDIDATE', 'workflow': 'classic'})
            return self.reply(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=reply):
            worker.tick()
        print('PROBE cross-channel-holdout', json.dumps(dict(training_records=len(records), proposal_sent=bool(captured), holdout_in_proposal=any(secret in p for p in captured))))
        self.assertFalse(any(secret in p for p in captured), 'sealed evolution holdout reached model proposal through training long-context feedback')


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0], *test_args])
