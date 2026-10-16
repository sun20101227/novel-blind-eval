"""Public human/AI stock metadata. Account and provider records never migrate here."""
import json
import time
from datetime import datetime

from . import db, public_fragments, inventory_quotas

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_public_tasks(
 task_id TEXT PRIMARY KEY, origin TEXT NOT NULL, admitted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS human_ai_public_issues(
 case_id TEXT NOT NULL, participant_id TEXT NOT NULL, text_a INTEGER NOT NULL, text_b INTEGER NOT NULL,
 PRIMARY KEY(case_id,participant_id));
""" + public_fragments.SCHEMA + inventory_quotas.SCHEMA
SERVER_OWNER = 'server-public-inventory'
HEALTHY_PENDING = "('queued','running','budget_wait')"
DAILY_ATTEMPTS = 20


def contains(c, task_id):
    return bool(c.execute('SELECT 1 FROM human_ai_public_tasks WHERE task_id=?', (task_id,)).fetchone())


def register(c, task_id, origin):
    c.execute('INSERT OR IGNORE INTO human_ai_public_tasks VALUES(?,?,?)', (task_id, origin, db.now()))


def migrate(c):
    # Only this protocol was server-selected from authorized public books.
    # Blank queued tasks have no prose. Arbitrary cases/drafts are not published.
    from . import blind_protocol as blind, human_ai_tasks as tasks
    for case in c.execute("SELECT * FROM blind_cases WHERE protocol=? AND request_key NOT LIKE 'plot:%' AND NOT EXISTS "
                          '(SELECT 1 FROM plot_logic_blind_runs p WHERE p.case_id=blind_cases.id) AND NOT EXISTS '
                          '(SELECT 1 FROM human_ai_tasks t WHERE t.case_id=blind_cases.id)', (blind.VERSION,)).fetchall():
        try:
            target = json.loads(case['target'] or case['generator'])
        except (TypeError, ValueError):
            continue
        if isinstance(target, dict):
            tasks.adopt(c, case, target)
    c.execute("INSERT OR IGNORE INTO human_ai_public_tasks SELECT t.id,'legacy','' FROM human_ai_tasks t "
              "LEFT JOIN blind_cases b ON b.id=t.case_id WHERE t.case_id='' OR (b.protocol=? "
              "AND b.request_key NOT LIKE 'plot:%' AND NOT EXISTS (SELECT 1 FROM plot_logic_blind_runs r WHERE r.case_id=b.id))", (blind.VERSION,))
    c.execute('INSERT OR IGNORE INTO human_ai_public_issues SELECT b.case_id,b.participant_id,b.text_a,b.text_b '
              'FROM blind_battles b JOIN human_ai_tasks t ON t.case_id=b.case_id '
              'JOIN human_ai_public_tasks p ON p.task_id=t.id')
    inventory_quotas.migrate(c)


def reserved(c, source_hash):
    # Includes failed and unknown cases: automatic supply can select different
    # material but never changes identity to retry a previously charged source.
    from . import blind_protocol as blind
    return bool(c.execute('SELECT 1 FROM blind_cases WHERE protocol=? AND source_hash=? LIMIT 1',
                          (blind.VERSION, source_hash)).fetchone())


def candidates(c, participant=None, *, validate=True):
    from . import auth, blind_protocol as blind, experiments, human_ai_tasks as tasks
    result, seen = [], set()
    heldout = experiments.heldout_books(c)
    for row in c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                         "WHERE t.status IN ('ready','claimed') AND EXISTS(SELECT 1 FROM blind_outputs o "
                         "WHERE o.case_id=t.case_id AND o.target=t.target AND length(trim(o.content))>0) "
                         "ORDER BY t.created_at,t.id"):
        if row['case_id'] in seen:
            continue
        case = c.execute('SELECT * FROM blind_cases WHERE id=?', (row['case_id'],)).fetchone()
        if not case or case['protocol'] != blind.VERSION:
            continue
        if participant and not blind.unseen(c, participant, case):
            continue
        if experiments.book_key(case['source_ref']) in heldout:
            continue
        if not case['source_file_id'] and not c.execute("SELECT 1 FROM texts t JOIN premises p ON p.id=t.premise_id JOIN variants v ON v.id=t.variant_id "
                                                       "WHERE t.id=? AND t.active=1 AND t.archived=0 AND p.active=1 AND v.kind='human' AND v.status='approved'", (case['source_id'],)).fetchone():
            continue
        try:
            if validate:
                tasks.validate_source(c, row)
        except auth.AuthError:
            continue
        seen.add(row['case_id'])
        result.append(dict(row, source_file_id=case['source_file_id']))
    return result


def summary(c, participant=None):
    counts = dict(c.execute('SELECT t.status,COUNT(*) FROM human_ai_tasks t JOIN human_ai_public_tasks p '
                            'ON p.task_id=t.id GROUP BY t.status'))
    ready = candidates(c, validate=False)
    generated = c.execute('SELECT COUNT(DISTINCT t.case_id) FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id '
                          'WHERE EXISTS(SELECT 1 FROM blind_outputs o WHERE o.case_id=t.case_id AND o.target=t.target '
                          'AND length(trim(o.content))>0)').fetchone()[0]
    pending = sum(counts.get(s, 0) for s in ('queued', 'running', 'budget_wait'))
    mine = candidates(c, participant, validate=False) if participant else []
    return dict(scope='server_public', generated=generated, prepared=len(ready),
                available=None if ready else 0, pending_validation=len(ready),
                validation_state='needs_validation' if ready else 'known',
                generating=counts.get('queued', 0) + counts.get('running', 0),
                reserved=pending, healthy_reserved=len(ready) + pending,
                failed=counts.get('failed', 0), uncertain=counts.get('uncertain', 0),
                budget_wait=counts.get('budget_wait', 0), cancelled=counts.get('cancelled', 0),
                personal_prepared=len(mine) if participant else None)


def admission(c, plan_id=None):
    """Bound failures without treating historical failures as occupied stock."""
    sql = ('SELECT t.status,t.updated_at,p.admitted_at FROM human_ai_public_tasks p '
           'JOIN human_ai_tasks t ON t.id=p.task_id ')
    args = ()
    if plan_id:
        sql += 'JOIN human_ai_plan_tasks n ON n.task_id=t.id WHERE n.plan_id=? AND '
        args = (plan_id,)
    else:
        sql += 'WHERE '
    sql += "p.origin!='legacy' AND p.admitted_at>=? ORDER BY p.admitted_at DESC,t.rowid DESC"
    rows = c.execute(sql, (*args, db.now()[:10])).fetchall()
    if len(rows) >= DAILY_ATTEMPTS:
        return dict(reason='attempt_limit', retry_at=None)
    failures = []
    for row in rows:
        if row['status'] not in ('failed', 'uncertain'):
            break
        failures.append(row)
    if failures:
        delay = min(3600, 60 * 2 ** min(len(failures) - 1, 6))
        retry = datetime.fromisoformat(failures[0]['updated_at']).timestamp() + delay
        if time.time() < retry:
            return dict(reason='failure_backoff', retry_at=retry)
    return dict(reason='', retry_at=None)
