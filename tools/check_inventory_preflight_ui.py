"""Run the real frontend against an archived backend, without external services.

Use --mode legacy (owner plans), public (before quotas), or preflight (v1).
--serve leaves the isolated test site running for a local browser inspection.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument('--backend', type=Path, required=True)
parser.add_argument('--mode', choices=('legacy', 'public', 'preflight'), required=True)
parser.add_argument('--serve', action='store_true')
args = parser.parse_args()
frontend = Path(__file__).resolve().parents[1]
backend = args.backend.resolve()
sys.path[:0] = [str(backend), str(backend / 'tests')]
with tempfile.TemporaryDirectory() as directory:
    os.environ.update(STORAGE_BACKEND='local', DATA_DIR=directory,
                      ADMIN_TOKEN='isolated-preflight-fixture', PRIVATE='false')
    from test_human_ai_plans import PlanTest
    from novel_blind_eval import config, db, llm, model_transport, blind_protocol as blind, human_ai_plans as plans
    f = PlanTest()
    f.setUp()
    try:
        config.STATIC_DIR = frontend / 'static'
        config.PUBLIC_URL = f.client.base
        with db.connect() as c:
            c.execute("UPDATE users SET username='preflight-admin' WHERE participant_id=?", (f.client.pid,))
            plans.save(c, dict(name='原有计划', enabled=False, owners=[f.client.pid]))
            if args.mode == 'preflight':
                # Historical synthetic case intentionally has no fragment coordinates.
                c.execute('INSERT INTO blind_cases(id,owner,request_key,source_id,source_hash,source_ref,source_text,fragment_start,fragment,protocol,prompt_version,context_version,generator,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                          ('historical-case',f.client.pid,'historical-case',-1,'historical-hash','historical-book#1','合成历史原文',0,'合成历史片段',blind.VERSION,blind.PROMPT_VERSION,blind.CONTEXT_VERSION,'{}',db.now()))
        with patch.object(model_transport, 'open_request', side_effect=AssertionError('No model HTTP')), \
             patch.object(llm, 'chat', side_effect=AssertionError('No paid generation')):
            if args.mode == 'preflight':
                view = f.client.call('GET', '/api/admin/human-ai/plans/default')[1]
                with db.read() as c:
                    before = '\n'.join(c.iterdump())
                code, result = f.client.call('POST', '/api/admin/human-ai/plans/preflight',
                    dict(plan_id='default', draft=dict(revision=view['plan']['revision'], name='只读检查')))
                assert code == 200 and result['can_save'], result
                assert result['cost'] is None and result['sources']['legacy_book_lock'] == 1, result
                assert any(i['code'] == 'legacy_book_lock' for i in result['issues'])
                with db.read() as c:
                    assert '\n'.join(c.iterdump()) == before, 'preflight mutated the database'
                request = dict(plan_id='default', draft=dict(revision=view['plan']['revision']))
                assert f.client.call('POST', '/api/admin/human-ai/plans/preflight', request, {'X-CSRF-Token':''})[0] == 403
                assert f.reader().call('POST', '/api/admin/human-ai/plans/preflight', request)[0] == 403
            env = dict(os.environ, STOCK_TEST_URL=f.client.base, STOCK_TEST_COOKIE=f.client.cookie,
                       STOCK_TEST_CSRF=f.client.csrf, PREFLIGHT_TEST_MODE=args.mode)
            subprocess.run([shutil.which('node') or 'node', str(frontend / 'tests/inventory-preflight-http.cjs')], env=env, check=True)
            with db.read() as c:
                assert c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0] == 0
                assert c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0] == 0
                if args.mode == 'preflight':
                    assert c.execute("SELECT source_text FROM blind_cases WHERE id='historical-case'").fetchone()[0] == '合成历史原文'
            print(f'PASS: {args.mode} HTTP roundtrip; no model calls, tasks or paid ledger.', flush=True)
            if args.serve:
                print(json.dumps(dict(url=f.client.base, username='preflight-admin', password='test-password', mode=args.mode)), flush=True)
                threading.Event().wait()
    finally:
        f.doCleanups()
