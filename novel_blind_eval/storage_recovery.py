"""Bounded, cancellable Drive reconnects. No business data or retry loop on disk."""
import random
import threading
import time

from . import config, drive, logs

MESSAGES = {
    'network': '暂时无法连接 Google，正在等待重试。',
    'temporary': 'Google 服务暂时不可用，正在等待重试。',
    'rate_limit': 'Google 暂时限制请求，按等待时间重试。',
    'authorization': 'Google 授权已失效，请在网页重新授权。',
    'configuration': 'Google OAuth 或 Drive API 配置需核对。',
    'permission': 'Google 账号或文件权限不足，请在网页处理。',
    'quota': 'Google 存储空间或每日配额不足，请处理后手动重连。',
    'conflict': '远端版本或文件身份发生变化，请在网页核对后重连。',
    'not_found': '无法核对唯一云盘主文件，请在网页检查目录后重连。',
    'cancelled': '自动恢复已暂停，可在网页手动重新连接。',
    'unknown': '云盘状态需要人工核对，请在网页重新连接。',
}


class Coordinator:
    maximum = 5

    def __init__(self, store, *, clock=time.time, client_factory=None):
        self.store, self.clock = store, clock
        self.client_factory = client_factory or (lambda cancel: drive.Client(cancel=cancel, create_workspace=False))
        self.lock, self.flight = threading.RLock(), threading.Lock()
        self.cancelled = threading.Event()
        self.phase, self.category, self.message = 'idle', '', ''
        self.attempts, self.next_at, self.generation = 0, None, 0
        self.busy = False
        self.reconciliation = ''

    def snapshot(self):
        with self.lock:
            return dict(state=self.phase, category=self.category, last_error=self.message,
                        attempts=self.attempts, maximum=self.maximum, next_retry_at=self.next_at,
                        busy=self.busy, reconciliation=self.reconciliation)

    def failure(self, exc, *, reset=False):
        # Store initialization can wrap a transport failure without exposing it.
        exc = getattr(exc, 'storage_failure', exc)
        category = getattr(exc, 'category', 'unknown')
        if category not in MESSAGES:
            category = 'unknown'
        with self.lock:
            if self.cancelled.is_set():
                self.phase, self.next_at = ('ready' if self.store.ready() else 'paused'), None
                return
            if reset:
                self.attempts = 0
            self.category, self.message = category, MESSAGES[category]
            self.busy = False
            if category == 'cancelled':
                self.phase, self.next_at = 'paused', None
            elif category == 'authorization':
                self.phase, self.next_at = 'needs_authorization', None
            elif not getattr(exc, 'retryable', False):
                self.phase, self.next_at = 'needs_action', None
            elif self.attempts >= self.maximum:
                self.phase, self.next_at = 'exhausted', None
            else:
                delay = max(random.uniform(1, 2) * 2 ** min(self.attempts, 4), getattr(exc, 'retry_after', None) or 0)
                self.phase, self.next_at = 'waiting', self.clock() + delay

    def notify(self, exc):
        with self.lock:
            # The outer reconnect owns this attempt's classification and count.
            if self.phase == 'probing':
                return
            self.failure(exc, reset=True)

    def succeeded(self):
        with self.lock:
            self.cancelled = threading.Event()
            self.phase, self.category, self.message = 'ready', '', ''
            self.attempts, self.next_at, self.busy = 0, None, False

    def cancel(self):
        with self.lock:
            self.cancelled.set()
            self.generation += 1
            self.next_at, self.busy = None, False
            self.phase = 'ready' if self.store.ready() else 'paused'
            return self.snapshot()

    def _check(self, generation, event):
        with self.lock:
            if event.is_set() or generation != self.generation:
                raise drive.Cancelled()

    def reconnect(self, client=None, *, automatic=False):
        from .cloud import Unavailable
        if not self.flight.acquire(blocking=False):
            if automatic:
                return False
            raise Unavailable('已有云盘连接核对正在进行，请稍后刷新状态')
        acquired = False
        try:
            # Never hold a recovery permit waiting behind a slow business write.
            acquired = self.store.lock.acquire(blocking=False)
            if not acquired or self.store.active_tasks or self.store.maintenance:
                with self.lock:
                    self.busy = True
                    if automatic:
                        self.next_at = self.clock() + .5
                if automatic:
                    return False
                raise Unavailable('云盘正在完成已有任务，请稍后重连；忙锁不是离线')
            with self.lock:
                if automatic and (self.phase != 'waiting' or self.cancelled.is_set()):
                    return False
                if not automatic:
                    self.cancelled.set()
                    self.cancelled = threading.Event()
                    self.generation += 1
                    self.attempts = 0
                event, generation = self.cancelled, self.generation
                self.phase, self.next_at, self.busy = 'probing', None, False
                self.attempts += 1
            try:
                self._check(generation, event)
                client = client or self.client_factory(event)
                self.store._attach(client, automatic=automatic, check=lambda: self._check(generation, event))
                self._check(generation, event)
                self.succeeded()
                return True
            except Exception as exc:
                self.failure(exc)
                if not automatic:
                    raise
                logs.event('drive.recovery', error=exc, category=self.category)
                return False
        finally:
            if acquired:
                self.store.lock.release()
            self.flight.release()

    def tick(self):
        with self.lock:
            due = self.phase == 'waiting' and self.next_at is not None and self.next_at <= self.clock()
        if not due:
            return False
        from . import updater
        if updater.draining.is_set():
            return False
        return self.reconnect(automatic=True)


_stop, _lock, _thread = threading.Event(), threading.Lock(), None


def start():
    global _thread
    if config.STORAGE_BACKEND != 'drive':
        return
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        def work():
            from . import cloud
            while not _stop.wait(.5):
                try:
                    cloud.store.recovery.tick()
                except Exception as exc:
                    cloud.store.recovery.notify(exc)
        _thread = threading.Thread(target=work, name='drive-recovery', daemon=True)
        _thread.start()


def stop():
    _stop.set()
    from . import cloud
    cloud.store.recovery.cancel()
    if _thread:
        _thread.join(1)
