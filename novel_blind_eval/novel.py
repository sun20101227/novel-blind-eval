"""把整本小说导入成“续写情境”：从书里抽若干章，每章变成一个情境 ——
前文（前两章的末尾）+ 这一章要发生的事（模型概括）；这一章的真人原文放进「真人作者」组作为对照。
之后各种写法按同样的前文和剧情去写这一章，读者盲读时比较的就是同一段剧情下的文笔。

用法：python run.py import <书.txt> [更多 txt] --n 20 --genre 玄幻
不给文件时，导入 <数据目录>/raw/ 下的所有 txt。导入过的章节不会重复导入。
"""
import hashlib
import random
import re
from concurrent.futures import ThreadPoolExecutor
from .runtime import limited_futures
from pathlib import Path

from . import config, db, llm, textutil, logs

CHAPTER_RE = re.compile(
    r"^\s*(第[0-9零一二三四五六七八九十百千万两]+[章节回][^\n]{0,40}|Chapter\s*\d+[^\n]{0,40})\s*$", re.M)
NOISE = re.compile(r"(求月票|求推荐|求收藏|求订阅|推荐票|月票|作者的话|^PS|^ps|本章完|未完待续|加更|打赏|请假|更新时间|字数[:：])")
MIN_CHAPTER = 800


def decode(raw):
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def chapters(text):
    """切章，去掉求票、作者的话之类的杂行。返回 [(标题, 正文)]，正文段落之间用空行分隔。"""
    marks = list(CHAPTER_RE.finditer(text))
    out = []
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        paras = [p.strip() for p in body.replace("\r\n", "\n").replace("　", " ").split("\n")]
        paras = [p for p in paras if p and not NOISE.search(p)]
        body = textutil.normalize("\n\n".join(paras))
        if textutil.nchars(body) >= MIN_CHAPTER:
            out.append((m.group(1).strip(), body))
    return out


def context_before(chs, i):
    """第 i 章的前文：前两章的末尾，约 CONTEXT_CHARS 字。导入续写情境和导出训练数据都用它。"""
    return textutil.tail_chars("\n\n".join(b for _, b in chs[max(0, i - 2): i]), config.CONTEXT_CHARS)


def bible_for(chs, i):
    """第 i 章的设定卡。只用这一章之前的 BIBLE_CHAPTERS 章，不剧透后文；
    一次交给模型的原文太长时，按章分段，每段先整理要点，再合并成一张。没有前文时返回空。"""
    parts = [(t, f"{t}\n{b}") for t, b in chs[max(0, i - config.BIBLE_CHAPTERS):i]]
    if not parts:
        return ""
    title = chs[i][0]
    text = "\n\n".join(p for _, p in parts)
    if len(text) <= config.BIBLE_INPUT_CHARS:
        return llm.extract_bible(text, title)
    chunks, cur = [], []
    for t, p in parts:
        if cur and sum(len(x) for _, x in cur) + len(p) > config.BIBLE_INPUT_CHARS // 2:
            chunks.append(cur)
            cur = []
        cur.append((t, p))
    chunks.append(cur)
    notes = [llm.bible_notes("\n\n".join(p for _, p in ch)[:config.BIBLE_INPUT_CHARS], f"{ch[0][0]} 到 {ch[-1][0]}")
             for ch in chunks]
    return llm.merge_bible(notes, title)


def cached_bible(chs, i):
    prior = chs[max(0, i - config.BIBLE_CHAPTERS):i]
    key = hashlib.sha256(repr((prior, chs[i][0], config.BIBLE_CHARS, config.BIBLE_INPUT_CHARS, 1)).encode()).hexdigest()
    with db.connect() as c:
        found = c.execute("SELECT card FROM bible_cache WHERE key=?", (key,)).fetchone()
    if found:
        return found[0]
    card = bible_for(chs, i)
    with db.write(), db.connect() as c:
        c.execute("INSERT OR IGNORE INTO bible_cache VALUES(?,?,?)", (key, card, db.now()))
    return card


