"""Read-only adapters for frozen human feedback; no schema or route ownership."""
import hashlib
import json

from . import db, experiments, llm, models

DIMENSIONS = ('causality', 'motivation', 'foreshadowing', 'timeline')
TRAINING = ('training', 'development')


def decoded(value, default=None):
    try:
        return json.loads(value or '{}')
    except (TypeError, ValueError):
        return {} if default is None else default


def record(kind, key, task, notes, score, participant, provenance, **ids):
    value = dict(source_kind=kind, feedback_id=str(key), **provenance)
    digest = hashlib.sha256(models.encode([value, task, notes, score]).encode()).hexdigest()
    return dict(input_text=task[:4000], target_notes=notes[:3000], source_hash=digest,
                participant_id=participant, human_score=score, provenance=value,
                premise_id=ids.get('premise_id'), text_id=ids.get('text_id'), judgment_id=ids.get('judgment_id'))


def holdout_material(c):
    """Cross-module source fingerprints, including whole books already sealed."""
    from .evolution import holdout_books
    books = experiments.heldout_books(c) | holdout_books(c)
    material = {r[0] for r in c.execute("SELECT e.input_text FROM evolution_cases e JOIN evolution_datasets d ON d.id=e.dataset_id WHERE d.source='holdout'")}
    for row in c.execute('SELECT * FROM premises'):
        if experiments.book_key(row['source']) not in books:
            continue
        p = dict(row)
        material.update(p.get(k) or '' for k in ('text', 'context', 'beats', 'bible'))
        material.add(llm.task_message(p))
        material.update(value for t in c.execute('SELECT content,full_content FROM texts WHERE premise_id=?', (p['id'],)) for value in t)
    for r in c.execute("SELECT request FROM long_context_runs WHERE json_valid(request) AND COALESCE(json_extract(request,'$.split'),'evaluation')!='training'"):
        request = decoded(r[0])
        if not isinstance(request, dict):
            continue
        source = request.get('source')
        if isinstance(source, str):
            material.add(source)
        references = request.get('reference_chapters')
        if isinstance(references, list):
            # Only chapter strings are material; legacy/malformed fields must
            # neither crash collection nor turn a string into single letters.
            material.update(text for text in references if isinstance(text, str))
    material = {str(value).strip() for value in material if value}
    hashes = {hashlib.sha256(value.encode()).hexdigest() for value in material}
    # Other channels (public-blind) use canonical JSON hashes for source bodies.
    hashes |= {hashlib.sha256(models.encode(value).encode()).hexdigest() for value in material}
    return hashes, material


def intersects_holdout(protected, source_digest, *contents):
    hashes, material = protected
    if source_digest and source_digest in hashes:
        return True
    def strings(value, depth=0):
        if depth > 12:
            return
        if isinstance(value, str):
            yield value
            try:
                nested = json.loads(value)
            except (ValueError, TypeError):
                return
            if isinstance(nested, (dict, list)):
                yield from strings(nested, depth + 1)
        elif isinstance(value, (dict, list)):
            for child in value.values() if isinstance(value, dict) else value:
                yield from strings(child, depth + 1)
    for text in strings(list(contents)):
        if not isinstance(text, str):
            continue
        if text.strip() in material:
            return True
        # Match embedded/concatenated sealed prose as well as exact source digests.
        flattened = ''.join(text.split())
        if any(''.join(part.split()) in flattened for part in material if len(''.join(part.split())) >= 8):
            return True
    return False


