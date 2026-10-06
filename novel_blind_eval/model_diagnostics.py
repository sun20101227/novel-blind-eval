"""Bounded, process-local diagnostics. No credentials or model output in results."""
import hashlib
import json
import secrets
import threading
import time
import urllib.request

from . import llm, config

_lock = threading.Lock()
_tasks = {}


def models(endpoint):
    req = urllib.request.Request(endpoint['base_url'].rstrip('/') + '/models',
                                 headers={'Authorization': 'Bearer ' + endpoint['key']})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read(2 * 1024 * 1024))
        return sorted({str(x['id']) for x in data.get('data', []) if isinstance(x, dict) and isinstance(x.get('id'), str)})[:500]
    except Exception as exc:
        raise llm.connection_error(exc) from None


def start(endpoint):
    from .generation_control import guard
    guard()
    stream = config.LLM_STREAM
    fingerprint = hashlib.sha256(json.dumps([endpoint, stream], sort_keys=True).encode()).hexdigest()
    with _lock:
        now = time.monotonic()
        for key in list(_tasks):
            if _tasks[key]['status'] != 'running' and now - _tasks[key]['created'] > 600:
                del _tasks[key]
        for key, task in _tasks.items():
            if task['fingerprint'] == fingerprint and task['status'] == 'running':
                return public(key, task)
        if sum(t['status'] == 'running' for t in _tasks.values()) >= 2:
            raise ValueError('已有模型连接测试在进行，请稍后重试')
        if len(_tasks) >= 32:
            del _tasks[next(k for k, t in _tasks.items() if t['status'] != 'running')]
        key = secrets.token_urlsafe(18)
        _tasks[key] = dict(created=now, fingerprint=fingerprint, status='running', message='正在等待模型响应…')

    def run():
        try:
            llm.chat([{'role': 'user', 'content': 'Reply with OK only.'}], ep=endpoint,
                     max_tokens=1024, timeout=45, attempts=1, stream=stream)
            result = dict(status='succeeded', message='模型连接成功。')
        except Exception as exc:
            result = dict(status='failed', message=str(exc if isinstance(exc, (llm.LLMError, llm.Blocked)) else llm.connection_error(exc)))
        with _lock:
            if key in _tasks:
                _tasks[key].update(result)
    try:
        threading.Thread(target=run, daemon=True).start()
    except BaseException:
        with _lock:
            _tasks.pop(key, None)
        raise
    return get(key)


def public(key, task):
    return dict(task_id=key, status=task['status'], message=task['message'], elapsed_seconds=round(time.monotonic()-task['created'], 1))


def get(key):
    with _lock:
        if key not in _tasks:
            raise ValueError('测试记录已过期或服务器已重启，请重新测试')
        return public(key, _tasks[key])
