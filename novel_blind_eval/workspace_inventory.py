"""Read-only dashboard counts. Prepared content is not a grant to read it.

Only metadata is copied from the confirmed database; no Drive/model calls,
issuance, source validation scans, or checkpoint writes belong on this path.
"""
from collections import Counter, defaultdict
import json
import sqlite3

from . import arena, db, experiments, llm


def rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args)]


def snapshot(c, participant=None):
    out = {'snapshot_at': db.now(), 'participant': bool(participant)}
    # A broken/migrating category must not erase the other categories or mean 0.
    for name, read in (('standard', _standard), ('human_ai', _human), ('long_form', _long)):
        try:
            out[name] = read(c, participant)
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            out[name] = None
    return out


def _standard(c, pid):
    return dict(
        premises=rows(c, 'SELECT id,text,context,beats,bible,target_chars FROM premises WHERE active=1'),
        excluded=experiments.excluded_premises(c, 'issue'),
        texts=rows(c, "SELECT t.id,t.premise_id,t.variant_id,t.spec FROM texts t "
                   "JOIN variants v ON v.id=t.variant_id JOIN premises p ON p.id=t.premise_id "
                   "WHERE t.active=1 AND t.archived=0 AND p.active=1 AND COALESCE(p.mode,'standard')='standard' "
                   "AND v.kind IN ('prompt','external') AND COALESCE(v.internal,0)=0 AND " + db.pool(c)),
        external={r[0] for r in c.execute("SELECT id FROM variants WHERE kind='external'")},
        revealed=db.revealed_texts(c, pid) if pid else set(),
        used=rows(c, 'SELECT text_a,text_b FROM battles WHERE participant_id=?', (pid,)) if pid else [],
        skips=rows(c, 'SELECT text_a,text_b,premise_id,reason FROM skips WHERE participant_id=?', (pid,)) if pid else [],
        tasks=rows(c, "SELECT j.status,COUNT(*) AS n FROM jobs j JOIN variants v ON v.id=j.variant_id "
                   "WHERE COALESCE(v.internal,0)=0 AND v.kind='prompt' GROUP BY j.status"))


def _human(c, pid):
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('human_ai_plans','human_ai_plan_tasks')")}
    if tables and len(tables) != 2:
        raise ValueError('incomplete inventory plan schema')
    multiple = len(tables) == 2
    # Old inventory is only the default plan after migration. Never sum owners,
    # per-plan audience lists or the recent-50 UI rows to derive global stock.
    plan_link = ("(SELECT it.plan_id FROM human_ai_plan_tasks it WHERE it.task_id=t.id)" if multiple else
                 "(SELECT 'default' FROM human_ai_inventory_tasks it WHERE it.task_id=t.id)")
    plan_counts = c.execute('SELECT COUNT(*),COALESCE(SUM(archived!=0),0) FROM human_ai_plans').fetchone() if multiple else (1, 0)
    return dict(
        plan_mode='multiple' if multiple else 'singleton', plan_count=plan_counts[0], archived_plan_count=plan_counts[1],
        tasks=rows(c, 'SELECT status,COUNT(*) AS n FROM human_ai_tasks GROUP BY status'),
        generated=c.execute('SELECT COUNT(DISTINCT t.case_id) FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id '
                            'WHERE EXISTS(SELECT 1 FROM blind_outputs o WHERE o.case_id=t.case_id AND o.target=t.target '
                            'AND length(trim(o.content))>0)').fetchone()[0],
        heldout=experiments.heldout_books(c),
        ready=rows(c, "SELECT t.id,t.case_id,t.target,t.owner,b.source_id,b.source_hash,b.source_ref,b.source_file_id," + plan_link + " AS plan_id,"
                   "EXISTS(SELECT 1 FROM human_ai_public_fragments f WHERE f.case_id=b.id) AS segmented,"
                   "EXISTS(SELECT 1 FROM texts x JOIN premises p ON p.id=x.premise_id JOIN variants v ON v.id=x.variant_id "
                   "WHERE x.id=b.source_id AND x.active=1 AND x.archived=0 AND p.active=1 AND v.kind='human' "
                   "AND v.status='approved') AS local_live FROM human_ai_tasks t JOIN human_ai_public_tasks pt ON pt.task_id=t.id JOIN blind_cases b ON b.id=t.case_id "
                   "WHERE t.status IN ('ready','claimed') AND b.protocol='public-blind-v1' AND b.request_key NOT LIKE 'plot:%' "
                   "AND t.rowid=(SELECT MIN(x.rowid) FROM human_ai_tasks x WHERE x.case_id=t.case_id AND x.status IN ('ready','claimed')) "
                   "AND EXISTS(SELECT 1 FROM blind_outputs o "
                   "WHERE o.case_id=t.case_id AND o.target=t.target AND length(trim(o.content))>0) "
                   ),
        exposures=rows(c, "SELECT source_id,source_hash,case_id,EXISTS(SELECT 1 FROM human_ai_public_fragments f WHERE f.case_id=e.case_id) AS segmented "
                         "FROM blind_exposures e WHERE participant_id=? UNION ALL "
                         "SELECT text_a,'','',0 FROM issues WHERE participant_id=? UNION ALL SELECT text_b,'','',0 FROM issues WHERE participant_id=?", (pid,pid,pid)) if pid else [],
        pid=pid)


