"""TXT originals live only in Drive; uploads/readback stay in memory."""
import hashlib
import json
import re
import threading
from pathlib import Path

from . import auth, cloud, db, drive, novel

_upload_lock = threading.Lock()
MAX_BYTES = 16 * 1024 * 1024


def actor(user=None, source='system'):
    return dict(uploader_id=user['participant_id'] if user else '',
                uploader_user_id=str(user['id']) if user else '',
                uploader_name=user['username'] if user else '', upload_source=source)


def describe(item):
    props = item.get('appProperties', {})
    uploader = dict(user_id=int(props['uploader_user_id']) if props.get('uploader_user_id', '').isdigit() else None,
                    username=props.get('uploader_name', ''), source=props.get('upload_source', 'legacy_unknown'))
    for key in ('source_id', 'source_item_id', 'source_name'):
        if props.get(key):
            uploader[key] = props[key]
    return dict(id=item['id'], name=item['name'], size=item.get('size'),
                sha256=props.get('sha256', ''), uploaded_at=props.get('uploaded_at', ''),
                uploader=uploader)


def public_describe(item):
    """Allowlist reader-visible fields; provenance is for administrators only."""
    return dict(id=item['id'], name=item['name'], size=item.get('size'))


def public_upload_response(item):
    result = public_describe(item)
    if 'existing' in item:
        result['existing'] = bool(item['existing'])
    return result


def upload(name, raw, *, uploader=None, authorize=None):
    name = Path(str(name).replace('\\', '/')).name[:200]
    if not name.lower().endswith('.txt') or not raw or len(raw) > MAX_BYTES:
        raise ValueError('请选择不超过 16 MiB 的小说 TXT 文件')
    digest = hashlib.sha256(raw).hexdigest()
    uploader = uploader or actor()
    cloud.store.begin_task()
    try:
        with _upload_lock:
            if authorize:
                authorize()  # Recheck after queueing, before external writes; no DB lock during Drive I/O.
            client = cloud.store.client
            for item in client.raw_by_hash(digest):
                props = item.get('appProperties', {})
                if props.get('uploader_id', '') != uploader['uploader_id']:
                    continue  # Keep each owner's attribution even though reading is shared.
                if not uploader['uploader_id'] and props.get('upload_source', 'system') != uploader['upload_source']:
                    continue
                if hashlib.sha256(client.read_file(item['id'], ('raw',))).hexdigest() == digest:
                    return dict(describe(item), sha256=digest, existing=True)
                raise drive.DriveError('已有原文件校验失败，请在云盘中检查文件后重试')
            properties = dict(uploader, sha256=digest, uploaded_at=db.now())
            item = client.create(name, raw, 'raw', properties=properties)
            received = client.read_file(item['id'], ('raw',))
            if hashlib.sha256(received).hexdigest() != digest:
                raise drive.DriveError('云盘原文件校验失败，请勿开始导入，重新上传后再试')
            return dict(describe(dict(item, appProperties=properties, size=len(raw))), sha256=digest, existing=False)
    finally:
        cloud.store.end_task()


def reconcile_original(name, *, digest, size, uploader, authorize, before_create, raw=None):
    """Download recovery: verify first, and create only with durable permission.

    Caller owns a Store task permit. The shared upload lock serializes this with
    ordinary uploads. An empty lookup is NEVER permission to replay a write.
    """
    with _upload_lock:
        authorize()
        client = cloud.store.client

        def verified(item):
            item = client.file_info(item['id'], ('raw',))
            props = item.get('appProperties', {})
            if any(props.get(k, '') != v for k, v in uploader.items()):
                return None
            if props.get('sha256') != digest:
                return None
            if item.get('size') is not None and int(item['size']) != size:
                raise drive.DriveError('云盘原文件大小校验失败')
            content = client.read_file(item['id'], ('raw',))
            if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
                raise drive.DriveError('云盘原文件摘要校验失败')
            return dict(describe(item), sha256=digest)

        for item in client.raw_by_hash(digest):
            found = verified(item)
            if found:
                authorize()
                return found
        if raw is None:
            return None
        if not 0 < len(raw) <= MAX_BYTES or len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('下载缓存校验失败')
        # The callback commits the intent, then rechecks pause/identity. A lost
        # commit receipt aborts here before create; future searches stay safe.
        if not before_create():
            return None
        item = client.create(name, raw, 'raw', properties=dict(uploader, sha256=digest, uploaded_at=db.now()))
        return verified(item)


