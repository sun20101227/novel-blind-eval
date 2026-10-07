"""Independent plot/logic evaluation lane.

Scores cover causality, character motivation, foreshadowing payoff and
timeline/world consistency only.  Style, fluency and reader preference never
enter the total.  Every run retains its prompt/model/context identity.  Runs
created by the server use the same public-blind source protocol as the
human-vs-AI arena; source and extraction prompt are audit-only fields.
"""
import json

from . import db, llm, models, textutil

MAX_CONTEXT = 8000
MAX_CANDIDATE = 12000
DIMENSIONS = ('causality', 'motivation', 'foreshadowing', 'timeline')
SCHEMA = """
CREATE TABLE IF NOT EXISTS plot_logic_runs(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
 request TEXT NOT NULL, prompt_version TEXT NOT NULL, context_strategy TEXT NOT NULL,
 model_snapshot TEXT NOT NULL, protocol TEXT NOT NULL DEFAULT 'public-blind-v1',
 context_version TEXT NOT NULL DEFAULT '', source_hash TEXT NOT NULL DEFAULT '',
 created_at TEXT, updated_at TEXT, error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS plot_logic_samples(
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, candidate_key TEXT NOT NULL,
 candidate_name TEXT NOT NULL, context_snapshot TEXT NOT NULL, prompt TEXT NOT NULL,
 generated_text TEXT NOT NULL, model_meta TEXT DEFAULT '{}', status TEXT NOT NULL,
 created_at TEXT, UNIQUE(run_id,candidate_key));
CREATE TABLE IF NOT EXISTS plot_logic_scores(
 id INTEGER PRIMARY KEY, sample_id INTEGER NOT NULL, causality INTEGER NOT NULL,
 motivation INTEGER NOT NULL, foreshadowing INTEGER NOT NULL, timeline INTEGER NOT NULL,
 total REAL NOT NULL, notes TEXT DEFAULT '', scorer TEXT DEFAULT '', created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_plot_logic_scores_total ON plot_logic_scores(total);
CREATE TABLE IF NOT EXISTS plot_logic_blind_runs(case_id TEXT PRIMARY KEY,run_id INTEGER NOT NULL UNIQUE);
"""


def _text(value, limit, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label}不能为空')
    value = value.strip()
    if textutil.nchars(value) > limit:
        raise ValueError(f'{label}超过{limit}字限制')
    return value


def _request(data, *, context=None):
    if not isinstance(data, dict):
        raise ValueError('剧情逻辑评测参数不正确')
    name = _text(str(data.get('name') or '剧情与逻辑评测'), 100, '榜单名称')
    context = _text(context if context is not None else data.get('context'), MAX_CONTEXT, '评测上下文')
    prompt_version = _text(str(data.get('prompt_version') or 'plot-logic-v1'), 80, '提示词版本')
    strategy = _text(str(data.get('context_strategy') or 'fixed-context'), 80, '上下文策略')
    candidates = data.get('candidates')
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 30:
        raise ValueError('候选数量必须在 1–30 之间')
    snapshot = data.get('model_snapshot') or {}
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot or '{}')
    if not isinstance(snapshot, dict) or not snapshot.get('model'):
        raise ValueError('必须固定模型快照')
    out = []
    for item in candidates:
        if not isinstance(item, dict):
            raise ValueError('候选格式不正确')
        key = _text(str(item.get('key') or item.get('id') or ''), 80, '候选编号')
        cname = _text(str(item.get('name') or key), 120, '候选名称')
        text = item.get('text', '')
        if text:
            text = _text(text, MAX_CANDIDATE, '候选正文')
        out.append(dict(key=key, name=cname, text=text))
    if len({x['key'] for x in out}) != len(out):
        raise ValueError('候选编号不能重复')
    return dict(name=name, context=context, prompt_version=prompt_version,
                context_strategy=strategy, model_snapshot=snapshot, candidates=out,
                protocol=str(data.get('protocol') or 'public-blind-v1'),
                context_version=str(data.get('context_version') or 'random-fragment-2000-v1'),
                source_hash=str(data.get('source_hash') or ''),
                dimensions=list(DIMENSIONS), score_scale='0-5', style_excluded=True)


