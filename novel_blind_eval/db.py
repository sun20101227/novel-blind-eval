"""SQLite business database: authoritative Drive snapshots in cloud mode, legacy local mode for offline tools."""
import json
import os
import sqlite3
import threading
import time
import uuid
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
  mode TEXT DEFAULT 'standard',       -- standard 擂台 / human_ai 人工片段仿写
  bible TEXT DEFAULT '',
  context TEXT DEFAULT '',
  beats TEXT DEFAULT '',
  source TEXT DEFAULT '',
  target_chars INTEGER DEFAULT 0,   -- 续写情境：真人这一章（截到上限后）的字数，AI 按这个字数写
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
  internal INTEGER DEFAULT 0,          -- 系统内部写法，不在公开提交/排行榜中展示
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS texts(
  id INTEGER PRIMARY KEY,
  premise_id INTEGER,
  variant_id INTEGER NOT NULL,
  content TEXT NOT NULL,
  full_content TEXT DEFAULT '',
  source_note TEXT DEFAULT '',
  generation TEXT DEFAULT '{}',
  model TEXT DEFAULT '',
  active INTEGER DEFAULT 1,
  chars INTEGER DEFAULT 0,          -- 完整正文的字数（不含空白）
  short INTEGER DEFAULT 0,          -- AI 写得不够目标字数的 70%
  spec TEXT DEFAULT '',             -- 生成时的出题指纹（情境 + 任务 + 字数）；情境或规则变了，指纹对不上就是过期文章
  archived INTEGER DEFAULT 0,       -- 作废：不发给读者、不参与任何统计、不公开（和“下线”不同，下线的文章会公开结果）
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
  batch_id INTEGER,
  split TEXT DEFAULT '',
  participant_id TEXT NOT NULL,
  text_id INTEGER NOT NULL,
  fast INTEGER DEFAULT 0,
  quality_source TEXT DEFAULT 'legacy',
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
  battle_id INTEGER,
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
  calls INTEGER DEFAULT 0,
  tokens INTEGER DEFAULT 0,
  message TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS recovery_batches(
  id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL,
  confirm_retry INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT,
  total INTEGER DEFAULT 0, queued INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0,
  failed INTEGER DEFAULT 0, message TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS recovery_items(
  batch_id TEXT NOT NULL, job_id INTEGER NOT NULL, old_variant_id INTEGER,
  new_variant_id INTEGER, status TEXT NOT NULL, category TEXT DEFAULT '',
  message TEXT DEFAULT '', error_id TEXT DEFAULT '', retry_job_id INTEGER,
  created_at TEXT, updated_at TEXT, PRIMARY KEY(batch_id,job_id),
  FOREIGN KEY(batch_id) REFERENCES recovery_batches(id)
);
CREATE INDEX IF NOT EXISTS ix_recovery_job ON recovery_items(job_id,status);
-- 擂台对战：同一个情境下的两篇文章并排读，读者选哪篇更好。a 是左边、b 是右边（发给读者时随机左右）
CREATE TABLE IF NOT EXISTS battles(
  id INTEGER PRIMARY KEY,
  batch_id INTEGER,
  split TEXT DEFAULT '',
  participant_id TEXT NOT NULL,
  premise_id INTEGER,
  text_a INTEGER NOT NULL,
  text_b INTEGER NOT NULL,
  quality_source TEXT DEFAULT 'legacy',
  winner TEXT NOT NULL CHECK(winner IN ('a','b','tie','bad')),   -- bad = 两篇都不行
  ai_guess TEXT DEFAULT '' CHECK(ai_guess IN ('','a','b','both','neither')),
  seconds INTEGER DEFAULT 0,
  fast INTEGER DEFAULT 0,          -- 读得太快（少于 ARENA_MIN_SECONDS），只记录、不计入排名
  seq INTEGER,                     -- 这位读者的第几场
  comment TEXT DEFAULT '',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS meta(
  key TEXT PRIMARY KEY,
  value TEXT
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
-- 发题记录：每给读者发一篇（单篇打分）或一对（擂台，a 在左）就记一条。提交必须对得上发过的题，
-- 阅读时间也从发题时算：客户端上报的秒数只能比它短，不能比它长
CREATE TABLE IF NOT EXISTS issues(
  id INTEGER PRIMARY KEY,
  batch_id INTEGER,
  split TEXT DEFAULT '',
  participant_id TEXT NOT NULL,
  mode TEXT NOT NULL CHECK(mode IN ('judge','battle')),
  text_a INTEGER NOT NULL,
  text_b INTEGER NOT NULL DEFAULT 0,   -- 单篇打分记 0
  issued_at REAL NOT NULL,             -- 发题时的服务器时间（Unix 秒）
  used_at TEXT,                        -- 提交后记下时间；还没提交的是 NULL
  UNIQUE(participant_id, mode, text_a, text_b)
);
CREATE INDEX IF NOT EXISTS ix_t_prem ON texts(premise_id);
CREATE INDEX IF NOT EXISTS ix_j_text ON judgments(text_id);
CREATE INDEX IF NOT EXISTS ix_j_part ON judgments(participant_id);
CREATE INDEX IF NOT EXISTS ix_t_var ON texts(variant_id);
CREATE INDEX IF NOT EXISTS ix_h_text ON highlights(text_id);
"""

SCHEMA += """
INSERT OR IGNORE INTO meta(key,value) VALUES('data_version','0');
INSERT OR IGNORE INTO meta(key,value) VALUES('database_id',lower(hex(randomblob(16))));
CREATE TABLE IF NOT EXISTS bible_cache(key TEXT PRIMARY KEY, card TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS generation_runs(
 id TEXT PRIMARY KEY, variant_id INTEGER NOT NULL, premise_id INTEGER NOT NULL,
 fingerprint TEXT NOT NULL, status TEXT DEFAULT 'pending', text_id INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_generation_resume ON generation_runs(variant_id,premise_id,fingerprint,status);
CREATE TABLE IF NOT EXISTS generation_steps(
 run_id TEXT NOT NULL, stage TEXT NOT NULL, output TEXT NOT NULL,
 calls INTEGER DEFAULT 0, tokens INTEGER DEFAULT 0, created_at TEXT,
 PRIMARY KEY(run_id,stage));
CREATE TABLE IF NOT EXISTS skips(
 id INTEGER PRIMARY KEY, participant_id TEXT NOT NULL, premise_id INTEGER,
 text_a INTEGER NOT NULL, text_b INTEGER NOT NULL, reason TEXT NOT NULL,
 seconds INTEGER DEFAULT 0, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_s_part ON skips(participant_id);
"""

# 提示词演进的隔离存储。候选、离线运行和发布记录不复用 variants 的审核状态，
# 这样模型任务即使失败也不能意外改变生产写法。
SCHEMA += """
CREATE TABLE IF NOT EXISTS evolution_datasets(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  source TEXT DEFAULT 'feedback',
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','approved','archived')),
  created_by INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evolution_cases(
  id INTEGER PRIMARY KEY,
  dataset_id INTEGER NOT NULL REFERENCES evolution_datasets(id),
  premise_id INTEGER,
  text_id INTEGER,
  judgment_id INTEGER,
  input_text TEXT NOT NULL,
  target_notes TEXT DEFAULT '',
  tags TEXT DEFAULT '[]',
  source_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(dataset_id, source_hash)
);
CREATE INDEX IF NOT EXISTS ix_evolution_case_dataset ON evolution_cases(dataset_id,id);
CREATE TABLE IF NOT EXISTS evolution_candidates(
  id INTEGER PRIMARY KEY,
  dataset_id INTEGER REFERENCES evolution_datasets(id),
  parent_variant_id INTEGER,
  name TEXT NOT NULL,
  strategy_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','evaluating','approved','rejected','published','rolled_back')),
  created_by INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  failure_reason TEXT DEFAULT '',
  version TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_evolution_candidate_status ON evolution_candidates(status);
CREATE TABLE IF NOT EXISTS evolution_runs(
  id INTEGER PRIMARY KEY,
  candidate_id INTEGER NOT NULL REFERENCES evolution_candidates(id),
  dataset_id INTEGER NOT NULL REFERENCES evolution_datasets(id),
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
  requested_by INTEGER,
  max_cases INTEGER NOT NULL DEFAULT 10,
  max_calls INTEGER NOT NULL DEFAULT 20,
  calls INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0,
  concurrency INTEGER NOT NULL DEFAULT 1,
  started_at TEXT,
  finished_at TEXT,
  error TEXT DEFAULT '',
  checkpoint TEXT DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_evolution_run_active ON evolution_runs(status);
CREATE TABLE IF NOT EXISTS evolution_results(
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES evolution_runs(id),
  case_id INTEGER NOT NULL REFERENCES evolution_cases(id),
  status TEXT NOT NULL DEFAULT 'pending',
  output TEXT DEFAULT '',
  score REAL,
  error TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE(run_id, case_id)
);
CREATE TABLE IF NOT EXISTS evolution_audit(
  id INTEGER PRIMARY KEY,
  actor_user_id INTEGER,
  actor_username TEXT NOT NULL,
  action TEXT NOT NULL,
  candidate_id INTEGER,
  run_id INTEGER,
  previous_status TEXT,
  new_status TEXT,
  details TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_evolution_audit_time ON evolution_audit(created_at,id);
CREATE TABLE IF NOT EXISTS evolution_releases(
  id INTEGER PRIMARY KEY,
  candidate_id INTEGER NOT NULL REFERENCES evolution_candidates(id),
  variant_id INTEGER NOT NULL REFERENCES variants(id),
  version TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'active',
  released_by INTEGER NOT NULL,
  released_at TEXT NOT NULL,
  rolled_back_at TEXT,
  rollback_reason TEXT DEFAULT '',
  previous_release_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_evolution_release_status ON evolution_releases(status);
"""
SCHEMA += "\n".join(
    f"CREATE TRIGGER IF NOT EXISTS revision_{table}_{action} AFTER {action} ON {table} "
    "BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='data_version'; END;"
    for table in ("judgments", "battles", "texts", "variants", "premises", "highlights")
    for action in ("INSERT", "UPDATE", "DELETE"))

from .experiments import SCHEMA as EXPERIMENT_SCHEMA
SCHEMA += "\n" + EXPERIMENT_SCHEMA

# Imported lazily below to avoid importing the worker while schema modules load.

# 老数据库升级：缺哪列补哪列
MIGRATIONS = [
    ("download_sources", "revision", "INTEGER NOT NULL DEFAULT 1"),
    ("download_sources", "archived_at", "TEXT NOT NULL DEFAULT ''"),
    ("download_sources", "last_success_at", "REAL NOT NULL DEFAULT 0"),
    ("download_sources", "last_import_at", "TEXT NOT NULL DEFAULT ''"),
    ("download_sources", "last_discovered", "INTEGER NOT NULL DEFAULT 0"),
    ("download_sources", "last_queued", "INTEGER NOT NULL DEFAULT 0"),
    ("download_sources", "last_skipped", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "source_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "auto_retry_count", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "retry_at", "REAL NOT NULL DEFAULT 0"),
    ("download_jobs", "last_success_at", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "rights_confirmed", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "rights_confirmed_at", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "checkpoint", "TEXT NOT NULL DEFAULT 'queued'"),
    ("download_jobs", "resume_count", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "lease_token", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "body_attempt", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "lease_until", "REAL NOT NULL DEFAULT 0"),
    ("download_jobs", "source_id", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "source_item_id", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "source_name", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "error_code", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "error_stage", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "error_retryable", "INTEGER NOT NULL DEFAULT 0"),
    ("download_jobs", "error_id", "TEXT NOT NULL DEFAULT ''"),
    ("download_jobs", "last_error_at", "TEXT NOT NULL DEFAULT ''"),
    ("download_scheduler", "next_request_at", "REAL NOT NULL DEFAULT 0"),
    ("download_scheduler", "failure_streak", "INTEGER NOT NULL DEFAULT 0"),
    ("download_scheduler", "failure_total", "INTEGER NOT NULL DEFAULT 0"),
    ("download_scheduler", "last_failure_at", "REAL NOT NULL DEFAULT 0"),
    ("download_scheduler", "last_failure_code", "TEXT NOT NULL DEFAULT ''"),
    ("download_scheduler", "last_success_at", "REAL NOT NULL DEFAULT 0"),
    ("download_scheduler", "alert_threshold", "INTEGER NOT NULL DEFAULT 3"),
    ("download_scheduler", "alert_active", "INTEGER NOT NULL DEFAULT 0"),
    ("download_scheduler", "alert_acknowledged_at", "REAL NOT NULL DEFAULT 0"),
    ("automation_calls", "request_hash", "TEXT DEFAULT ''"),
    ("automation_calls", "result", "TEXT DEFAULT ''"),
    ("premises", "source_file_id", "TEXT DEFAULT ''"),
    ("premises", "uploaded_by", "TEXT DEFAULT '{}'"),
    ("model_calls", "stage", "TEXT DEFAULT ''"),
    ("model_profiles", "test_elapsed", "REAL"),
    ("model_groups", "endpoint_revision", "INTEGER NOT NULL DEFAULT 1"),
    ("model_groups", "deleted_at", "TEXT NOT NULL DEFAULT ''"),
    ("model_profiles", "deleted_at", "TEXT NOT NULL DEFAULT ''"),
    ("variants", "strategy_id", "TEXT"),
    ("variants", "strategy_version_id", "TEXT"),
    ("variants", "model_profile_id", "TEXT"),
    ("variants", "model_snapshot", "TEXT DEFAULT '{}'"),
    ("variants", "scheme_key", "TEXT"),
    ("batches", "experiment_type", "TEXT DEFAULT 'legacy'"),
    ("batches", "scheme_snapshots", "TEXT DEFAULT '{}'"),
    ("jobs", "request", "TEXT DEFAULT '{}'"),
    ("jobs", "schedule_run_id", "TEXT"),
    ("jobs", "cancelled", "INTEGER DEFAULT 0"),
    ("generation_runs", "snapshot", "TEXT DEFAULT '{}'"),
    ("generation_runs", "last_job_id", "INTEGER"),
    ("generation_runs", "error", "TEXT DEFAULT ''"),
    ("generation_runs", "blocked_window", "TEXT DEFAULT ''"),
    ("variants", "workflow", "TEXT DEFAULT 'classic'"),
    ("issues", "batch_id", "INTEGER"),
    ("issues", "split", "TEXT DEFAULT ''"),
    ("judgments", "batch_id", "INTEGER"),
    ("judgments", "split", "TEXT DEFAULT ''"),
    ("battles", "batch_id", "INTEGER"),
    ("battles", "split", "TEXT DEFAULT ''"),
    ("premises", "bible", "TEXT DEFAULT ''"),
    ("judgments", "fast", "INTEGER DEFAULT 0"),
    ("judgments", "quality_source", "TEXT DEFAULT 'legacy'"),
    ("battles", "quality_source", "TEXT DEFAULT 'legacy'"),
    ("texts", "generation", "TEXT DEFAULT '{}'"),
    ("jobs", "calls", "INTEGER DEFAULT 0"),
    ("jobs", "tokens", "INTEGER DEFAULT 0"),
    ("premises", "context", "TEXT DEFAULT ''"),
    ("premises", "beats", "TEXT DEFAULT ''"),
    ("premises", "source", "TEXT DEFAULT ''"),
    ("variants", "post_steps", "TEXT DEFAULT '[]'"),
    ("highlights", "battle_id", "INTEGER"),      # 擂台里划的线：judgment_id 记 0，battle_id 记对战编号
    ("variants", "model", "TEXT DEFAULT ''"),
    ("variants", "base_url", "TEXT DEFAULT ''"),
    ("premises", "target_chars", "INTEGER DEFAULT 0"),
    ("premises", "mode", "TEXT DEFAULT 'standard'"),
    ("texts", "chars", "INTEGER DEFAULT 0"),
    ("texts", "short", "INTEGER DEFAULT 0"),
    ("texts", "spec", "TEXT DEFAULT ''"),
    ("texts", "archived", "INTEGER DEFAULT 0"),
    ("variants", "internal", "INTEGER DEFAULT 0"),
    ("plot_logic_runs", "protocol", "TEXT DEFAULT 'public-blind-v1'"),
    ("plot_logic_runs", "context_version", "TEXT DEFAULT ''"),
    ("plot_logic_runs", "source_hash", "TEXT DEFAULT ''"),
    ("long_context_runs", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
    ("blind_cases", "source_file_id", "TEXT DEFAULT ''"),
    ("blind_cases", "source_uploader", "TEXT DEFAULT '{}'"),
    ("blind_cases", "target", "TEXT DEFAULT ''"),
]

_write_lock = threading.RLock()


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
    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        return store.connect()
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The database now includes account and integration secrets. Protect it before
    # SQLite creates WAL sidecars, which inherit the database's access permissions.
    config.DB_PATH.touch(mode=0o600, exist_ok=True)
    if os.name != "nt":
        config.DB_PATH.chmod(0o600)
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30, factory=_Conn, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def read():
    """Read confirmed data without waiting for a Drive upload. No writes allowed."""
    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        return store.read()
    conn = connect()
    conn.execute("PRAGMA query_only=ON")
    return conn


def init():
    with connect() as c:
        from . import self_evolution
        self_evolution.migrate_legacy_tables(c)
        c.executescript(SCHEMA)
        from . import models
        c.executescript(models.SCHEMA)
        from . import generation_control, schedules
        c.executescript(generation_control.SCHEMA + schedules.SCHEMA)
        from .automation import SCHEMA as AUTOMATION_SCHEMA
        c.executescript(AUTOMATION_SCHEMA)
        from .long_context_arena import SCHEMA as LONG_CONTEXT_SCHEMA
        c.executescript(LONG_CONTEXT_SCHEMA)
        from .long_context_tasks import SCHEMA as LONG_TASK_SCHEMA
        c.executescript(LONG_TASK_SCHEMA)
        from .long_context_review import SCHEMA as LONG_CONTEXT_REVIEW_SCHEMA
        c.executescript(LONG_CONTEXT_REVIEW_SCHEMA)
        from .evolution_plans import SCHEMA as EVOLUTION_PLAN_SCHEMA
        c.executescript(EVOLUTION_PLAN_SCHEMA)
        from .long_context_supply import SCHEMA as LONG_CONTEXT_SUPPLY_SCHEMA
        c.executescript(LONG_CONTEXT_SUPPLY_SCHEMA)
        from .long_context_memory import SCHEMA as LONG_MEMORY_SCHEMA
        c.executescript(LONG_MEMORY_SCHEMA)
        from .downloads import SCHEMA as DOWNLOAD_SCHEMA
        c.executescript(DOWNLOAD_SCHEMA)
        from .self_evolution import SCHEMA as SELF_EVOLUTION_SCHEMA
        c.executescript(SELF_EVOLUTION_SCHEMA)
        from .blind_protocol import SCHEMA as BLIND_SCHEMA
        c.executescript(BLIND_SCHEMA)
        from .human_ai_tasks import SCHEMA as HUMAN_AI_TASK_SCHEMA
        c.executescript(HUMAN_AI_TASK_SCHEMA)
        from .human_ai_inventory import SCHEMA as HUMAN_INVENTORY_SCHEMA
        c.executescript(HUMAN_INVENTORY_SCHEMA)
        from .human_ai_plans import migrate as migrate_human_plans
        migrate_human_plans(c)
        from .plot_logic import SCHEMA as PLOT_LOGIC_SCHEMA
        c.executescript(PLOT_LOGIC_SCHEMA)
        for table, col, decl in MIGRATIONS:
            if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # Older queue rows had no lifecycle checkpoint. Preserve their known
        # terminal state instead of presenting saved/failed work as queued.
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='download_jobs'").fetchone():
            c.execute("UPDATE download_jobs SET checkpoint=CASE status WHEN 'saved' THEN 'saved' WHEN 'failed' THEN 'failed' "
                      "WHEN 'cancelled' THEN 'cancelled' WHEN 'interrupted' THEN 'interrupted' WHEN 'running' THEN 'collecting' "
                      "ELSE checkpoint END WHERE checkpoint='queued' AND status!='queued'")
        c.execute('CREATE INDEX IF NOT EXISTS ix_generation_job ON generation_runs(last_job_id)')
        c.execute('CREATE INDEX IF NOT EXISTS ix_download_source_status ON download_jobs(source_id,status)')
        c.execute('CREATE INDEX IF NOT EXISTS ix_download_retry ON download_jobs(status,retry_at)')
        c.execute("UPDATE generation_runs SET blocked_window='',error='' WHERE status='finished' AND (blocked_window!='' OR error!='')")
        if not c.execute("SELECT 1 FROM variants WHERE kind='human'").fetchone():
            c.execute("INSERT INTO variants(kind,name,description,status,created_at) VALUES('human','真人作者',"
                      "'真人写的小说片段，作为对照。',"
                      "'approved',?)", (now(),))
        from . import experiments
        c.executescript(experiments.SCHEMA)
        for table in ("batches", "batch_premises", "batch_variants", "batch_readers"):
            for action in ("INSERT", "UPDATE", "DELETE"):
                c.execute(f"CREATE TRIGGER IF NOT EXISTS revision_{table}_{action} AFTER {action} ON {table} "
                          "BEGIN UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='data_version'; END")
        _upgrade(c)
        from . import auth
        auth.init(c)


def get_meta(c, key):
    r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def set_meta(c, key, value):
    c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def _upgrade(c):
    """老数据回填，每一步只做一次。"""
    from . import llm, textutil
    if not get_meta(c, "texts_chars"):
        for r in c.execute("SELECT id, content, full_content FROM texts WHERE chars=0").fetchall():
            c.execute("UPDATE texts SET chars=? WHERE id=?", (textutil.nchars(r["full_content"] or r["content"]), r["id"]))
        set_meta(c, "texts_chars", 1)
    if not get_meta(c, "premise_target"):
        # 续写情境的目标字数：取真人那篇的完整正文
        for r in c.execute("SELECT p.id, t.full_content FROM premises p JOIN texts t ON t.premise_id=p.id "
                           "JOIN variants v ON v.id=t.variant_id WHERE v.kind='human' AND p.context!='' "
                           "AND p.target_chars=0").fetchall():
            c.execute("UPDATE premises SET target_chars=? WHERE id=?",
                      (min(textutil.nchars(r["full_content"]), config.CONT_MAX_CHARS), r["id"]))
        set_meta(c, "premise_target", 1)
    if not get_meta(c, "texts_spec"):
        # 普通情境的出题方式没变，旧文章补上指纹就不算过期；续写情境的旧文章留空，会被判为过期
        prem = {r["id"]: dict(r) for r in c.execute("SELECT * FROM premises WHERE context=''")}
        for r in c.execute("SELECT t.id, t.premise_id FROM texts t JOIN variants v ON v.id=t.variant_id "
                           "WHERE v.kind='prompt' AND t.spec=''").fetchall():
            if r["premise_id"] in prem:
                c.execute("UPDATE texts SET spec=? WHERE id=?", (llm.spec(prem[r["premise_id"]]), r["id"]))
        set_meta(c, "texts_spec", 1)


def revealed_texts(c, pid):
    """这位读者已经知道（或者下一次揭晓就会知道）是谁写的文章。擂台和单篇打分都不能再把它们发给他。"""
    out = set()
    if config.ARENA_REVEAL:
        for r in c.execute("SELECT text_a, text_b FROM battles WHERE participant_id=?", (pid,)):
            out.update((r["text_a"], r["text_b"]))
    if config.REVEAL_AFTER > 0:
        out.update(r["text_id"] for r in c.execute("SELECT text_id FROM judgments WHERE participant_id=?", (pid,)))
    return out


def issue(c, pid, mode, a, b=0, batch_id=None, split=""):
    """记下发给这位读者的题（擂台是一对，a 在左）。同一题再发一次（比如刷新），保留第一次的发题时间。"""
    c.execute("INSERT OR IGNORE INTO issues(participant_id,mode,text_a,text_b,issued_at,batch_id,split) VALUES(?,?,?,?,?,?,?)",
              (pid, mode, a, b, time.time(), batch_id, split))


def issued(c, pid, mode, a, b=0):
    """这道题发给过这位读者（左右顺序也要一致）就返回发题记录，否则 None。"""
    return c.execute("SELECT * FROM issues WHERE participant_id=? AND mode=? AND text_a=? AND text_b=?",
                     (pid, mode, a, b)).fetchone()


def pool(c, alias="v"):
    """进读者文章池的写法：已通过，并且不在 AI 预筛中（预筛的 screening 列由第 9 项加上，没加之前不起作用）。"""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(variants)")}
    return f"{alias}.status='approved'" + (f" AND {alias}.screening=0" if "screening" in cols else "")


def human_variant_id(c):
    return c.execute("SELECT id FROM variants WHERE kind='human' ORDER BY id LIMIT 1").fetchone()["id"]


def human_ai_variant_id(c):
    """Return the hidden AI writing group used by the on-demand human-vs-AI mode."""
    row = c.execute("SELECT id FROM variants WHERE internal=1 AND kind='prompt' AND name='人工仿写 AI' ORDER BY id LIMIT 1").fetchone()
    if row:
        return row["id"]
    from . import llm
    return c.execute(
        "INSERT INTO variants(kind,name,description,system_prompt,status,internal,created_at) VALUES('prompt',?,?,?,?,1,?)",
        ("人工仿写 AI", "根据人工片段提炼情境后生成的 AI 对照文章。", llm.HUMAN_AI_PRESET, "approved", now())).lastrowid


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
    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        return store.lock
    return _write_lock


class tx:
    """在已有连接上做一次写入：拿锁 → 写 → 提交 → 放锁。"""
    def __init__(self, c):
        self.c = c

    def __enter__(self):
        self.lock = getattr(self.c, 'transaction_lock', None) or write()
        self.lock.acquire()
        return self.c

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                self.c.commit()
            else:
                self.c.rollback()
        finally:
            self.lock.release()


def backup(tag="auto"):
    """在线备份到 <数据目录>/backups/，不用停服务。返回备份文件路径。"""
    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        item = store.backup(tag)
        return item.get("webViewLink") or "https://drive.google.com/file/d/" + item["id"] + "/view"
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dst = config.BACKUP_DIR / f"novel-blind-eval-{stamp}-{tag}.db"
    dst.touch(mode=0o600, exist_ok=True)
    if os.name != "nt":
        dst.chmod(0o600)
    with connect() as src:
        out = sqlite3.connect(str(dst))
        try:
            src.backup(out)
        finally:
            out.close()
    if tag == "auto":
        backups = [*config.BACKUP_DIR.glob("novel-blind-eval-*-auto.db"),
                   *config.BACKUP_DIR.glob("renwei-*-auto.db")]  # Retain legacy backups in the same rotation.
        old = sorted(backups, key=lambda f: f.stat().st_mtime)[:-max(1, config.BACKUP_KEEP)]
        for f in old:
            f.unlink(missing_ok=True)
    return dst


def ranking_key(c):
    return (get_meta(c, "database_id"), get_meta(c, "data_version"), getattr(c, "scope", "all"))


def stale_ids(c):
    from . import llm
    specs = {r["id"]: llm.spec(dict(r)) for r in c.execute("SELECT * FROM premises")}
    return [r["id"] for r in c.execute("SELECT t.id,t.premise_id,t.spec FROM texts t JOIN variants v ON v.id=t.variant_id "
                                      "JOIN premises p ON p.id=t.premise_id "
                                      "WHERE t.archived=0 AND v.kind='prompt' AND COALESCE(p.mode,'standard')='standard'")
            if r["premise_id"] in specs and r["spec"] != specs[r["premise_id"]]]


def archive_stale(c):
    c.executemany("UPDATE texts SET archived=1,active=0 WHERE id=?", ((tid,) for tid in stale_ids(c)))


class Snapshot(sqlite3.Connection):
    scope = "all"
    words = ()


def snapshot(c):
    """Capture under the store lock; callers compute on this private copy after releasing it."""
    from . import textutil
    out = sqlite3.connect(":memory:", factory=Snapshot, check_same_thread=False)
    out.row_factory = sqlite3.Row
    raw = c.serialize()
    out.deserialize(raw[:18] + b"\x01\x01" + raw[20:])
    out.words = tuple(textutil.load_banned(config.BANNED_WORDS_FILE))
    return out


def prepare_snapshot(c, purpose="ranking", batch_id=None, split=None):
    from . import experiments
    archive_stale(c)
    # On-demand reader samples are excluded from every analytical consumer,
    # including feedback and training exporters that do not use the rankings.
    c.execute("UPDATE texts SET archived=1 WHERE premise_id IN "
              "(SELECT id FROM premises WHERE mode='human_ai') OR variant_id IN "
              "(SELECT id FROM variants WHERE internal=1)")
    experiments.filter_snapshot(c, purpose, batch_id, split)
    c.commit()
    c.execute("PRAGMA query_only=ON")
    c.prepared = True
    return c


def analytical(purpose):
    """Apply the same exclusion policy to internal feedback/training callers."""
    def decorate(fn):
        def call(c, *args, **kwargs):
            if (isinstance(c, Snapshot) and getattr(c, "prepared", False)
                    and isinstance(c.scope, tuple) and c.scope[0] == purpose):
                return fn(c, *args, **kwargs)
            snap = snapshot(c)
            try:
                prepare_snapshot(snap, purpose)
                return fn(snap, *args, **kwargs)
            finally:
                snap.close()
        return call
    return decorate