def long_context(c, purpose='training', maximum=20):
    """Use the review owner's persisted contract, including both anonymous sides."""
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {'long_context_runs', 'long_context_steps', 'long_context_review_issues',
                'long_context_reader_scores', 'long_context_publications'}
    if not required <= tables:
        return []
    # Even a corrupt/legacy cross-split experiment cannot leak an evaluation source.
    evaluation_sources = {r[0] for r in c.execute("SELECT source_digest FROM long_context_runs WHERE json_valid(request) AND COALESCE(json_extract(request,'$.split'),'evaluation')!='training'")}
    protected = holdout_material(c) if purpose == 'training' else None
    rows = c.execute('''SELECT s.*,i.participant,i.comparison_id,i.run_a,i.run_b,i.ballot,
        r.request,r.source_digest,r.model_snapshot,p.run_ids,step.response,step.context_snapshot,
        peer.request peer_request,peer.source_digest peer_digest
        FROM long_context_reader_scores s
        JOIN long_context_review_issues i ON i.id=s.issue_id AND i.turn=s.turn
        JOIN long_context_runs r ON r.id=s.run_id
        JOIN long_context_runs peer ON peer.id=CASE WHEN s.run_id=i.run_a THEN i.run_b ELSE i.run_a END
        JOIN long_context_publications p ON p.comparison_id=i.comparison_id
        JOIN long_context_steps step ON step.run_id=s.run_id AND step.turn=s.turn
        WHERE i.ballot!='' AND i.voted_at IS NOT NULL AND s.run_id IN (i.run_a,i.run_b)
          AND step.status='succeeded' ORDER BY i.voted_at DESC,i.id,s.run_id LIMIT ?''', (maximum * 8,))
    out = []
    for row in rows:
        req, peer = decoded(row['request']), decoded(row['peer_request'])
        if req.get('split', 'evaluation') != purpose or peer.get('split', 'evaluation') != purpose:
            continue
        if purpose == 'training' and row['source_digest'] in evaluation_sources:
            continue
        if purpose == 'training' and intersects_holdout(protected, row['source_digest'], req.get('source'), req.get('task'), row['context_snapshot'], row['response']):
            continue
        if not row['source_digest'] or row['source_digest'] != row['peer_digest']:
            continue
        if req.get('comparison_id') != row['comparison_id'] or peer.get('comparison_id') != row['comparison_id']:
            continue
        if req.get('model_snapshot') != peer.get('model_snapshot') or not req.get('strategy'):
            continue
        if not {row['run_a'], row['run_b']} <= set(decoded(row['run_ids'], [])):
            continue
        scores = {d: row[d] for d in DIMENSIONS}
        if any(type(s) is not int or not 0 <= s <= 5 for s in scores.values()):
            continue
        side = 'a' if row['run_id'] == row['run_a'] else 'b'
        if decoded(row['ballot']).get(side) != scores:
            continue
        task = str(req.get('task') or '续写并保持人物、因果、伏笔和时间线一致。')
        # Raw holdout prose is never returned, including for evaluation summaries.
        notes = models.encode({'reader_scores': scores})
        if purpose == 'training':
            task += '\n开发章节上下文：\n' + row['context_snapshot'][-1800:]
            notes += '\n被评章节：\n' + row['response'][:1800]
        out.append(record('long_context_reader', f"{row['issue_id']}:{row['run_id']}", task if purpose == 'training' else '',
                          notes, sum(scores.values()) / 4, row['participant'],
                          dict(experiment_id=row['comparison_id'], run_id=row['run_id'], chapter=row['turn'] + 1,
                               model_snapshot=decoded(row['model_snapshot']), strategy=req['strategy'],
                               strategy_version=req.get('strategy_version'),
                               strategy_fingerprint=hashlib.sha256(models.encode({k:req.get(k) for k in ('strategy','strategy_config','context_limit','schema_version')}).encode()).hexdigest(),
                               source_digest=row['source_digest'], split=req.get('split', 'evaluation'), dimensions=scores)))
        if len(out) >= maximum:
            break
    return out


