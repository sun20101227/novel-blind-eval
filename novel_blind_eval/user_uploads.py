"""Reader contributions. Raw files remain in Drive; only admins may start processing."""
from . import auth, cloud_books, config, db, novel, system, user_keys

UPLOAD_PATHS = {'/api/user/books', '/api/user/texts'}
MAX_BODY = ((cloud_books.MAX_BYTES + 2) // 3 * 4) + 4096
UPLOADS_PER_HOUR = 20


def authenticate(handler, c):
    if handler._user_api:
        user = user_keys.authenticate(c, handler.headers.get('X-API-Key', ''))
    else:
        user = auth.session(c, handler.read_session_token())
    if not user:
        raise auth.AuthError('请登录或使用有效的个人 API 密钥', 401)
    handler._user = user
    handler.require_password_change(handler.path.split('?', 1)[0].rstrip('/'))
    # Upload credentials do not bypass the site's invitation boundary.
    if user['role'] != 'admin' or handler._user_api:
        if config.STORAGE_BACKEND == 'drive' and not config.PRIVATE:
            raise auth.AuthError('管理员尚未设置邀请口令，暂不开放试用', 503)
        if not handler.has_access():
            raise auth.AuthError('需要读者口令', 403)
    return user


def handle(handler, method, path, q):
    from .server import need
    with db.connect() as c:
        user = dict(authenticate(handler, c))
        handler.validate_write(method, path)
        if path in ('/api/user/api-key', '/api/user/api-key/regenerate'):
            need(not handler._user_api, '个人密钥管理需要网页登录', 403)
            if path.endswith('/regenerate') and method == 'POST':
                auth.limit(c, 'user-key:'+user['participant_id'], 10, 3600)
                return user_keys.regenerate(user)
            if path.endswith('/api-key'):
                if method == 'GET':
                    return user_keys.status(user)
                if method == 'DELETE':
                    return user_keys.revoke(user)
            need(False, '此接口不支持该操作', 405)
        if path == '/api/user/variants':
            if method == 'GET':
                try:
                    before = int(q.get('before', ['0'])[0])
                except ValueError:
                    raise auth.AuthError('分页编号不正确') from None
                rows = db.rows(c.execute('SELECT id,name,description,status,created_at,author FROM variants '
                                        'WHERE participant_id=? AND (?=0 OR id<?) ORDER BY id DESC LIMIT 51',
                                        (user['participant_id'], before, before)))
                return dict(variants=[dict(row, submitted_by=dict(user_id=user['id'], username=user['username'])) for row in rows[:50]],
                            next_before=rows[49]['id'] if len(rows)>50 else None)
            if method == 'POST':
                return handler.api_submit(c, ['variants'], {})
            need(False, '此接口不支持该操作', 405)
    need(config.STORAGE_BACKEND == 'drive', '小说上传需要已连接的 Drive 存储', 409)
    if path == '/api/user/books' and method == 'GET':
        return cloud_books.listing(q.get('page', [''])[0], owner=user['participant_id'])
    if path == '/api/user/shared-books' and method == 'GET':
        result = cloud_books.listing(q.get('page', [''])[0], shared=True)
        # The arena needs only a file id and title. Attribution stays in the
        # Drive audit record and is never exposed to a participant.
        for book in result['books']:
            book.pop('uploader', None)
        return result
    if path == '/api/user/books/preview' and method == 'POST':
        return cloud_books.preview(str(handler.body().get('file_id') or ''), owner=user['participant_id'])
    if path in ('/api/user/books/chapters', '/api/user/books/fragment') and method == 'POST':
        from . import human_ai_library
        return human_ai_library.select(path.rsplit('/', 1)[-1], handler.body(), user['participant_id'])
    if path in ('/api/user/shared-books/chapters', '/api/user/shared-books/fragment') and method == 'POST':
        from . import human_ai_library
        return human_ai_library.select(path.rsplit('/', 1)[-1], handler.body(), shared=True)
    if path in UPLOAD_PATHS and method == 'POST':
        b = handler.body()
        allowed = {'name', 'data'} if path.endswith('/books') else {'name', 'text'}
        need(set(b) <= allowed, '上传只接受名称和正文，上传者由服务器记录')
        if 'text' in b:
            need(isinstance(b['text'], str) and b['text'].strip(), '请填写文本内容')
            raw = b['text'].encode('utf-8')
        else:
            raw = system.decode_upload(b, cloud_books.MAX_BYTES)
        need(len(raw) <= cloud_books.MAX_BYTES, '文件超过 16 MiB 上限', 413)
        text = novel.decode(raw)
        need(text.strip() and '\x00' not in text, '请上传有效的小说纯文本')
        def revalidate():
            with db.connect() as c:
                current = authenticate(handler, c)
                need(current['participant_id'] == user['participant_id'], '上传身份已变化，请重试', 401)
                handler.validate_write(method, path)
        return cloud_books.upload(b.get('name', 'novel.txt'), raw,
                                  uploader=cloud_books.actor(user, 'user_api' if handler._user_api else 'user_web'),
                                  authorize=revalidate)
    need(False, '没有这个投稿接口', 404)
