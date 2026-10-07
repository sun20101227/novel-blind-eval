"""Regressions for the three independently reproduced continuous-evolution P0s."""
import hashlib
import json
from pathlib import Path
import sys
import threading
import unittest
from collections import defaultdict
from contextlib import contextmanager
from unittest.mock import patch

import test_auth
import test_continuous_evolution as fixture
import test_evolution_feedback as feedback_fixture
from novel_blind_eval import auth, config, db, evolution, evolution_feedback, evolution_runtime, evolution_worker as worker, generation_control, llm, models, server


class EvolutionRevocationSafety(unittest.TestCase):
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
                self.assertNotEqual(code, 200, 'secondary admin reactivated rolled-back release via generic status API')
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
        self.assertEqual(records, [])
        self.assertIsNone(rid)

    def test_rollback_while_waiting_for_model_slot_stops_at_transport_boundary(self):
        release = self.release()
        with db.connect() as c:
            self.feedback(c, 'reader2')
            worker.configure(c, self.user, {'base_variant_id': release['variant_id']})
            db.set_meta(c, 'evolution_loop_state', '{}')
            rid = worker.enqueue(c)
        @contextmanager
        def slot():
            with db.connect() as c:
                evolution.rollback(c, self.user, release['id'], 'revoked during queue wait')
            yield
        with patch.object(models, 'slot', slot), patch.object(llm, '_legacy_chat', side_effect=AssertionError('revoked transport')) as transport:
            worker.tick()
        transport.assert_not_called()
        self.assertIsNone(getattr(generation_control.local, 'evolution_request', None))
        with db.read() as c:
            self.assertEqual(c.execute("SELECT status FROM model_calls WHERE run_id=?", ('evolution:' + str(rid),)).fetchone()[0], 'failed')

    def test_previously_queued_proposal_is_rechecked_against_new_holdout(self):
        with db.connect() as c:
            rid = worker.enqueue(c)
            row, state = evolution_runtime.load(c, rid)
            secret = c.execute('SELECT text FROM premises WHERE id=?', (self.hold,)).fetchone()[0]
            # Models a persisted proposal from before the source was sealed.
            state['proposal_feedback'] = [{'task': secret, 'comment': '开发反馈'}]
            evolution_runtime.save(c, rid, state)
        with patch.object(llm, 'chat', side_effect=self.reply) as model:
            worker.tick()
        model.assert_not_called()

    def test_corrupt_approved_flag_cannot_override_release_revocation(self):
        release = self.release()
        with db.connect() as c:
            evolution.rollback(c, self.user, release['id'], 'security regression')
            c.execute("UPDATE variants SET status='approved' WHERE id=?", (release['variant_id'],))
            with self.assertRaisesRegex(ValueError, '回滚'):
                llm.generation_plan(c, release['variant_id'], [self.dev])
            with self.assertRaisesRegex(ValueError, '回滚'):
                models.ensure_schemes(c, [release['variant_id']], [])

    def test_holdout_check_handles_json_encoded_multiline_proposals(self):
        secret = '第一段独立封存素材。\n\n第二段独立封存素材。'
        protected = ({hashlib.sha256(secret.encode()).hexdigest()}, {secret})
        messages = models.encode([{'role':'user','content':models.encode([{'task':secret}])}])
        self.assertTrue(evolution_feedback.intersects_holdout(protected, '', messages))


if __name__ == '__main__':
    unittest.main()