def _long(c, pid):
    # Project JSON fields in SQLite so prompts, chapter prose and model bindings
    # never leave the read snapshot. Invalid historical JSON is counted unknown.
    fields = ('comparison_id', 'turns', 'review_scope', 'split')
    projection = ','.join("json_extract(CASE WHEN json_valid(request) THEN request ELSE '{}' END,'$." + k + "') AS " + k for k in fields)
    return dict(
        runs=rows(c, 'SELECT id,status,json_valid(request) AS valid,' + projection + ' FROM long_context_runs'),
        steps=rows(c, "SELECT run_id,turn FROM long_context_steps WHERE status='succeeded' AND length(trim(response))>0"),
        publications=rows(c, 'SELECT comparison_id,run_ids FROM long_context_publications'),
        stopped={r[0] for r in c.execute("SELECT comparison_id FROM long_context_reviews WHERE enabled=0 OR status IN ('cancelled','closed','needs_review')")},
        issues=rows(c, 'SELECT comparison_id,run_a,run_b,turn,ballot FROM long_context_review_issues WHERE participant=? ORDER BY turn', (pid,)) if pid else [])


def states(items):
    counts = dict.fromkeys(('completed', 'generating', 'failed', 'paused', 'uncertain', 'cancelled', 'unknown'), 0)
    mapping = {'finished': 'completed', 'claimed': 'completed', 'ready': 'completed',
               'running': 'generating', 'queued': 'generating', 'pending': 'generating',
               'budget_wait': 'paused', 'blocked': 'paused'}
    for item in items:
        key = mapping.get(item['status'], item['status'])
        counts[key if key in counts else 'unknown'] += item['n']
    return counts