def create(c, data, *, context=None, source_hash='', case_id=''):
    req = _request(data, context=context)
    if case_id:
        req['case_id'] = case_id
    if source_hash:
        req['source_hash'] = source_hash
    with db.tx(c):
        rid = c.execute("INSERT INTO plot_logic_runs(name,status,request,prompt_version,context_strategy,model_snapshot,protocol,context_version,source_hash,created_at,updated_at) VALUES(?,?, ?,?,?,?,?,?,?,?,?)",
                        (req['name'], 'queued', json.dumps(req, ensure_ascii=False), req['prompt_version'], req['context_strategy'],
                         json.dumps(req['model_snapshot'], ensure_ascii=False), req['protocol'], req['context_version'],
                         req['source_hash'], db.now(), db.now())).lastrowid
        if case_id:
            c.execute('INSERT INTO plot_logic_blind_runs VALUES(?,?)', (case_id, rid))
        for item in req['candidates']:
            prompt = '' if item['text'] else _generation_prompt(req, item['name'])
            c.execute("INSERT INTO plot_logic_samples(run_id,candidate_key,candidate_name,context_snapshot,prompt,generated_text,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (rid, item['key'], item['name'], req['context'], prompt, item['text'], 'pending' if not item['text'] else 'ready', db.now()))
    return {'id': rid, 'status': 'queued', 'dimensions': list(DIMENSIONS), 'style_excluded': True}


def create_public(c, data, case):
    """Create a run from a server-selected blind case.

    ``case`` is deliberately accepted only by this internal helper.  The HTTP
    route never accepts a fragment, source id, or hidden prompt from a caller.
    """
    if not isinstance(case, dict) or not case.get('fragment'):
        raise ValueError('公共盲测样本不存在')
    payload = dict(data or {})
    payload['protocol'] = 'public-blind-v1'
    payload['context_version'] = case.get('context_version') or 'random-fragment-2000-v1'
    return create(c, payload, context=case['fragment'], source_hash=case.get('source_hash', ''), case_id=case['id'])


def public_request(owner, request_key, data, target):
    from . import blind_protocol
    with blind_protocol.exclusive('human:' + owner):
        case = blind_protocol.select_case(owner, 'plot:' + request_key, target)
        frozen = json.loads(case.get('target') or case['generator'])
        with db.write(), db.connect() as c:
            existing = c.execute('SELECT run_id FROM plot_logic_blind_runs WHERE case_id=?', (case['id'],)).fetchone()
            created = {'id': existing[0]} if existing else create_public(c, dict(data, model_snapshot=frozen), case)
        result = run(created['id'])
        with db.write(), db.connect() as c:
            c.execute('INSERT OR IGNORE INTO blind_exposures VALUES(?,?,?,?,?)',
                      (owner, case['source_id'], case['source_hash'], case['id'], db.now()))
        return result


def _generation_prompt(req, name):
    return (f"【上下文】\n{req['context']}\n\n请为候选“{name}”生成一段可重复的剧情评测样本。"
            "只关注因果链、人物动机、伏笔回收、时间线和设定一致性；不要追求文风，不要加入评测解释。")


def run(run_id):
    with db.connect() as c:
        run_row = c.execute('SELECT * FROM plot_logic_runs WHERE id=?', (int(run_id),)).fetchone()
        samples = db.rows(c.execute('SELECT * FROM plot_logic_samples WHERE run_id=? ORDER BY id', (int(run_id),)))
    if not run_row:
        raise ValueError('评测任务不存在')
    req = json.loads(run_row['request'])
    if run_row['status'] == 'ready' and all(s['generated_text'] for s in samples):
        return get(run_id)
    try:
        with db.write(), db.connect() as c:
            c.execute("UPDATE plot_logic_runs SET status='running',error='',updated_at=? WHERE id=?", (db.now(), run_id))
        # Accept both the current model registry snapshots and legacy local
        # endpoint snapshots while preserving the exact recorded identity.
        from . import blind_protocol
        ep = blind_protocol.resolve(req['model_snapshot'])
        for sample in samples:
            if sample['generated_text']:
                continue
            if req.get('case_id'):
                with db.read() as c:
                    case = dict(c.execute('SELECT * FROM blind_cases WHERE id=?', (req['case_id'],)).fetchone())
                hidden = blind_protocol.extract(case, max_calls=32)
                prompt = blind_protocol.GENERATION.format(n=textutil.nchars(case['fragment']), prompt=hidden)
                prompt += '\n【候选写作方向】\n' + sample['candidate_name']
                text = blind_protocol.call(case['id'], 'plot:' + sample['candidate_key'], req['model_snapshot'],
                    [{'role': 'user', 'content': prompt}], 5000,
                    lambda raw: _text(textutil.clean(raw), MAX_CANDIDATE, '候选正文'), max_calls=32)
                with db.write(), db.connect() as c:
                    c.execute('UPDATE plot_logic_samples SET prompt=? WHERE id=?', (prompt, sample['id']))
            else:
                llm._usage.last_result = {}
                text = textutil.clean(llm.chat([{'role': 'user', 'content': sample['prompt']}], ep=ep, max_tokens=5000, attempts=1))
            if not text or textutil.nchars(text) > MAX_CANDIDATE:
                raise ValueError('模型生成的评测样本无效')
            meta = getattr(llm._usage, 'last_result', {})
            with db.write(), db.connect() as c:
                c.execute("UPDATE plot_logic_samples SET generated_text=?,model_meta=?,status='ready' WHERE id=?", (text, json.dumps(meta, ensure_ascii=False), sample['id']))
        with db.write(), db.connect() as c:
            c.execute("UPDATE plot_logic_runs SET status='ready',updated_at=? WHERE id=?", (db.now(), run_id))
    except Exception as exc:
        with db.write(), db.connect() as c:
            c.execute("UPDATE plot_logic_runs SET status='failed',error=?,updated_at=? WHERE id=?", ('评测未完成，请核对模型状态与调用记录', db.now(), run_id))
        raise
    return get(run_id)


def score(c, run_id, sample_id, data, scorer='admin'):
    values = []
    for key in DIMENSIONS:
        value = data.get(key)
        if type(value) is not int or not 0 <= value <= 5:
            raise ValueError(f'{key}评分必须是 0–5 的整数')
        values.append(value)
    notes = str(data.get('notes') or '').strip()[:2000]
    sample = c.execute('SELECT id FROM plot_logic_samples WHERE id=? AND run_id=?', (sample_id, run_id)).fetchone()
    if not sample:
        raise ValueError('评测样本不存在')
    total = sum(values) / len(values)
    with db.tx(c):
        c.execute('DELETE FROM plot_logic_scores WHERE sample_id=?', (sample_id,))
        c.execute("INSERT INTO plot_logic_scores(sample_id,causality,motivation,foreshadowing,timeline,total,notes,scorer,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (sample_id, *values, total, notes, scorer, db.now()))
    return {'sample_id': sample_id, 'dimensions': dict(zip(DIMENSIONS, values)), 'total': total, 'style_excluded': True}


def get(run_id, *, expose_context=False):
    with db.connect() as c:
        run = c.execute('SELECT * FROM plot_logic_runs WHERE id=?', (int(run_id),)).fetchone()
        samples = db.rows(c.execute('SELECT s.*,p.causality,p.motivation,p.foreshadowing,p.timeline,p.total,p.notes,p.scorer FROM plot_logic_samples s LEFT JOIN plot_logic_scores p ON p.sample_id=s.id WHERE s.run_id=? ORDER BY s.id', (int(run_id),)))
    if not run:
        raise ValueError('评测任务不存在')
    out = dict(run); out['request'] = json.loads(out['request']); out['model_snapshot'] = json.loads(out['model_snapshot']); out['samples'] = [dict(s) for s in samples]
    if not expose_context:
        # The browser may inspect scores and generated candidates, but never
        # receives the sampled public-book fragment, extraction prompt, hash or
        # model call metadata that could identify its source.
        out.pop('source_hash', None)
        out['request'].pop('case_id', None)
        out['request'].pop('context', None)
        out['request'].pop('source_hash', None)
        for sample in out['samples']:
            sample.pop('context_snapshot', None)
            sample.pop('prompt', None)
            sample.pop('model_meta', None)
    return out


def leaderboard(c, candidate=''):
    args = []; where = '1=1'
    if candidate:
        where += ' AND s.candidate_key=?'; args.append(candidate)
    rows = c.execute(f"SELECT s.candidate_key,s.candidate_name,COUNT(p.id) evaluations,AVG(p.total) score,AVG(p.causality) causality,AVG(p.motivation) motivation,AVG(p.foreshadowing) foreshadowing,AVG(p.timeline) timeline FROM plot_logic_samples s JOIN plot_logic_scores p ON p.sample_id=s.id WHERE {where} GROUP BY s.candidate_key,s.candidate_name ORDER BY score DESC,candidate_key", args)
    return {'dimensions': list(DIMENSIONS), 'style_excluded': True, 'scale': '0-5', 'leaderboard': [dict(r) for r in rows]}
