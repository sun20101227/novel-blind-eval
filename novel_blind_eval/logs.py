"""Bounded, payload-free diagnostics. Drive deployments never create log files."""
import logging
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

_lines = deque(maxlen=200)
_lock = threading.Lock()
_entries = {}
_sequence = 0
CAPACITY = 2000
logger = logging.getLogger("novel-blind-eval")


def event(operation, *, error=None, elapsed=None, level=None, status=None,
          job_id=None, variant_id=None, model=None, profile_id=None, stage=None, category=None):
    from . import diagnostics
    global _sequence
    # Accept operation identifiers only, never exception messages, URLs or payloads.
    operation = diagnostics.identifier(operation, 60) or 'unknown'
    number = uuid.uuid4().hex[:12] if error is not None else ""
    level = level if level in ('info', 'warning', 'error') else 'error' if error is not None else 'info'
    text = operation
    if error is not None:
        text += " error=" + number
    if elapsed is not None:
        text += f" elapsed_ms={max(0, int(elapsed * 1000))}"
    entry = diagnostics.detail(category or (diagnostics.category(error, code=status) if error is not None or status and status >= 400 else 'ok'),
                               job_id=job_id, variant_id=variant_id, model=model, profile_id=profile_id,
                               stage=stage, error_id=number, http_status=status or getattr(error, 'code', None),
                               elapsed_ms=max(0, int(elapsed * 1000)) if elapsed is not None else None)
    entry.update(operation=operation, level=level, time=time.time(),
                 timestamp=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
    with _lock:
        _sequence += 1
        entry['cursor'] = _sequence
        _entries[_sequence] = entry
        _entries.pop(_sequence-CAPACITY, None)
        _lines.append(text)
    logger.log({'info': logging.INFO, 'warning': logging.WARNING, 'error': logging.ERROR}[level], text)
    return number


def query(params=None):
    """Incremental bounded scan. No database, disk or provider data is read."""
    params = params or {}
    def value(key, default=None):
        val = params.get(key, default)
        return val[0] if isinstance(val, list) and val else val
    try:
        limit = max(1, min(500 if value('export') == '1' else 100, int(value('limit', 100))))
        after = int(value('after')) if value('after') is not None else None
        since, until = float(value('since', 0)), float(value('until', float('inf')))
        job_id = int(value('job_id')) if value('job_id') else None
    except (ValueError, TypeError, OverflowError):
        raise ValueError('日志筛选参数无效') from None
    if after is not None and after < 0:
        raise ValueError('日志游标无效')
    level, error_id = value('level', ''), value('error_id', '')
    if level not in ('', 'info', 'warning', 'error'):
        raise ValueError('日志级别无效')
    with _lock:
        first = max(1, _sequence-CAPACITY+1)
        reset = after is not None and after > _sequence
        cursor = first-1 if after is None or reset else max(first-1, after)
        dropped = after is not None and after < first-1
        end = min(_sequence, cursor+500)
        rows = []
        while cursor < end and len(rows) < limit:
            cursor += 1
            e = _entries.get(cursor)
            if e and (not level or e['level'] == level) and since <= e['time'] <= until and (job_id is None or e.get('job_id') == job_id) and (not error_id or e.get('error_id') == error_id):
                rows.append(dict(e))
        return dict(entries=rows, next_cursor=cursor, has_more=cursor < _sequence,
                    dropped=dropped, reset=reset, capacity=CAPACITY)


def tail(n=200):
    with _lock:
        return list(_lines)[-min(200, max(1, n)):]


def recent(n=100):
    """Return the newest bounded structured entries for dashboard snapshots."""
    with _lock:
        first = max(1, _sequence - CAPACITY + 1)
        start = max(first, _sequence - min(500, max(1, n)) + 1)
        return [dict(_entries[cursor]) for cursor in range(start, _sequence + 1)
                if cursor in _entries]


def setup():
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
