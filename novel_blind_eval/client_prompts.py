"""Bounded public projections of active formal releases, never evaluation data."""
import hashlib
import json

from . import db
from .client_auth import SCOPE, require

MAX_ITEMS = 128
MAX_CONTENT = 64 * 1024
MAX_RESPONSE = 1024 * 1024
FIELDS = ('system_prompt', 'pre_steps', 'final_prefix', 'post_steps')


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def snapshot(c, account_id, revision=''):
    # One read transaction ensures rollback/superseding cannot split the view.
    c.execute('BEGIN')
    try:
        return _snapshot(c, account_id, revision)
    finally:
        c.rollback()


def _snapshot(c, account_id, revision):
    rows = c.execute("SELECT r.id,r.variant_id,r.version,r.released_at,v.name,"
                     "(SELECT MAX(x.rolled_back_at) FROM evolution_releases x WHERE x.previous_release_id=r.id) AS restored_at,"
                     + ','.join('length(CAST(v.' + field + ' AS BLOB)) AS bytes_' + field for field in FIELDS) +
                     " FROM evolution_releases r JOIN variants v ON v.id=r.variant_id "
                     "JOIN evolution_candidates ec ON ec.id=r.candidate_id "
                     "WHERE r.status='active' AND ec.status='published' AND v.kind='prompt' "
                     "AND v.status='approved' AND COALESCE(v.internal,0)=0 ORDER BY r.id LIMIT ?",
                     (MAX_ITEMS + 1,)).fetchall()
    require(len(rows) <= MAX_ITEMS, 'sync_unavailable', 503)
    items = []
    for row in rows:
        require(sum(row['bytes_' + field] or 0 for field in FIELDS) <= MAX_CONTENT and
                len(row['name'].encode('utf-8')) <= 256 and len(row['version']) <= 128, 'sync_unavailable', 503)
        values = c.execute('SELECT ' + ','.join(FIELDS) + ' FROM variants WHERE id=?', (row['variant_id'],)).fetchone()
        content = dict(values)
        for field in ('pre_steps', 'post_steps'):
            try:
                steps = json.loads(content[field])
            except (ValueError, TypeError):
                require(False, 'sync_unavailable', 503)
            require(isinstance(steps, list) and len(steps) <= 20 and all(isinstance(step, str) for step in steps),
                    'sync_unavailable', 503)
            content[field] = steps
        require(all(isinstance(content[field], str) for field in ('system_prompt', 'final_prefix')), 'sync_unavailable', 503)
        text = encode(content)
        require(len(text.encode('utf-8')) <= MAX_CONTENT, 'sync_unavailable', 503)
        items.append(dict(id='evolution-release:' + str(row['id']), version=row['version'], title=row['name'],
                          content=text, content_sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(),
                          published_at=row['released_at'], updated_at=max(row['released_at'], row['restored_at'] or ''),
                          source=dict(kind='evolution_release', release_id=row['id'], variant_id=row['variant_id']),
                          format='nbe-prompt-v1'))
    digest = hashlib.sha256(encode(dict(database_id=db.get_meta(c, 'database_id'), account_id=account_id, items=items)).encode('utf-8')).hexdigest()
    result = dict(protocol=1, account_id=account_id, scope=SCOPE, revision=digest,
                  unchanged=False, mode='replace', items=items)
    # Match Handler.send_json's encoding, including whitespace, before delivery.
    require(len(json.dumps(result, ensure_ascii=False).encode('utf-8')) <= MAX_RESPONSE, 'sync_unavailable', 503)
    if revision == digest:
        result.update(unchanged=True, items=[])
    return result