def standard(c, maximum, excluded):
    rows = c.execute('''SELECT j.*,t.premise_id,t.variant_id,t.generation,p.text task,p.source,p.genre
        FROM judgments j JOIN texts t ON t.id=j.text_id JOIN variants v ON v.id=t.variant_id
        JOIN premises p ON p.id=t.premise_id WHERE j.fast=0 AND j.quality_source='issued-v1'
        AND j.split IN ('development','training') AND t.archived=0 AND v.internal=0 AND v.kind='prompt'
        AND p.mode='standard' ORDER BY j.id DESC LIMIT ?''', (maximum * 4,))
    out = []
    for r in rows:
        if experiments.book_key(r['source']) in excluded or r['read'] not in (-1, 0, 1):
            continue
        out.append(record('standard_judgment', r['id'], r['task'], models.encode(dict(read=r['read'], human_guess=r['human'], comment=r['comment'], tags=decoded(r['tags']))),
                          (r['read'] + 1) * 2.5, r['participant_id'],
                          dict(experiment_id=r['batch_id'], split=r['split'], source_ref=r['source'], variant_id=r['variant_id'],
                               generation=decoded(r['generation']), stratum=r['genre'] + ':standard'),
                          premise_id=r['premise_id'], text_id=r['text_id'], judgment_id=r['id']))
    return out[:maximum]


def battles(c, maximum, excluded):
    """Public human/AI requires the public protocol and a frozen development split."""
    target = 'bc.target' if 'target' in {r[1] for r in c.execute('PRAGMA table_info(blind_cases)')} else "''"
    rows = c.execute(f'''SELECT b.*,p.mode,p.source,p.text task,bc.id case_id,bc.protocol,bc.source_hash,
        bc.source_ref,bc.hidden_prompt,bc.generator,{target} generation_target,bc.prompt_version,bc.context_version
        FROM battles b JOIN premises p ON p.id=b.premise_id
        LEFT JOIN blind_battles bb ON bb.participant_id=b.participant_id AND bb.premise_id=b.premise_id
             AND bb.text_a=b.text_a AND bb.text_b=b.text_b
        LEFT JOIN blind_cases bc ON bc.id=bb.case_id
        WHERE b.fast=0 AND b.quality_source='issued-v1' AND b.split IN ('development','training')
        ORDER BY b.id DESC LIMIT ?''', (maximum * 4,))
    out = []
    for r in rows:
        public = r['mode'] == 'human_ai'
        if public and (not r['case_id'] or r['protocol'] != 'public-blind-v1'):
            continue
        source = r['source_ref'] if public else r['source']
        if experiments.book_key(source) in excluded:
            continue
        for side in ('a', 'b'):
            t = c.execute('SELECT t.*,v.kind FROM texts t JOIN variants v ON v.id=t.variant_id WHERE t.id=? AND t.archived=0', (r['text_' + side],)).fetchone()
            if not t or t['kind'] != 'prompt':
                continue
            score = 2.5 if r['winner'] == 'tie' else 5 if r['winner'] == side else 0
            out.append(record('public_human_ai' if public else 'standard_battle', f"{r['id']}:{side}",
                              r['hidden_prompt'] if public else r['task'],
                              models.encode(dict(winner=r['winner'], evaluated_side=side, comment=r['comment'])) + '\n被评正文：\n' + t['content'][:1800],
                              score, r['participant_id'],
                              dict(experiment_id=r['case_id'] if public else r['batch_id'], split=r['split'], source_ref=source,
                                   source_digest=r['source_hash'] if public else None, variant_id=t['variant_id'],
                                   model_snapshot=decoded(r['generation_target'] or r['generator']) if public else decoded(t['generation']),
                                   strategy_version=r['prompt_version'] if public else None, context_version=r['context_version'] if public else None),
                              premise_id=r['premise_id'], text_id=t['id']))
    return out[:maximum]


def collect(c, maximum=20):
    from .evolution import holdout_books
    excluded = experiments.heldout_books(c) | holdout_books(c)
    groups = [long_context(c, maximum=maximum), battles(c, maximum, excluded), standard(c, maximum, excluded)]
    # Round-robin sources so a busy standard-mode queue cannot starve long feedback.
    protected = holdout_material(c)
    return [group[i] for i in range(max(map(len, groups), default=0)) for group in groups if i < len(group)
            and not intersects_holdout(protected, group[i]['provenance'].get('source_digest'), group[i]['input_text'], group[i]['target_notes'])][:maximum]
