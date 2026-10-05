"""数据库：SQLite，一个文件就是全部数据。在线备份用 backup()，会写到数据目录的 backups/ 里。"""
import json
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

SCHEMA = """
-- 情境：两种。普通情境只有 text（一句话设定，AI 写第一章）；
-- 续写情境另有 context（真人原书的前文）和 beats（这一章要发生的事），AI 接着前文写下一章，
-- 同一位置的真人原文作为对照，这样比较的是同一段剧情下的文笔。
CREATE TABLE IF NOT EXISTS premises(
  id INTEGER PRIMARY KEY,
  text TEXT NOT NULL,
  genre TEXT DEFAULT '',
  context TEXT DEFAULT '',
  beats TEXT DEFAULT '',
  source TEXT DEFAULT '',
  active INTEGER DEFAULT 1,
  created_at TEXT
);
-- 一个 variant 就是一种"写法"：真人作者组、某种调教提示词、或外部收集来的 AI 作品
CREATE TABLE IF NOT EXISTS variants(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('human','prompt','external')),
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  system_prompt TEXT DEFAULT '',
  pre_steps TEXT DEFAULT '[]',
  final_prefix TEXT DEFAULT '',
  post_steps TEXT DEFAULT '[]',     -- 写完之后再做的修改步骤（比如去 AI 味润色），用 {draft} 表示初稿
  model TEXT DEFAULT '',            -- 这种写法用哪个模型；空 = 用 .env 里的 LLM_MODEL
  base_url TEXT DEFAULT '',         -- 模型接口地址；空 = 用 .env 里的 LLM_BASE_URL（训练好的模型用 vLLM 起服务后填这里）
  author TEXT DEFAULT '',
  parent_id INTEGER,
  status TEXT DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
  participant_id TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS texts(
  id INTEGER PRIMARY KEY,
  premise_id INTEGER,
  variant_id INTEGER NOT NULL,
  content TEXT NOT NULL,
  full_content TEXT DEFAULT '',
  source_note TEXT DEFAULT '',
  model TEXT DEFAULT '',
  active INTEGER DEFAULT 1,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS participants(
  id TEXT PRIMARY KEY,
  nickname TEXT DEFAULT '',
  created_at TEXT,
  last_seen TEXT
);
CREATE TABLE IF NOT EXISTS judgments(
  id INTEGER PRIMARY KEY,
  participant_id TEXT NOT NULL,
  text_id INTEGER NOT NULL,
  human INTEGER NOT NULL,          -- -2 肯定是AI … +2 肯定是人
  read INTEGER NOT NULL,           -- -1 不想读 / 0 一般 / +1 想读
  tags TEXT DEFAULT '{}',
  comment TEXT DEFAULT '',
  seconds INTEGER DEFAULT 0,
  seq INTEGER,                     -- 这是这位读者读的第几篇（用来分析"读多了会不会越来越会认"）
  created_at TEXT,
  UNIQUE(participant_id, text_id)
);
CREATE TABLE IF NOT EXISTS highlights(
  id INTEGER PRIMARY KEY,
  judgment_id INTEGER NOT NULL,
  text_id INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  quote TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('ai','human','note')),
  tags TEXT DEFAULT '[]',
  comment TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY,
  variant_id INTEGER,
  status TEXT,
  total INTEGER DEFAULT 0,
  done INTEGER DEFAULT 0,
  failed INTEGER DEFAULT 0,
  message TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);
-- 擂台对战：同一个情境下的两篇文章并排读，读者选哪篇更好。a 是左边、b 是右边（发给读者时随机左右）
CREATE TABLE IF NOT EXISTS battles(
  id INTEGER PRIMARY KEY,
  participant_id TEXT NOT NULL,
  premise_id INTEGER,
  text_a INTEGER NOT NULL,
  text_b INTEGER NOT NULL,
  winner TEXT NOT NULL CHECK(winner IN ('a','b','tie','bad')),   -- bad = 两篇都不行
  ai_guess TEXT DEFAULT '' CHECK(ai_guess IN ('','a','b','both','neither')),
  seconds INTEGER DEFAULT 0,
  fast INTEGER DEFAULT 0,          -- 读得太快（少于 ARENA_MIN_SECONDS），只记录、不计入排名
  seq INTEGER,                     -- 这位读者的第几场
  comment TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_b_part ON battles(participant_id);
-- 读者偏好总结：每次“根据读者的选择总结写法”留一条，能看出每一轮发现了什么、生成了哪种新写法
CREATE TABLE IF NOT EXISTS summaries(
  id INTEGER PRIMARY KEY,
  findings TEXT DEFAULT '[]',      -- 读者选择的总结
  rules TEXT DEFAULT '[]',         -- 据此定下的写作准则
  n_judgments INTEGER DEFAULT 0,   -- 总结时用了多少条判断
  variant_id INTEGER,              -- 生成的新写法
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_j_text ON judgments(text_id);
CREATE INDEX IF NOT EXISTS ix_j_part ON judgments(participant_id);
CREATE INDEX IF NOT EXISTS ix_t_var ON texts(variant_id);
CREATE INDEX IF NOT EXISTS ix_h_text ON highlights(text_id);
"""

