"""所有配置都从环境变量读取（也可以写在项目根目录的 .env 文件里）。"""
import os
import secrets
from pathlib import Path
from . import credentials

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv():
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def env(name, default=""):
    return os.environ.get(name, default)


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _path(p):
    p = Path(p).expanduser()
    return p if p.is_absolute() else (ROOT / p).resolve()


SITE_NAME = env("SITE_NAME", "novel-blind-eval")
EMAIL_VERIFICATION_REQUIRED = env("EMAIL_VERIFICATION_REQUIRED", "1") != "0"
HOST = env("HOST", "0.0.0.0")
PORT = env_int("PORT", 8000)

# 数据目录：数据库、备份、导出、禁用词表、待导入的小说都放在这里。备份时复制整个目录即可。
DATA_DIR = _path(env("DATA_DIR", "data"))
# Existing local installations keep their database; new installations use the new name.
_default_db = DATA_DIR / "novel-blind-eval.db"
if not _default_db.exists() and (DATA_DIR / "renwei.db").is_file():
    _default_db = DATA_DIR / "renwei.db"
DB_PATH = _path(env("DB_PATH", str(_default_db)))
BACKUP_DIR = DATA_DIR / "backups"
EXPORT_DIR = DATA_DIR / "exports"
RAW_DIR = DATA_DIR / "raw"                       # 待导入的小说 txt
TRAIN_DIR = DATA_DIR / "train"                   # 导出的训练数据（run.py export-train）
BANNED_WORDS_FILE = DATA_DIR / "banned_words.txt"
STATIC_DIR = ROOT / "static"
STORAGE_BACKEND = env("STORAGE_BACKEND", "drive")
if STORAGE_BACKEND not in ("drive", "local"):
    raise ValueError("STORAGE_BACKEND 只能是 drive 或 local")
PUBLIC_URL = env("PUBLIC_URL", "http://localhost:8000").rstrip("/")


def _admin_token():
    """没在 .env 里设置时，生成一个并存进数据目录，重启后不变（公开数据的匿名编号也就稳定了）。"""
    tok = credentials.get("admin_token", env("ADMIN_TOKEN")) if STORAGE_BACKEND == "drive" else env("ADMIN_TOKEN")
    if tok:
        return tok, False
    if STORAGE_BACKEND == "drive":
        tok = secrets.token_urlsafe(24)
        credentials.save({"admin_token": tok})
        return tok, True
    f = DATA_DIR / ".admin_token"
    try:
        if f.exists() and f.read_text(encoding="utf-8").strip():
            return f.read_text(encoding="utf-8").strip(), True
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_urlsafe(18)
        f.write_text(tok, encoding="utf-8")
        return tok, True
    except OSError:
        return secrets.token_urlsafe(18), True


ADMIN_TOKEN, ADMIN_TOKEN_GENERATED = _admin_token()

# 读者口令：设了之后，读文章、打分、看排行榜都要先输入口令（适合只给群友用的私有部署）。
# 放了没有公开授权的真人文章时，一定要设置。
ACCESS_TOKEN = env("ACCESS_TOKEN", "")
PRIVATE = bool(ACCESS_TOKEN)
# Registration invitation policy is persisted with web settings. A missing
# legacy setting is resolved from ACCESS_TOKEN by integrations.settings().
INVITE_REQUIRED = env("INVITE_REQUIRED", "1" if STORAGE_BACKEND == "drive" or PRIVATE else "0") != "0"

