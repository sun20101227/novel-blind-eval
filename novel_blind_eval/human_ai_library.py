"""Shared TXT chapter selection. Reading never schedules processing or calls a model."""
from . import auth, cloud_books, llm, novel, textutil

PAGE_SIZE = 100


def integer(value, name, minimum=0, maximum=16 * 1024 * 1024):
    if type(value) is not int or not minimum <= value <= maximum:
        raise auth.AuthError(f'{name}不正确')
    return value


def chapters(text):
    """Keep short chapters and original prose; import-time filtering is inappropriate here."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    marks = list(novel.CHAPTER_RE.finditer(text))
    if not marks:
        return [('全文（未识别章节）', text.strip())]
    result = []
    if text[:marks[0].start()].strip():
        result.append(('序言', text[:marks[0].start()].strip()))
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        result.append((mark.group(1).strip(), text[mark.end():end].strip()))
    return result


def select(action, body):
    allowed = {'file_id', 'offset'} if action == 'chapters' else {'file_id', 'chapter', 'start', 'length'}
    if set(body) - allowed:
        raise auth.AuthError('选段只接受文件、章节及范围')
    file_id = body.get('file_id')
    if not isinstance(file_id, str) or not file_id or len(file_id) > 256:
        raise auth.AuthError('请选择共享书库中的文件')
    # Validate cheap request bounds before reading Drive. cloud_books.read
    # validates the app folder, size and content hash.  The shared catalog is
    # read-only for ordinary users; no write or delete operation is exposed.
    if action == 'chapters':
        offset = integer(body.get('offset', 0), '目录页码')
    else:
        chapter = integer(body.get('chapter'), '章节')
        start = integer(body.get('start', 0), '起始位置')
        length = integer(body.get('length', min(2000, llm.human_ai_max_chars())),
                         '片段长度', 1, llm.human_ai_max_chars())
    name, raw = cloud_books.read(file_id, shared=True)
    items = chapters(novel.decode(raw))
    if action == 'chapters':
        if offset >= len(items) and offset != 0:
            raise auth.AuthError('目录页码超出范围')
        return dict(name=name, total=len(items), chapters=[dict(index=i, title=title, length=len(content))
                    for i, (title, content) in enumerate(items[offset:offset + PAGE_SIZE], offset)],
                    next_offset=offset + PAGE_SIZE if offset + PAGE_SIZE < len(items) else None)
    if chapter >= len(items):
        raise auth.AuthError('章节不存在')
    title, content = items[chapter]
    if start >= len(content):
        raise auth.AuthError('起始位置超出章节正文范围')
    fragment = content[start:start + length]
    return dict(name=name, chapter=chapter, title=title, start=start, end=start + len(fragment),
                total=len(content), content=fragment, chars=textutil.nchars(fragment))