def pairs(texts, used=()):
    groups = defaultdict(Counter)
    by_id = {t['id']: t for t in texts}
    for t in texts:
        groups[t['premise_id']][t['variant_id']] += 1
    total = sum((sum(g.values()) ** 2 - sum(n*n for n in g.values())) // 2 for g in groups.values())
    for a, b in {tuple(sorted((r['text_a'], r['text_b']))) for r in used}:
        x, y = by_id.get(a), by_id.get(b)
        if x and y and x['premise_id'] == y['premise_id'] and x['variant_id'] != y['variant_id']:
            total -= 1
    return total


def personal(value, signed_in, **extra):
    return dict(state='no_reader' if not signed_in else 'needs_validation' if value is None else 'known',
                available=value if signed_in else None, **extra)


def standard(data, signed_in):
    specs = {p['id']: llm.spec(p) for p in data['premises']}
    texts = [t for t in data['texts'] if t['premise_id'] not in data['excluded'] and
             (t['variant_id'] in data['external'] or t['spec'] == specs.get(t['premise_id']))]
    avoid = {r['premise_id'] for r in data['skips'] if r['reason'] in arena.SKIP_WHOLE_PREMISE}
    mine = [t for t in texts if t['id'] not in data['revealed'] and t['premise_id'] not in avoid]
    return dict(state='ok', articles=len(texts), possible_pairs=pairs(texts), tasks=states(data['tasks']),
                personal=personal(pairs(mine, data['used'] + data['skips']), signed_in,
                                  articles=len(mine) if signed_in else None))


def human(data, signed_in):
    mine = [r for r in data['ready'] if not any(
        e.get('case_id') == r['case_id'] or ((not r.get('segmented') or not e.get('segmented')) and
            (str(e['source_id']) == str(r['source_id']) or e['source_hash'] == r['source_hash']))
        for e in data['exposures'])]
    candidates = [r for r in mine if experiments.book_key(r['source_ref']) not in data['heldout']
                  and (r['source_file_id'] or r['local_live'])]
    public_candidates = [r for r in data['ready'] if experiments.book_key(r['source_ref']) not in data['heldout']
                         and (r['source_file_id'] or r['local_live'])]
    plan = sum(r['plan_id'] is not None for r in data['ready'])
    return dict(state='ok', scope='server_public', prepared=len(data['ready']), generated=data['generated'], plan_prepared=plan,
                available=None if public_candidates else 0, pending_validation=len(public_candidates),
                validation_state='needs_validation' if public_candidates else 'known',
                default_plan_prepared=sum(r['plan_id'] == 'default' for r in data['ready']),
                other_prepared=len(data['ready']) - plan, plan_mode=data['plan_mode'],
                plan_count=data['plan_count'], archived_plan_count=data['archived_plan_count'], tasks=states(data['tasks']),
                personal=personal(None if candidates else 0, signed_in,
                                  prepared=len(mine) if signed_in else None,
                                  pending_validation=len(candidates) if signed_in else None,
                                  reason='source_and_holdout_checked_on_claim'))


def long_form(data, signed_in):
    groups, runs, chapters = defaultdict(list), {}, defaultdict(set)
    for r in data['steps']:
        chapters[r['run_id']].add(r['turn'])
    standalone = invalid = 0
    for r in data['runs']:
        runs[r['id']] = r
        if not r['valid'] or not isinstance(r['comparison_id'], (str, type(None))):
            invalid += 1
        elif r['comparison_id']:
            groups[r['comparison_id']].append(r)
        else:
            standalone += 1

    def complete(r):
        n = r['turns']
        return type(n) is int and n > 0 and len({t for t in chapters[r['id']] if 0 <= t < n}) == n

    def group_state(rs):
        ss = {r['status'] for r in rs}
        if len(rs) < 2 or ss - {'finished', 'queued', 'running', 'failed', 'paused', 'cancelled', 'uncertain'}:
            return 'unknown'
        for s in ('uncertain', 'failed', 'paused', 'cancelled'):
            if s in ss:
                return s
        if ss & {'queued', 'running'}:
            return 'generating'
        return 'completed' if all(complete(r) for r in rs) else 'unknown'

    group_states = states([dict(status=group_state(rs), n=1) for rs in groups.values()])
    issues = defaultdict(list)
    for i in data['issues']:
        issues[i['comparison_id']].append(i)
    candidates, published, malformed = set(), set(), 0

    def available(cid, ids, turn):
        if cid in data['stopped']:
            return False
        rs = [runs.get(i) for i in ids]
        if len(rs) < 2 or any(not r or r['comparison_id'] != cid or r['split'] not in ('training', 'evaluation') for r in rs):
            return False
        return all((r['status'] == 'finished' and complete(r)) if turn == -1 else turn in chapters[r['id']] for r in rs)

    for p in data['publications']:
        cid = p['comparison_id']
        try:
            ids = json.loads(p['run_ids'])
            if not isinstance(ids, list) or len(ids) < 2 or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids):
                raise ValueError('invalid publication')
            if any(i not in runs or runs[i]['comparison_id'] != cid for i in ids):
                raise ValueError('missing version')
        except (ValueError, TypeError):
            malformed += 1
            continue
        published.add(cid)
        prior = issues[cid]
        if prior:
            ids = [prior[0]['run_a'], prior[0]['run_b']]
        answered = {i['turn'] for i in prior}
        turn = 0
        while turn in answered:
            turn += 1
        # An unassigned group may offer several pairs. Count the group once.
        eligible = []
        for rid in ids:
            r = runs.get(rid)
            if not r or type(r['turns']) is not int:
                continue
            t = -1 if r['review_scope'] == 'overall' or turn >= r['turns'] else turn
            if t == -1 and ((r['review_scope'] or 'chapter') == 'chapter' or -1 in answered):
                continue
            if available(cid, [rid, rid], t):
                eligible.append((rid, t))
        if any(n >= 2 for n in Counter(t for _, t in eligible).values()):
            candidates.add(cid)
    for cid, pending in issues.items():
        if any(not i['ballot'] and available(cid, [i['run_a'], i['run_b']], i['turn']) for i in pending):
            candidates.add(cid)
    shared = long_form(dict(data, issues=[]), False) if data['issues'] else None
    return dict(state='ok', scope='server_public', groups=len(groups), versions=len(runs), standalone_versions=standalone,
                available=shared['available'] if shared else None if candidates or malformed or invalid else 0,
                pending_validation=shared['pending_validation'] if shared else len(candidates) if not (malformed or invalid) else None,
                validation_state=shared['validation_state'] if shared else 'needs_validation' if candidates or malformed or invalid else 'known',
                generated_chapters=sum(len(chapters[r]) for r in runs), group_states=group_states,
                version_states=states([dict(status=r['status'], n=1) for r in runs.values()]),
                unknown_versions=invalid, invalid_publications=malformed, published_groups=len(published),
                personal=personal(None if candidates or malformed or invalid else 0, signed_in,
                                  pending_validation=len(candidates) if signed_in and not (malformed or invalid) else None,
                                  reason='source_and_plan_checked_on_entry'))


def response(saved):
    result = dict(schema_version=1, snapshot_at=saved['snapshot_at'], scope='admin_totals_and_session_reader')
    for name, compute in (('standard', standard), ('human_ai', human), ('long_form', long_form)):
        try:
            result[name] = compute(saved[name], saved['participant']) if saved[name] is not None else {'state': 'unavailable'}
        except (ValueError, TypeError, KeyError):
            result[name] = {'state': 'unavailable'}
    return result