def import_book(path, n, genre="", seed=None, log=print, bible=True):
    """从一本书里抽 n 章导入。返回导入的情境数。"""
    path = Path(path)
    return import_content(path.stem, path.read_bytes(), n, genre, seed, log, bible)


def import_content(book, raw, n, genre="", seed=None, log=print, bible=True, report=None, indices=None, model_snapshot=None, job_id=None,
                   source_book=None, source_file_id='', uploader=None, source_digest=''):
    """网页上传与云盘原文件直接在内存中导入。"""
    if not model_snapshot and not llm.enabled():
        raise ValueError("导入续写情境需要模型，请在系统设置 → 模型服务中选择素材处理模型")
    book = str(book)[:200]
    source_book = source_book or book
    chapter_source = lambda i: f'{source_book}#{i}' + (':'+source_digest if source_digest else '')
    chs = chapters(decode(raw))
    if len(chs) < 5:
        log(f"[跳过] {book}：只切出 {len(chs)} 章，检查章节标题是不是“第X章”的格式")
        return 0
    with db.connect() as c:
        done = {r["source"] for r in c.execute("SELECT source FROM premises WHERE source LIKE ?", (f"{source_book}#%",))}
    pool = [i for i in range(2, len(chs)) if chapter_source(i) not in done]   # 从第 3 章起，保证有前文
    random.Random(seed).shuffle(pool)
    pick = sorted(set(indices) & set(pool)) if indices is not None else sorted(pool[:n])
    if report is not None:
        report.update(total=len(pick), done=0, failed=0)
    log(f"{book}：共 {len(chs)} 章，本次导入 {len(pick)} 章")

    def one(i):
        from . import models, generation_control as control
        title, body = chs[i]
        # 超长的章节只取前面 CONT_MAX_CHARS 字：要点只从这部分提炼，AI 也按这部分的字数写，两边篇幅和剧情量才对得上
        body = textutil.cut(body, config.CONT_MAX_CHARS)
        context = context_before(chs, i)
        rid = hashlib.sha256(models.encode(['import', hashlib.sha256(raw).hexdigest(), i, model_snapshot, config.CONT_MAX_CHARS, config.CONTEXT_CHARS]).encode()).hexdigest()
        v = {'_run_id': rid if job_id else None, '_job_id': job_id}
        if job_id:
            with db.connect() as c:
                c.execute('INSERT OR IGNORE INTO generation_runs(id,variant_id,premise_id,fingerprint,created_at) VALUES(?,?,0,?,?)', (rid, db.human_variant_id(c), rid, db.now()))
                c.execute('UPDATE generation_runs SET last_job_id=? WHERE id=?', (job_id, rid))
        control.context(job_id, rid if job_id else None)
        try:
            with models.use('analysis', model_snapshot):
                beats = control.step(v, 'plot', lambda: llm.extract_beats(body))
                card = control.step(v, 'context', lambda: cached_bible(chs, i)) if bible else ''
        finally:
            control.context()
        human = textutil.excerpt(body, config.EXCERPT_CHARS)
        n = textutil.nchars(body)
        with db.write(), db.connect() as c:
            if c.execute("SELECT 1 FROM premises WHERE source=?", (chapter_source(i),)).fetchone():
                return title
            pid = c.execute("INSERT INTO premises(text,genre,context,beats,source,target_chars,bible,created_at,source_file_id,uploaded_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (f"《{book}》{title}（续写）", genre[:20], context, beats, chapter_source(i), n, card, db.now(),
                             source_file_id, models.encode(uploader or {}))).lastrowid
            c.execute("INSERT INTO texts(premise_id,variant_id,content,full_content,source_note,chars,created_at) VALUES(?,?,?,?,?,?,?)",
                      (pid, db.human_variant_id(c), human, body, f"导入：《{book}》{title}", n, db.now()))
            if job_id:
                c.execute("UPDATE generation_runs SET status='finished',text_id=last_insert_rowid() WHERE id=?", (rid,))
        return title

    ok = 0
    with ThreadPoolExecutor(max(1, min(10, config.LLM_CONCURRENCY))) as ex:
        for i, fut in zip(pick, limited_futures(ex, one, pick, max(1, min(10, config.LLM_CONCURRENCY)))):
            try:
                log(f"  ✓ {fut.result()}")
                ok += 1
            except Exception as e:  # noqa: BLE001
                logs.event('novel_import_chapter', error=e)
                log(f"  ✗ {chs[i][0]}：{'被内容审核拦下' if isinstance(e, llm.Blocked) else e}")
    if report is not None:
        report.update(done=ok, failed=len(pick)-ok)
    return ok