def _is_shared(item):
    props = item.get('appProperties', {})
    try:
        if item.get('size') is not None and not 0 < int(item['size']) <= MAX_BYTES:
            return False
    except (TypeError, ValueError):
        return False
    # Upload provenance is audit data, not a sharing permission. The same
    # raw-TXT contract applies to readers, admins, downloads and older uploads.
    return (props.get('kind') == 'raw' and str(item.get('name', '')).lower().endswith('.txt')
            and not item.get('trashed') and props.get('visibility', 'public') == 'public'
            and props.get('source_kind', 'human') == 'human')


def shared_book_keys(c, item):
    from . import experiments
    sources = [Path(item.get('name', '')).stem, item.get('appProperties', {}).get('source_id', '')]
    sources.extend(row[0] for row in c.execute('SELECT source FROM premises WHERE source_file_id=?', (item['id'],)))
    sources.extend(row[0] for row in c.execute('SELECT source_id FROM automation_inputs WHERE file_id=?', (item['id'],)))
    return {experiments.book_key(source) for source in sources if source}


def _shared_allowed(c, item):
    from . import experiments
    if not _is_shared(item) or shared_book_keys(c, item) & experiments.heldout_books(c):
        return False
    # Historical automated uploads did not copy source_kind to Drive. Do not
    # mislabel known AI text (or incomplete automation uploads) as human prose.
    if item.get('appProperties', {}).get('upload_source') == 'automation':
        rows = c.execute('SELECT options FROM automation_inputs WHERE file_id=?', (item['id'],)).fetchall()
        if not rows:
            return False
        try:
            if any(json.loads(row[0]).get('source_kind') != 'human' for row in rows):
                return False
        except (ValueError, TypeError, AttributeError):
            return False
    return True


def shared_allowed(item):
    """Return whether a Drive raw book is eligible for public blind tests."""
    with db.read() as c:
        return _shared_allowed(c, item)


def random_shared_fragment(seed, minimum=200, maximum=None, eligible=None):
    """Choose a reproducible eligible chapter while keeping source metadata internal."""
    from . import human_ai_library, llm
    maximum = maximum or llm.human_ai_max_chars()
    cloud.store.begin_task()
    try:
        page, items = '', []
        for _ in range(200):
            result = cloud.store.client.books_page(page, shared=True)
            items.extend(item for item in result.get('files', []) if shared_allowed(item))
            page = result.get('nextPageToken', '')
            if not page:
                break
        if not items:
            raise auth.AuthError('公共书库暂时没有可盲测的小说片段', 409)
        import random
        rng = random.Random(int(seed))
        rng.shuffle(items)
        for item in items:
            if int(item.get('size') or 0) > MAX_BYTES:
                continue
            try:
                name, raw = read(item['id'], shared=True)
            except (ValueError, drive.DriveError, auth.AuthError):
                continue
            chapters = human_ai_library.chapters(novel.decode(raw))
            rng.shuffle(chapters)
            for title, content in chapters:
                text = content.strip()
                n = len(''.join(text.split()))
                if n >= minimum:
                    if len(text) > maximum:
                        start = rng.randrange(len(text) - maximum + 1)
                        text = text[start:start + maximum].strip()
                    if len(''.join(text.split())) < minimum:
                        continue
                    props = item.get('appProperties', {})
                    sample = dict(content=text, file_id=item['id'], name=name,
                                source_hash=hashlib.sha256(raw).hexdigest(),
                                uploader_id=props.get('uploader_user_id', ''),
                                uploader_name=props.get('uploader_name', ''), seed=int(seed), item=item)
                    if eligible is None or eligible(sample):
                        return sample
        raise auth.AuthError('公共书库暂无符合长度要求的片段', 409)
    finally:
        cloud.store.end_task()


