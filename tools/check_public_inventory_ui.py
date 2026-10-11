"""Isolated HTTP/frontend contract check; requires public-inventory backend.

Example: py -3 tools/check_public_inventory_ui.py --backend outputs/backend-SHA
Optional --serve retains this synthetic site for manual/CUA browser checks.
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

parser=argparse.ArgumentParser()
parser.add_argument('--backend',type=Path,required=True)
parser.add_argument('--serve',action='store_true')
args=parser.parse_args()
frontend=Path(__file__).resolve().parents[1]
backend=args.backend.resolve()
sys.path[:0]=[str(backend),str(backend/'tests')]
with tempfile.TemporaryDirectory() as directory:
    os.environ.update(STORAGE_BACKEND='local',DATA_DIR=directory,ADMIN_TOKEN='public-stock-fixture-only',PRIVATE='false')
    from test_human_ai_plans import PlanTest
    import test_human_ai as fixture
    from novel_blind_eval import auth, config, db, llm, model_transport, human_ai_tasks as tasks
    f=PlanTest();f.setUp()
    try:
        config.STATIC_DIR=frontend/'static'
        config.PUBLIC_URL=f.client.base
        with db.connect() as c:
            c.execute("UPDATE users SET username='public-stock-admin' WHERE participant_id=?",(f.client.pid,))
        with patch.object(model_transport,'open_request',side_effect=AssertionError('No external model requests')):
            code,out=f.client.call('POST','/api/human-ai',{'request_key':'first'})
            assert code==202,out
            with patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]) as generated:
                tasks.process(out['task']['id'])
                assert generated.call_count==2
            with patch.object(llm,'chat',side_effect=AssertionError('No new generation')):
                env=dict(os.environ,STOCK_TEST_URL=f.client.base,STOCK_TEST_COOKIE=f.client.cookie,STOCK_TEST_CSRF=f.client.csrf)
                subprocess.run([shutil.which('node') or 'node',str(frontend/'tests/public-inventory-http.cjs')],env=env,check=True)
                other=f.reader()
                before=f.client.call('GET','/api/admin/workspace/inventory')[1]['human_ai']
                with patch.object(llm,'enabled',return_value=False):
                    one=f.client.call('POST','/api/human-ai',{'request_key':'first'})
                    two=other.call('POST','/api/human-ai',{'request_key':'second'})
                assert one[0]==two[0]==200,(one,two)
                ids=lambda r:{r[1]['battle'][side]['id'] for side in ('a','b')}
                assert ids(one)==ids(two)
                after=f.client.call('GET','/api/admin/workspace/inventory')[1]['human_ai']
                assert before['generated']==after['generated']==1
                assert before['prepared']==after['prepared']==1
                assert before['personal']['prepared']==1 and after['personal']['prepared']==0
                assert other.call('POST','/api/human-ai/tasks/'+out['task']['id']+'/cancel',{})[0]==403
                with db.connect() as c:
                    c.execute('UPDATE issues SET issued_at=issued_at-120')
                for client,comparison in ((f.client,one),(other,two)):
                    battle=comparison[1]['battle'];vote=dict(a=battle['a']['id'],b=battle['b']['id'],winner='a',seconds=60)
                    assert client.call('POST','/api/battle',vote)[0]==200
                    assert client.call('POST','/api/battle',vote)[0]==200
                with db.read() as c:
                    assert c.execute('SELECT COUNT(*) FROM battles').fetchone()[0]==2
                print('PASS: two real HTTP readers share saved pair; independent idempotent votes; global counts unchanged, personal exposure changes, reader cancel rejected.',flush=True)
                if args.serve:
                    print(json.dumps(dict(url=f.client.base,username='public-stock-admin',password='test-password',backend=str(backend))),flush=True)
                    threading.Event().wait()
    finally:
        f.doCleanups()
