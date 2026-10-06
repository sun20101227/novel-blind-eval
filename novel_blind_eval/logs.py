"""Bounded, payload-free diagnostics. Drive deployments never create log files."""
import logging
import re
import threading
import uuid
from collections import deque

_lines = deque(maxlen=200)
_lock = threading.Lock()
logger = logging.getLogger("novel-blind-eval")


def event(operation, *, error=None, elapsed=None):
    # Accept operation identifiers only, never exception messages, URLs or payloads.
    operation = re.sub(r"[^a-zA-Z0-9_.-]", "_", operation)[:60]
    number = uuid.uuid4().hex[:12] if error else ""
    text = operation
    if error:
        text += " error=" + number + " type=" + type(error).__name__
    if elapsed is not None:
        text += f" elapsed_ms={max(0, int(elapsed * 1000))}"
    with _lock:
        _lines.append(text)
    logger.log(logging.ERROR if error else logging.INFO, text)
    return number


def tail(n=200):
    with _lock:
        return list(_lines)[-min(200, max(1, n)):]


def setup():
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