def run(paths, n, genre="", seed=None):
    files = [Path(p) for p in paths] or sorted(config.RAW_DIR.glob("*.txt"))
    if not files:
        raise SystemExit(f"没有要导入的 txt。把小说放进 {config.RAW_DIR}，或者在命令后面写上文件路径。")
    if not config.PRIVATE:
        print("⚠ 没有设置读者口令（ACCESS_TOKEN）：导入的真人原文任何能打开网站的人都能读到。"
              "没有公开授权的文字，请先在 .env 里设置 ACCESS_TOKEN。")
    db.init()
    total = sum(import_book(f, n, genre, seed) for f in files)
    print(f"共导入 {total} 个续写情境。到管理页面对各写法点“为所有情境生成”，就会按这些情境写文章。")


def _files(paths):
    files = [Path(p) for p in paths] or sorted(config.RAW_DIR.glob("*.txt"))
    if not files:
        raise SystemExit(f"没有要处理的 txt。把小说放进 {config.RAW_DIR}，或者在命令后面写上文件路径。")
    return files


def fill_bibles(paths, force=False, log=print):
    """给已经导入的续写情境补设定卡（python run.py bible）。要用到原书，按情境的来源（书名#章）找回对应的章节。
    force=True 时已有的也重新生成。补上之后，这些情境已有的 AI 文章出题指纹变了，补齐时会作废重写。返回补上的个数。"""
    if not llm.enabled():
        raise SystemExit("生成设定卡需要大模型，请先在 .env 里配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL")
    db.init()
    done = 0
    for f in _files(paths):
        book = f.stem
        with db.connect() as c:
            todo = [dict(r) for r in c.execute("SELECT id, source, bible FROM premises WHERE source LIKE ? AND context!=''", (f"{book}#%",))
                    if force or not r["bible"]]
        if not todo:
            log(f"{book}：没有要补设定卡的情境")
            continue
        raw = f.read_bytes()
        chs = chapters(decode(raw))
        digest = hashlib.sha256(raw).hexdigest()
        log(f"{book}：给 {len(todo)} 个情境补设定卡")

        def one(p):
            position, _, expected = p['source'].rsplit('#', 1)[1].partition(':')
            if expected and expected != digest:
                raise ValueError('原文件内容与导入版本不一致，不能用同名的另一部小说补设定卡')
            i = int(position)
            if i >= len(chs):
                raise ValueError(f"书里只切出 {len(chs)} 章，找不到第 {i + 1} 章，是不是换了一个版本的 txt？")
            card = cached_bible(chs, i)
            with db.write(), db.connect() as c:
                c.execute("UPDATE premises SET bible=? WHERE id=?", (card, p["id"]))
            return chs[i][0]

        with ThreadPoolExecutor(max(1, min(10, config.LLM_CONCURRENCY))) as ex:
            for p, fut in zip(todo, limited_futures(ex, one, todo, max(1, min(10, config.LLM_CONCURRENCY)))):
                try:
                    log(f"  ✓ {fut.result()}")
                    done += 1
                except Exception as e:  # noqa: BLE001
                    log(f"  ✗ 情境 #{p['id']}：{'被内容审核拦下' if isinstance(e, llm.Blocked) else e}")
    if done:
        log(f"共补上 {done} 张设定卡。这些情境已有的 AI 文章会算作过期，到管理页面点“一键补齐”会按新题目重写。")
    return done
