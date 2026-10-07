"""Consumer contract for the long-context review owner's tables (989f4c1)."""
import json
import unittest
from unittest.mock import patch

import test_continuous_evolution as fixture
from novel_blind_eval import db, evolution, evolution_feedback as feedback, evolution_worker as worker, llm


class FeedbackContracts(unittest.TestCase):
    setUp = fixture.ContinuousEvolution.setUp
    feedback = fixture.ContinuousEvolution.feedback
    reply = fixture.ContinuousEvolution.reply
    last = fixture.ContinuousEvolution.last

    def seed_reviews(self, c, split, label, source=None):
        # Test-only DDL mirrors the dependency. Production adapter creates no tables.
        c.executescript('''
        CREATE TABLE IF NOT EXISTS long_context_publications(comparison_id TEXT PRIMARY KEY,run_ids TEXT NOT NULL,created_at TEXT);
        CREATE TABLE IF NOT EXISTS long_context_review_issues(id TEXT PRIMARY KEY,participant TEXT NOT NULL,comparison_id TEXT NOT NULL,
          run_a INTEGER NOT NULL,run_b INTEGER NOT NULL,turn INTEGER NOT NULL,ballot TEXT DEFAULT '',created_at TEXT,voted_at TEXT,
          UNIQUE(participant,comparison_id,turn));
        CREATE TABLE IF NOT EXISTS long_context_reader_scores(issue_id TEXT NOT NULL,run_id INTEGER NOT NULL,turn INTEGER NOT NULL,
          causality INTEGER NOT NULL,motivation INTEGER NOT NULL,foreshadowing INTEGER NOT NULL,timeline INTEGER NOT NULL,total REAL NOT NULL,
          PRIMARY KEY(issue_id,run_id));''')
        runs = []
        for strategy in ('tail', 'rolling_summary'):
            req = dict(split=split,comparison_id=label,strategy=strategy,strategy_version='fixed-v1',
                       source=label,task=label,model_snapshot={'model':'frozen-reader-model'})
            rid = c.execute("INSERT INTO long_context_runs(name,status,request,source_digest,model_snapshot) VALUES(?,'succeeded',?,?,?)",
                            (label,json.dumps(req),source or label,json.dumps(req['model_snapshot']))).lastrowid
            runs.append(rid)
            c.execute("INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,status) VALUES(?,0,?,?,?,?,?,'succeeded')",
                      (rid,strategy,label,label,label,label + '正文'))
        scores = {d: 4 for d in feedback.DIMENSIONS}
        ballot = json.dumps(dict(id=label,a=scores,b=scores))
        c.execute('INSERT INTO long_context_publications VALUES(?,?,?)',(label,json.dumps(runs),db.now()))
        c.execute('INSERT INTO long_context_review_issues VALUES(?,?,?,?,?,0,?,?,?)',(label,'bound-reader',label,*runs,ballot,db.now(),db.now()))
        for rid in runs:
            c.execute('INSERT INTO long_context_reader_scores VALUES(?,?,0,4,4,4,4,4)',(label,rid))
        return runs

    def test_training_long_feedback_drives_executable_candidate_and_evaluation_is_separate(self):
        with db.connect() as c:
            c.execute('DELETE FROM judgments')
            self.seed_reviews(c, 'training', 'TRAINING_CHAPTER')
            self.seed_reviews(c, 'evaluation', 'EVALUATION_SECRET')
        def reply(messages, **kwargs):
            if '提出可复用小说写作策略' in messages[0]['content']:
                payload = json.dumps(messages, ensure_ascii=False)
                self.assertIn('TRAINING_CHAPTER', payload)
                self.assertNotIn('EVALUATION_SECRET', payload)
                self.assertIn('reader_scores', payload)
            return self.reply(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=reply) as calls:
            worker.tick()
            worker.tick()
            self.assertEqual(calls.call_count, 4)
        row, state = self.last()
        self.assertEqual(row['status'], 'succeeded', row)
        provenance = state['development_human_feedback']['records'][0]['provenance']
        for name in ('experiment_id','run_id','chapter','model_snapshot','strategy','strategy_version','source_digest','split'):
            self.assertIn(name, provenance)
        self.assertEqual(provenance['split'], 'training')
        self.assertEqual(state['human_evaluation_evidence'][0]['provenance']['split'], 'evaluation')
        self.assertFalse(state['assessment']['quality_proven'])
        with db.connect() as c:
            evolution.approve(c, self.user, row['candidate_id'])
            vid = evolution.publish(c, self.user, row['candidate_id'])['release']['variant_id']
            self.assertEqual(c.execute('SELECT system_prompt FROM variants WHERE id=?',(vid,)).fetchone()[0], 'CANDIDATE')

    def test_unknown_split_conflicting_source_and_invalid_binding_do_not_train(self):
        with db.connect() as c:
            c.execute('DELETE FROM judgments')
            self.seed_reviews(c, 'training', 'TRAIN', source='same-source')
            self.seed_reviews(c, 'evaluation', 'EVAL', source='same-source')
            self.seed_reviews(c, '', 'UNKNOWN')
            legacy = self.seed_reviews(c, 'evaluation', 'LEGACY', source='legacy-source')
            for rid in legacy:
                req = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (rid,)).fetchone()[0])
                req.pop('split')
                c.execute('UPDATE long_context_runs SET request=? WHERE id=?', (json.dumps(req), rid))
            self.seed_reviews(c, 'training', 'SAME_AS_LEGACY', source='legacy-source')
            bad = self.seed_reviews(c, 'training', 'BAD_BALLOT')
            c.execute('UPDATE long_context_reader_scores SET causality=0 WHERE issue_id=?',('BAD_BALLOT',))
            self.assertEqual(feedback.collect(c), [])
            self.assertIsNone(worker.enqueue(c))

    def test_public_human_ai_requires_frozen_split_and_public_protocol(self):
        with db.connect() as c:
            c.execute('DELETE FROM judgments')
            human = db.human_variant_id(c)
            internal = db.human_ai_variant_id(c)
            pid = c.execute("INSERT INTO premises(text,mode) VALUES('','human_ai')").lastrowid
            a = c.execute('INSERT INTO texts(premise_id,variant_id,content) VALUES(?,?,?)',(pid,human,'人类')).lastrowid
            b = c.execute('INSERT INTO texts(premise_id,variant_id,content) VALUES(?,?,?)',(pid,internal,'模型正文')).lastrowid
            c.execute("INSERT INTO blind_cases(id,owner,request_key,source_id,source_hash,source_ref,source_text,fragment_start,fragment,protocol,prompt_version,context_version,generator,hidden_prompt) VALUES('public','reader','request',1,'source','book','正文',0,'正文','public-blind-v1','prompt-v1','context-v1','{\"model\":\"frozen\"}','公共隐藏情境')")
            c.execute("INSERT INTO blind_battles VALUES('public','reader',?,?,?)",(pid,a,b))
            c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,quality_source) VALUES('reader',?,?,?,'b','issued-v1')",(pid,a,b))
            self.assertEqual(feedback.collect(c), [])  # Old unclassified public feedback.
            c.execute("UPDATE battles SET split='development'")
            records = feedback.collect(c)
            self.assertEqual(len(records),1)
            self.assertEqual(records[0]['provenance']['source_kind'],'public_human_ai')
            self.assertEqual(records[0]['human_score'],5)
            if 'target' in {r[1] for r in c.execute('PRAGMA table_info(blind_cases)')}:
                c.execute("UPDATE blind_cases SET target=?", (json.dumps({'model':'actual-generation-model'}),))
                self.assertEqual(feedback.collect(c)[0]['provenance']['model_snapshot']['model'], 'actual-generation-model')
            c.execute("UPDATE blind_cases SET protocol='private-legacy'")
            self.assertEqual(feedback.collect(c), [])
