"""日志：写到 <数据目录>/logs/renwei.log（5MB 一个文件，留 5 个），同时打到终端（systemd、Docker 也能看到）。

各模块用 logging.getLogger("renwei") 记日志，这里只负责配置。口令和 API key 在写出去之前一律换成 ***：
环境变量里名字带 KEY / TOKEN / SECRET / PASSWORD 的值、管理口令（可能是自动生成的）、读者口令。
"""
import logging
import logging.handlers
import os
import re
import sys

from . import config

logger = logging.getLogger("renwei")
_handlers = []


def _secrets():
    vals = {v for k, v in os.environ.items() if re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}
    vals |= {config.ADMIN_TOKEN, config.ACCESS_TOKEN, config.LLM_API_KEY}
    # 太短的值（比如测试里的 "k"）替换了反而会把正常文字打码
    return sorted((v for v in vals if v and len(v) >= 6 and v != "EMPTY"), key=len, reverse=True)


def redact(text):
    for s in _secrets():
        text = text.replace(s, "***")
    return text


class _Redact(logging.Filter):
    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001  格式串和参数对不上时，原样记下，别让记日志本身把请求弄崩
            msg = f"{record.msg} {record.args}"
        record.msg, record.args = redact(msg), ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def path():
    return config.DATA_DIR / "logs" / "renwei.log"


def setup(console=logging.INFO):
    """配置 renwei 日志；重复调用会先撤掉上一次的配置。console 是终端里显示的最低级别，None 表示不打到终端。"""
    for h in _handlers:
        logger.removeHandler(h)
        h.close()
    _handlers.clear()
    path().parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(path(), maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setLevel(logging.INFO)
    _handlers.append(fh)
    if console is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(console)
        _handlers.append(sh)
    for h in _handlers:
        h.setFormatter(fmt)
        h.addFilter(_Redact())
        logger.addHandler(h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return path()


def tail(n=200):
    """日志文件最后 n 行（管理页“日志”用）。"""
    f = path()
    if not f.exists():
        return []
    with open(f, "rb") as fp:
        fp.seek(0, os.SEEK_END)
        fp.seek(max(0, fp.tell() - 512 * 1024))
        lines = fp.read().decode("utf-8", "replace").splitlines()
    return lines[-n:]
