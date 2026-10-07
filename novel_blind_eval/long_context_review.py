"""Participant-bound, staged blind review of frozen long-context comparisons."""
import json
import secrets
import uuid

from . import db, auth, long_context_arena as arena

SCHEMA = """
CREATE TABLE IF NOT EXISTS long_context_publications(
 comparison_id TEXT PRIMARY KEY, run_ids TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS long_context_review_issues(
 id TEXT PRIMARY KEY, participant TEXT NOT NULL, comparison_id TEXT NOT NULL,
 run_a INTEGER NOT NULL, run_b INTEGER NOT NULL, turn INTEGER NOT NULL,
 ballot TEXT DEFAULT '', created_at TEXT, voted_at TEXT,
 UNIQUE(participant,comparison_id,turn));
CREATE TABLE IF NOT EXISTS long_context_reader_scores(
 issue_id TEXT NOT NULL, run_id INTEGER NOT NULL, turn INTEGER NOT NULL,
 causality INTEGER NOT NULL, motivation INTEGER NOT NULL, foreshadowing INTEGER NOT NULL,
 timeline INTEGER NOT NULL, total REAL NOT NULL,
 PRIMARY KEY(issue_id,run_id));
"""


def require(ok, message, status=400):
    if not ok:
        raise auth.AuthError(message, status)


def publish(c, comparison_id):
    runs = [(r['id'], json.loads(r['request']), r['source_digest']) for r in c.execute('SELECT id,request,source_digest FROM long_context_runs ORDER BY id')]
    runs = [r for r in runs if r[1].get('comparison_id') == comparison_id]
    require(comparison_id and len(runs) >= 2, '比较实验不存在')
    identity = lambda r: json.dumps([r[2], *[r[1].get(k) for k in ('model_snapshot', 'seed', 'task', 'turns', 'output_tokens', 'max_calls', 'max_tokens', 'split')]], sort_keys=True)
    require(len({identity(r) for r in runs}) == 1 and all(r[1].get('split') in ('training', 'evaluation') for r in runs), '只有同源、同模型、同预算、同用途的比较可以送评')
    require(all(c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=0 AND status='succeeded'", (r[0],)).fetchone() for r in runs), '所有对照至少完成第一章后才能送评')
    with db.tx(c):
        c.execute('INSERT OR IGNORE INTO long_context_publications VALUES(?,?,?)', (comparison_id, json.dumps([r[0] for r in runs]), db.now()))
    return {'published': True, 'comparison_id': comparison_id}


def _public(c, issue):
    out = {'id': issue['id'], 'chapter': issue['turn'] + 1, 'dimensions': list(arena.DIMENSIONS)}
    for side in ('a', 'b'):
        run_id = issue['run_' + side]
        step = c.execute("SELECT response,context_snapshot FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (run_id, issue['turn'])).fetchone()
        require(step, '评测章节暂不可用', 409)
        # Only necessary prose; no source names, hidden prompts, strategy or model identity.
        out[side] = {'previous': step['context_snapshot'][-2000:], 'content': step['response']}
    return out


def next_pair(c, participant):
    with db.tx(c):
        old = c.execute("SELECT * FROM long_context_review_issues WHERE participant=? AND ballot='' ORDER BY created_at LIMIT 1", (participant,)).fetchone()
        if old:
            return _public(c, old)
        for publication in c.execute('SELECT * FROM long_context_publications ORDER BY created_at'):
            ids = json.loads(publication['run_ids'])
            answered = {r[0] for r in c.execute('SELECT turn FROM long_context_review_issues WHERE participant=? AND comparison_id=?', (participant, publication['comparison_id']))}
            turn = 0
            while turn in answered:
                turn += 1
            # Keep this reader's pair and A/B ordering through later chapters.
            prior = c.execute('SELECT run_a,run_b FROM long_context_review_issues WHERE participant=? AND comparison_id=? ORDER BY turn LIMIT 1', (participant, publication['comparison_id'])).fetchone()
            chosen = list(prior) if prior else secrets.SystemRandom().sample(ids, 2)
            if not all(c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (r, turn)).fetchone() for r in chosen):
                continue
            issue_id = uuid.uuid4().hex
            c.execute('INSERT INTO long_context_review_issues(id,participant,comparison_id,run_a,run_b,turn,created_at) VALUES(?,?,?,?,?,?,?)',
                      (issue_id, participant, publication['comparison_id'], *chosen, turn, db.now()))
            return _public(c, c.execute('SELECT * FROM long_context_review_issues WHERE id=?', (issue_id,)).fetchone())
    return {'done': True}


def vote(c, participant, data):
    require(isinstance(data, dict) and set(data) == {'id', 'a', 'b'}, '评分格式不正确')
    for side in ('a', 'b'):
        require(isinstance(data[side], dict) and set(data[side]) == set(arena.DIMENSIONS), '请完成两篇的四项评分')
        for value in data[side].values():
            require(type(value) is int and 0 <= value <= 5, '评分必须为 0–5 的整数')
    ballot = json.dumps(data, sort_keys=True, separators=(',', ':'))
    with db.tx(c):
        issue = c.execute('SELECT * FROM long_context_review_issues WHERE id=? AND participant=?', (str(data['id']), participant)).fetchone()
        require(issue, '这份评测未分配给当前读者', 403)
        if issue['ballot']:
            require(issue['ballot'] == ballot, '已提交的评分不能重复修改', 409)
            return {'counted': True}
        for side in ('a', 'b'):
            values = [data[side][d] for d in arena.DIMENSIONS]
            c.execute('INSERT INTO long_context_reader_scores VALUES(?,?,?,?,?,?,?,?)', (issue['id'], issue['run_' + side], issue['turn'], *values, sum(values) / 4))
        c.execute('UPDATE long_context_review_issues SET ballot=?,voted_at=? WHERE id=?', (ballot, db.now(), issue['id']))
    return {'counted': True}