REVEAL_AFTER = env_int("REVEAL_AFTER", 10)          # 每读几篇揭晓一次答案；0 = 不揭晓
# 擂台：投票后揭晓两边是哪种写法（揭晓过的文章不会再发给这位读者，避免“认答案”）
ARENA_REVEAL = env("ARENA_REVEAL", "1") == "1"
# 揭晓时说到什么程度：kind = 只说真人还是 AI；name = 连写法名一起说。
# 说写法名的话，读者读多了会认出某种写法的套路，之后见到就直接投反对票，比的就不是文笔了
REVEAL_DETAIL = env("REVEAL_DETAIL", "kind") if env("REVEAL_DETAIL", "kind") in ("kind", "name") else "kind"
# 擂台：一场读得比这个秒数还快，票只记录、不计入排名（两篇各 900 字左右，认真读至少要半分钟）
ARENA_MIN_SECONDS = env_int("ARENA_MIN_SECONDS", 20)
TRUST_PROXY = env("TRUST_PROXY", "0") == "1"        # 部署在 nginx 等反向代理后面时设为 1
RATE_LIMIT_PER_MIN = env_int("RATE_LIMIT_PER_MIN", 120)
# Bounded HTTP admission. Reserved slots are for health and administrator maintenance.
HTTP_MAX_WORKERS = max(4, min(64, env_int("HTTP_MAX_WORKERS", 8)))
HTTP_RESERVED_WORKERS = max(1, min(4, env_int("HTTP_RESERVED_WORKERS", 2)))
HTTP_QUEUE_LIMIT = max(16, min(256, env_int("HTTP_QUEUE_LIMIT", 128)))
HTTP_REQUEST_TIMEOUT = max(5, min(60, env_int("HTTP_REQUEST_TIMEOUT", 30)))
BACKGROUND_MAX_JOBS = max(1, min(4, env_int("BACKGROUND_MAX_JOBS", 2)))
BACKGROUND_QUEUE_LIMIT = max(0, min(16, env_int("BACKGROUND_QUEUE_LIMIT", 8)))
BACKGROUND_MAX_ARTICLES = max(1, min(2000, env_int("BACKGROUND_MAX_ARTICLES", 500)))
BACKGROUND_MAX_TOKENS = max(1000, min(10_000_000, env_int("BACKGROUND_MAX_TOKENS", 2_000_000)))
SUBMIT_LIMIT_PER_DAY = env_int("SUBMIT_LIMIT_PER_DAY", 5)
MAX_BODY = 1_000_000
BACKUP_EVERY_HOURS = env_float("BACKUP_EVERY_HOURS", 0)    # 默认关闭；Drive 定期备份尚未开放
BACKUP_KEEP = env_int("BACKUP_KEEP", 14)                   # 最多保留几份自动备份

LLM_BASE_URL = env("LLM_BASE_URL", "")
LLM_API_KEY = credentials.get("llm_api_key", env("LLM_API_KEY", "")) if STORAGE_BACKEND == "drive" else env("LLM_API_KEY", "")
LLM_MODEL = env("LLM_MODEL", "")
LLM_TEMPERATURE = env_float("LLM_TEMPERATURE", 0.9)
LLM_CONCURRENCY = env_int("LLM_CONCURRENCY", 3)
LLM_TIMEOUT = env_int("LLM_TIMEOUT", 300)
LLM_STREAM = env('LLM_STREAM', '1') != '0'
# 写法里自己填了接口地址（比如自己训练、用 vLLM 起服务的模型）时用的 API key；vLLM 没设 --api-key 时随便填什么都行
OTHER_LLM_API_KEY = env("OTHER_LLM_API_KEY", "EMPTY")
CHAPTER_CHARS = env_int("CHAPTER_CHARS", 2500)      # 让 AI 写一章多长
EXCERPT_CHARS = env_int("EXCERPT_CHARS", 900)       # 截给读者看的片段多长
CONTEXT_CHARS = env_int("CONTEXT_CHARS", 2500)      # 续写模式：给 AI 看多长的前文
CONT_MAX_CHARS = env_int("CONT_MAX_CHARS", 5000)    # 续写模式：AI 按真人这一章的字数写，最多写这么多（更长的章节只取前面这部分）

# 网页端更新（管理页「从 GitHub 更新」）。仓库是私有的，要一个只读令牌：
# GitHub → Settings → Developer settings → Fine-grained tokens，只选这个仓库，权限 Contents: Read-only
UPDATE_REPO = env("UPDATE_REPO", "sun20101227/novel-blind-eval")   # GitHub 上的“所有者/仓库名”
UPDATE_BRANCH = env("UPDATE_BRANCH", "main")
UPDATE_CHANNEL = env("UPDATE_CHANNEL", "branch")       # branch = main 分支；release = server-v* Release
UPDATE_RELEASE_PREFIX = env("UPDATE_RELEASE_PREFIX", "server-v")
GITHUB_TOKEN = env("GITHUB_TOKEN", "")              # 也可以在管理页里填（存在数据目录的 .github_token，优先用它）
UPDATE_API = env("UPDATE_API", "https://api.github.com")
UPDATE_GIT_URL = env("UPDATE_GIT_URL", "")          # git 克隆的安装从哪里拉；空 = 有令牌时用 https://github.com/<UPDATE_REPO>.git，没有就用 origin

# Server pilot quality and shared continuation cards.
JUDGE_MIN_SECONDS = max(0, env_int("JUDGE_MIN_SECONDS", 10))
ARENA_MIN_READERS = max(5, env_int("ARENA_MIN_READERS", 5))
BIBLE_CHAPTERS = 20
BIBLE_CHARS = 800
BIBLE_INPUT_CHARS = 60000
