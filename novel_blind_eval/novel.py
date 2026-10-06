"""把整本小说导入成“续写情境”：从书里抽若干章，每章变成一个情境 ——
前文（前两章的末尾）+ 这一章要发生的事（模型概括）；这一章的真人原文放进「真人作者」组作为对照。
之后各种写法按同样的前文和剧情去写这一章，读者盲读时比较的就是同一段剧情下的文笔。

用法：python run.py import <书.txt> [更多 txt] --n 20 --genre 玄幻
不给文件时，导入 <数据目录>/raw/ 下的所有 txt。导入过的章节不会重复导入。
"""
import random
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, db, llm, textutil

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


def import_book(path, n, genre="", seed=None, log=print):
    """从一本书里抽 n 章导入。返回导入的情境数。"""
    path = Path(path)
    return import_content(path.stem, path.read_bytes(), n, genre, seed, log)


def import_content(book, raw, n, genre="", seed=None, log=print):
    """网页上传与云盘原文件直接在内存中导入。"""
    if not llm.enabled():
        raise SystemExit("导入续写情境需要大模型来概括每章剧情，请先在 .env 里配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL")
    book = str(book)[:200]
    chs = chapters(decode(raw))
    if len(chs) < 5:
        log(f"[跳过] {book}：只切出 {len(chs)} 章，检查章节标题是不是“第X章”的格式")
        return 0
    with db.connect() as c:
        done = {r["source"] for r in c.execute("SELECT source FROM premises WHERE source LIKE ?", (f"{book}#%",))}
    pool = [i for i in range(2, len(chs)) if f"{book}#{i}" not in done]   # 从第 3 章起，保证有前文
    random.Random(seed).shuffle(pool)
    pick = sorted(pool[:n])
    log(f"{book}：共 {len(chs)} 章，本次导入 {len(pick)} 章")

    def one(i):
        title, body = chs[i]
        # 超长的章节只取前面 CONT_MAX_CHARS 字：要点只从这部分提炼，AI 也按这部分的字数写，两边篇幅和剧情量才对得上
        body = textutil.cut(body, config.CONT_MAX_CHARS)
        context = context_before(chs, i)
        beats = llm.extract_beats(body)
        human = textutil.excerpt(body, config.EXCERPT_CHARS)
        n = textutil.nchars(body)
        with db.write(), db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,genre,context,beats,source,target_chars,created_at) VALUES(?,?,?,?,?,?,?)",
                            (f"《{book}》{title}（续写）", genre[:20], context, beats, f"{book}#{i}", n, db.now())).lastrowid
            c.execute("INSERT INTO texts(premise_id,variant_id,content,full_content,source_note,chars,created_at) VALUES(?,?,?,?,?,?,?)",
                      (pid, db.human_variant_id(c), human, body, f"导入：《{book}》{title}", n, db.now()))
        return title

    ok = 0
    with ThreadPoolExecutor(max(1, config.LLM_CONCURRENCY)) as ex:
        for i, fut in zip(pick, [ex.submit(one, i) for i in pick]):
            try:
                log(f"  ✓ {fut.result()}")
                ok += 1
            except Exception as e:  # noqa: BLE001
                log(f"  ✗ {chs[i][0]}：{'被内容审核拦下' if isinstance(e, llm.Blocked) else e}")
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