# 老数据库升级：缺哪列补哪列
MIGRATIONS = [
    ("premises", "context", "TEXT DEFAULT ''"),
    ("premises", "beats", "TEXT DEFAULT ''"),
    ("premises", "source", "TEXT DEFAULT ''"),
    ("variants", "post_steps", "TEXT DEFAULT '[]'"),
    ("highlights", "battle_id", "INTEGER"),      # 擂台里划的线：judgment_id 记 0，battle_id 记对战编号
    ("variants", "model", "TEXT DEFAULT ''"),
    ("variants", "base_url", "TEXT DEFAULT ''"),
]

_write_lock = threading.Lock()


class _Conn(sqlite3.Connection):
    """with 结束时提交（或回滚）并关闭连接，避免连接越积越多。"""
    def __exit__(self, et, ev, tb):
        try:
            return super().__exit__(et, ev, tb)
        finally:
            self.close()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30, factory=_Conn, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init():
    with connect() as c:
        c.executescript(SCHEMA)
        for table, col, decl in MIGRATIONS:
            if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        if not c.execute("SELECT 1 FROM variants WHERE kind='human'").fetchone():
            c.execute("INSERT INTO variants(kind,name,description,status,created_at) VALUES('human','真人作者',"
                      "'真人写的小说片段，作为对照。',"
                      "'approved',?)", (now(),))


def human_variant_id(c):
    return c.execute("SELECT id FROM variants WHERE kind='human' ORDER BY id LIMIT 1").fetchone()["id"]


def row(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("pre_steps", "post_steps", "tags", "findings", "rules"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k] or ("{}" if k == "tags" else "[]"))
            except json.JSONDecodeError:
                pass
    return d


def rows(rs):
    return [row(r) for r in rs]


def write():
    """SQLite 同时只能有一个写入者：所有写操作都在这把锁里做。用法：with db.write(), db.connect() as c: ..."""
    return _write_lock


class tx:
    """在已有连接上做一次写入：拿锁 → 写 → 提交 → 放锁。"""
    def __init__(self, c):
        self.c = c

    def __enter__(self):
        _write_lock.acquire()
        return self.c

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                self.c.commit()
            else:
                self.c.rollback()
        finally:
            _write_lock.release()


def backup(tag="auto"):
    """在线备份到 <数据目录>/backups/，不用停服务。返回备份文件路径。"""
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = config.BACKUP_DIR / f"renwei-{stamp}-{tag}.db"
    with connect() as src:
        out = sqlite3.connect(str(dst))
        try:
            src.backup(out)
        finally:
            out.close()
    if tag == "auto":
        old = sorted(config.BACKUP_DIR.glob("renwei-*-auto.db"))[:-max(1, config.BACKUP_KEEP)]
        for f in old:
            f.unlink(missing_ok=True)
    return dst
