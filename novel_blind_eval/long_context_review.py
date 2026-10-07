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
    identity = lambda r: json.dumps([r[2], *[r[1].get(k) for k in ('model_snapshot', 'seed', 'task', 'turns', 'output_tokens', 'max_calls', 'max_tokens', 'split', 'history_mode', 'reference_chapters', 'memory_model_snapshot', 'memory_output_tokens')]], sort_keys=True)
    require(len({identity(r) for r in runs}) == 1 and all(r[1].get('split') in ('training', 'evaluation') for r in runs), '只有同源、同模型、同预算、同用途的比较可以送评')
    from . import long_context_supply as supply
    for rid, req, _ in runs:
        supply.source_gate(c, req['source'], req['split'], req.get('source_evidence', {}))
        for text in req.get('reference_chapters', []):
            supply.source_gate(c, text, req['split'], {})
        if req.get('review_id'):
            supply.check_request(c, rid)
            manifest = c.execute('SELECT manifest,baseline_run,candidate_run FROM long_context_reviews WHERE id=? AND comparison_id=?', (req['review_id'], comparison_id)).fetchone()
            require(manifest and rid in (manifest['baseline_run'], manifest['candidate_run']), '复评绑定不正确', 409)
            expected = json.loads(manifest['manifest'])['baseline' if rid == manifest['baseline_run'] else 'candidate']
            require(req.get('writing_revision') == expected, '写法修订与冻结复评不一致', 409)
    require(all(c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=0 AND status='succeeded'", (r[0],)).fetchone() for r in runs), '所有对照至少完成第一章后才能送评')
    with db.tx(c):
        c.execute('INSERT OR IGNORE INTO long_context_publications VALUES(?,?,?)', (comparison_id, json.dumps([r[0] for r in runs]), db.now()))
    return {'published': True, 'comparison_id': comparison_id}


def _public(c, issue):
    from . import long_context_supply as supply
    out = {'id': issue['id'], 'chapter': issue['turn'] + 1, 'scope': 'overall' if issue['turn'] == -1 else 'chapter', 'dimensions': list(arena.DIMENSIONS)}
    for side in ('a', 'b'):
        run_id = issue['run_' + side]
        req = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (run_id,)).fetchone()[0])
        supply.source_gate(c, req['source'], req['split'], req.get('source_evidence', {}))
        for text in req.get('reference_chapters', []):
            supply.source_gate(c, text, req['split'], {})
        supply.check_request(c, run_id, sending=False)
        if issue['turn'] == -1:
            chapters = c.execute("SELECT turn,response FROM long_context_steps WHERE run_id=? AND status='succeeded' ORDER BY turn", (run_id,)).fetchall()
            require(len(chapters) == req['turns'], '整体对照尚未完成', 409)
            out[side] = {'previous': req['source'][-2000:], 'content': '\n\n'.join(f'第 {r["turn"] + 1} 章\n{r["response"]}' for r in chapters)}
            continue
        step = c.execute("SELECT response,context_snapshot FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (run_id, issue['turn'])).fetchone()
        require(step, '评测章节暂不可用', 409)
        # Only necessary prose; no source names, hidden prompts, strategy or model identity.
        out[side] = {'previous': step['context_snapshot'][-2000:], 'content': step['response']}
    return out


def next_pair(c, participant):
    with db.tx(c):
        for old in c.execute("SELECT * FROM long_context_review_issues WHERE participant=? AND ballot='' ORDER BY created_at", (participant,)).fetchall():
            try:
                return _public(c, old)
            except (auth.AuthError, arena.generation_control.Paused):
                continue
        for publication in c.execute('SELECT * FROM long_context_publications ORDER BY created_at'):
            ids = json.loads(publication['run_ids'])
            answered = {r[0] for r in c.execute('SELECT turn FROM long_context_review_issues WHERE participant=? AND comparison_id=?', (participant, publication['comparison_id']))}
            turn = 0
            while turn in answered:
                turn += 1
            # Keep this reader's pair and A/B ordering through later chapters.
            prior = c.execute('SELECT run_a,run_b FROM long_context_review_issues WHERE participant=? AND comparison_id=? ORDER BY turn LIMIT 1', (participant, publication['comparison_id'])).fetchone()
            chosen = list(prior) if prior else secrets.SystemRandom().sample(ids, 2)
            req = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (chosen[0],)).fetchone()[0])
            scope = req.get('review_scope', 'chapter')
            if scope == 'overall' or turn >= req['turns']:
                if scope == 'chapter' or -1 in answered:
                    continue
                turn = -1
            if turn == -1:
                if not all(c.execute("SELECT 1 FROM long_context_runs WHERE id=? AND status='finished'", (r,)).fetchone() for r in chosen):
                    continue
            elif not all(c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (r, turn)).fetchone() for r in chosen):
                continue
            issue_id = uuid.uuid4().hex
            candidate = dict(id=issue_id, participant=participant, comparison_id=publication['comparison_id'], run_a=chosen[0], run_b=chosen[1], turn=turn)
            try:
                out = _public(c, candidate)
            except (auth.AuthError, arena.generation_control.Paused):
                continue
            c.execute('INSERT INTO long_context_review_issues(id,participant,comparison_id,run_a,run_b,turn,created_at) VALUES(?,?,?,?,?,?,?)',
                      (issue_id, participant, publication['comparison_id'], *chosen, turn, db.now()))
            return out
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
        _public(c, issue)  # Recheck source and revocation before accepting a new vote.
        for side in ('a', 'b'):
            values = [data[side][d] for d in arena.DIMENSIONS]
            c.execute('INSERT INTO long_context_reader_scores VALUES(?,?,?,?,?,?,?,?)', (issue['id'], issue['run_' + side], issue['turn'], *values, sum(values) / 4))
        c.execute('UPDATE long_context_review_issues SET ballot=?,voted_at=? WHERE id=?', (ballot, db.now(), issue['id']))
    return {'counted': True}


def check_remote_issue(issue_id, participant):
    from . import long_context_supply
    with db.read() as c:
        row = c.execute('SELECT * FROM long_context_review_issues WHERE id=? AND participant=?', (issue_id, participant)).fetchone()
        require(row, '这份评测未分配给当前读者', 403)
        requests = [json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (row['run_' + side],)).fetchone()[0]) for side in ('a', 'b')]
    for req in requests:
        long_context_supply.remote_source(req)


def issue_next(participant):
    with db.write(), db.connect() as c:
        out = next_pair(c, participant)
    if not out.get('done'):
        check_remote_issue(out['id'], participant)
    return out


def submit_vote(participant, data):
    require(isinstance(data, dict), '评分格式不正确')
    check_remote_issue(str(data.get('id', '')), participant)
    with db.write(), db.connect() as c:
        return vote(c, participant, data)
