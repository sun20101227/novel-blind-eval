"""Synthetic in-memory benchmark; never connects to Drive or a model provider."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('STORAGE_BACKEND', 'local')
os.environ.setdefault('ADMIN_TOKEN', 'benchmark-only')
from novel_blind_eval import db, models, management, generation_control, schedules


def history(calls=30000):
    c = sqlite3.connect(':memory:'); c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA + models.SCHEMA + generation_control.SCHEMA + schedules.SCHEMA)
    for table, col, declaration in db.MIGRATIONS:
        if col not in {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}:
            c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {declaration}')
    c.execute('CREATE INDEX ix_generation_job ON generation_runs(last_job_id)')
    c.execute("INSERT INTO variants(id,kind,name) VALUES(1,'prompt','synthetic')")
    c.executemany("INSERT INTO jobs(id,variant_id,status,total,created_at,updated_at) VALUES(?,1,'finished',1,?,?)",
                  [(i,db.now(),db.now()) for i in range(1,101)])
    c.executemany("INSERT INTO model_calls(id,run_id,request_hash,job_id,status,result,metadata) VALUES(?,?,'synthetic',?,'succeeded',?,?)",
                  ((str(i),str(i),i+1 if i<100 else 0,'synthetic '*220,'{"usage":{"total_tokens":1}}') for i in range(calls)))
    c.commit()
    return c


def main():
    c = history()
    try:
        samples=[]
        for i in range(21):
            start=time.perf_counter()
            management.jobs_response(management.jobs_snapshot(c))
            if i: samples.append((time.perf_counter()-start)*1000)
        p95=sorted(samples)[18]
        result=dict(calls=30000,jobs=100,samples=20,p95_ms=round(p95,2),max_ms=round(max(samples),2),target_ms=200,passed=p95<=200)
        print(json.dumps(result))
        return 0 if result['passed'] else 1
    finally:c.close()


if __name__=='__main__':raise SystemExit(main())
