"""Versioned public source reservations; historical case/call identities are immutable."""
import hashlib
import unicodedata

from . import auth, experiments, textutil

UNKNOWN = '__unknown__'
SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_public_fragments(
 case_id TEXT PRIMARY KEY, book_key TEXT NOT NULL, chapter_key TEXT NOT NULL,
 unit_hash TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
 fragment_hash TEXT NOT NULL UNIQUE, genre TEXT NOT NULL, coordinate_version INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ix_public_fragment_book ON human_ai_public_fragments(book_key,chapter_key,start,end);
CREATE INDEX IF NOT EXISTS ix_public_fragment_unit ON human_ai_public_fragments(unit_hash,start,end);
"""


def genre(value):
    return unicodedata.normalize('NFKC', str(value or '')).strip().casefold() or UNKNOWN


def book(value):
    value = experiments.book_key(value)
    return value[:-4] if value.endswith('.txt') else value


def normalize(value):
    return value.replace('\r\n', '\n').replace('\r', '\n')


def sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def pieces(content, maximum):
    """Stable nonoverlapping cells. Offsets include original normalized whitespace."""
    content = normalize(content)
    for start in range(0, len(content), maximum):
        raw = content[start:start + maximum]
        text = raw.strip()
        if textutil.nchars(text) >= 200:
            begin = start + len(raw) - len(raw.lstrip())
            yield begin, text


def identity(source_ref, chapter, content, start, fragment, *, source_genre=None):
    return dict(book_key=book(source_ref), chapter_key=str(chapter), unit_hash=sha(normalize(content)),
                start=start, end=start + len(fragment), fragment_hash=sha(fragment),
                genre=genre(source_genre), coordinate_version=1)


def legacy_books(c):
    return legacy_locks(c)[0]


def legacy_locks(c):
    rows = c.execute('SELECT source_ref,source_id,source_hash FROM blind_cases b WHERE protocol=? '
                     'AND NOT EXISTS(SELECT 1 FROM human_ai_public_fragments f WHERE f.case_id=b.id)', ('public-blind-v1',)).fetchall()
    return ({book(r['source_ref']) for r in rows}, {str(r['source_id']) for r in rows}, {r['source_hash'] for r in rows})


def available(c, item, source_id, source_hash, *, legacy=None):
    # Unknown and other old cases without reliable coordinates remain whole-book locks.
    books, ids, hashes = legacy if legacy is not None else legacy_locks(c)
    if item['book_key'] in books or str(source_id) in ids or source_hash in hashes:
        return False
    return not c.execute('SELECT 1 FROM human_ai_public_fragments WHERE fragment_hash=? OR '
                         '(book_key=? AND chapter_key=? AND (unit_hash!=? OR (start<? AND end>?))) OR '
                         '(unit_hash=? AND start<? AND end>?) LIMIT 1',
                         (item['fragment_hash'], item['book_key'], item['chapter_key'], item['unit_hash'],
                          item['end'], item['start'], item['unit_hash'], item['end'], item['start'])).fetchone()


def reserve(c, cid, item, source_id, source_hash):
    if not available(c, item, source_id, source_hash):
        raise auth.AuthError('公共书库片段已被预留或存在历史整书锁定', 409)
    c.execute('INSERT INTO human_ai_public_fragments VALUES(?,?,?,?,?,?,?,?,?)',
              (cid, item['book_key'], item['chapter_key'], item['unit_hash'], item['start'], item['end'],
               item['fragment_hash'], item['genre'], item['coordinate_version']))


def metadata(c):
    """No source bodies or remote calls: candidate counts are deliberately unconfirmed."""
    from . import config
    locks = legacy_books(c)
    rows = c.execute("SELECT p.source,p.genre FROM texts t JOIN variants v ON v.id=t.variant_id "
                     "JOIN premises p ON p.id=t.premise_id WHERE t.active=1 AND t.archived=0 AND p.active=1 "
                     "AND p.mode='standard' AND v.kind='human' AND v.status='approved'").fetchall()
    heldout = experiments.heldout_books(c)
    eligible = [r for r in rows if r['source'] and book(r['source']) not in locks
                and experiments.book_key(r['source']) not in heldout]
    remote = config.STORAGE_BACKEND == 'drive'
    return dict(available=None if remote or eligible else 0, known_candidates=len(eligible),
                legacy_book_lock=len(locks), eligibility='unknown' if remote or eligible else 'known',
                reason='remote_not_scanned' if remote else 'needs_validation' if eligible else 'no_local_candidates')