def read(file_id, *, owner=None, shared=False):
    if owner is not None and shared:
        raise auth.AuthError('书库筛选条件不正确', 400)
    cloud.store.begin_task()
    try:
        client = cloud.store.client
        item = client.file_info(file_id, ('raw',))
        if owner is not None and item.get('appProperties', {}).get('uploader_id') != owner:
            raise auth.AuthError('没有这个上传文件', 404)
        if shared and not shared_allowed(item):
            raise auth.AuthError('没有这个公共书库文件', 404)
        if int(item.get('size') or 0) > MAX_BYTES:
            raise ValueError('云盘 TXT 超过 16 MiB 上限')
        raw = client.read_file(file_id, ('raw',))
        if len(raw) > MAX_BYTES:
            raise ValueError('云盘 TXT 超过 16 MiB 上限')
        digest = item.get('appProperties', {}).get('sha256')
        if digest and hashlib.sha256(raw).hexdigest() != digest:
            raise drive.DriveError('小说原文件已变化，请重新上传为新的云盘原文件')
        if shared:
            text = novel.decode(raw)
            if (not raw or not text.strip() or '\x00' in text or
                    re.match(r'\s*<(?:!doctype\s+html|html|head|body)\b', text, re.I)):
                raise ValueError('公共书库只接受有效的小说纯文本')
            # A renamed byte-identical book cannot bypass a held-out file's
            # identity. Network reads stay outside the business DB lock.
            aliases = client.raw_by_hash(hashlib.sha256(raw).hexdigest())
            from . import automation, human_ai_library
            from .server import ApiError
            with db.write(), db.connect() as c:
                if not _shared_allowed(c, item) or any(not _shared_allowed(c, other) for other in aliases):
                    raise auth.AuthError('没有这个公共书库文件', 404)
                try:
                    automation.source_allowed(c, Path(item['name']).stem, '',
                                              [content for _, content in human_ai_library.chapters(text)])
                except ApiError:
                    raise auth.AuthError('没有这个公共书库文件', 404) from None
                keys = set().union(*(shared_book_keys(c, other) for other in [item, *aliases]))
                # Public reads are exposure: a later experiment must not claim
                # that this book is still an unseen holdout.
                c.executemany('INSERT OR IGNORE INTO book_usage VALUES(?,?,?)',
                              ((key, 'public-library', db.now()) for key in keys))
        return item['name'], raw
    finally:
        cloud.store.end_task()


def preview(file_id, *, owner=None, shared=False):
    name, raw = read(file_id, owner=owner, shared=shared)
    chapters = novel.chapters(novel.decode(raw))
    return dict(name=name, bytes=len(raw), chapters=len(chapters), preview=novel.decode(raw)[:3000])


def listing(page='', *, owner=None, public=False, shared=False):
    if len(page) > 2000:
        raise ValueError('分页标识太长')
    if owner is not None and shared:
        raise auth.AuthError('书库筛选条件不正确', 400)
    cloud.store.begin_task()
    try:
        result = cloud.store.client.books_page(page, shared=True) if shared else (cloud.store.client.books_page(page, owner=owner) if owner is not None else cloud.store.client.books_page(page))
        items = [item for item in result.get('files', []) if not shared or shared_allowed(item)]
        formatter = public_describe if public else describe
        return dict(books=[formatter(item) for item in items], next_page=result.get('nextPageToken', ''))
    finally:
        cloud.store.end_task()
