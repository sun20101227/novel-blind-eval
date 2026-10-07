"""Finite HTTP lanes and background admission; no account/authentication policy."""
import os
import queue
import selectors
import socket
import threading
import time
import functools
import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer
from pathlib import Path
from urllib.parse import urlsplit


class Busy(Exception):
    pass


class Paused(ValueError):
    uncertain = False


class Pool:
    def __init__(self, workers, waiting, name):
        self.workers, self.waiting = workers, waiting
        self.executor = ThreadPoolExecutor(workers, thread_name_prefix=name)
        self.lock = threading.Lock()
        self.used = self.active = self.peak = self.rejected = 0

    def reserve(self):
        with self.lock:
            if self.used >= self.workers + self.waiting:
                self.rejected += 1
                raise Busy('服务器任务容量已满，请稍后重试')
            self.used += 1
            self.peak = max(self.peak, self.used)
        return Lease(self)

    def run(self, lease, fn, *args):
        def invoke():
            with self.lock:
                self.active += 1
            try:
                return fn(*args)
            finally:
                with self.lock:
                    self.active -= 1
                lease.close()
        try:
            future = self.executor.submit(invoke)
            # A cancelled queued future never enters invoke()/finally.
            future.add_done_callback(lambda result: lease.close() if result.cancelled() else None)
            return future
        except BaseException:
            lease.close()
            raise

    def snapshot(self):
        with self.lock:
            return dict(active=self.active, queued=self.used-self.active, workers=self.workers,
                        queue_limit=self.waiting, peak=self.peak, rejected=self.rejected)

    def close(self):
        self.executor.shutdown(wait=False)


class Lease:
    def __init__(self, pool):
        self.pool, self.closed = pool, False

    def close(self):
        with self.pool.lock:
            if not self.closed:
                self.closed = True
                self.pool.used -= 1


def paused():
    location = os.environ.get('NOVEL_RUNTIME_CONTROL')
    return bool(location and any((Path(location) / name).exists() for name in ('paused', 'drain')))


def draining():
    location = os.environ.get('NOVEL_RUNTIME_CONTROL')
    return bool(location and (Path(location) / 'drain').exists())


_periodic_lock = threading.Lock()
_periodic_active = 0


def periodic(fn):
    """Account for timer work so a rescue drain cannot miss a new background write."""
    @functools.wraps(fn)
    def invoke(*args, **kwargs):
        global _periodic_active
        with _periodic_lock:
            if paused():
                return False
            _periodic_active += 1
        try:
            return fn(*args, **kwargs)
        finally:
            with _periodic_lock:
                _periodic_active -= 1
    return invoke


def limited_futures(executor, fn, items, limit):
    """Keep only `limit` futures alive, including on Python 3.12."""
    items = iter(items)
    pending = deque()
    for _ in range(limit):
        try:
            pending.append(executor.submit(fn, next(items)))
        except StopIteration:
            break
    try:
        while pending:
            yield pending.popleft()
            try:
                pending.append(executor.submit(fn, next(items)))
            except StopIteration:
                pass
    finally:
        for future in pending:
            future.cancel()


_background = None
_background_lock = threading.Lock()


def background():
    global _background
    from . import config
    with _background_lock:
        if _background is None:
            _background = Pool(config.BACKGROUND_MAX_JOBS, config.BACKGROUND_QUEUE_LIMIT, 'generation')
        return _background


class BoundedHTTPServer(HTTPServer):
    """Nonblocking header admission, then bounded independent request pools.

    Only complete headers consume workers. Peeked bytes remain for the standard
    handler, so existing body limits, authentication and CSRF stay authoritative.
    Rejections happen before invoking any business operation.
    """
    allow_reuse_address = True

    def __init__(self, address, handler, *, limits=None, header_timeout=3, queue_timeout=.25,
                 pending_limit=128, backlog=128, classify=None, honor_drain=True):
        self.request_queue_size = backlog
        super().__init__(address, handler)
        self.header_timeout, self.queue_timeout = header_timeout, queue_timeout
        self.classify, self.honor_drain = classify or self.lane, honor_drain
        self.pending_limit = max(1, min(256, pending_limit))
        limits = limits or {'read': (8, 8), 'write': (4, 8), 'cpu': (2, 2),
                            'control': (2, 4), 'health': (2, 8), 'upload': (1, 1)}
        self.pools = {name: Pool(*values, 'http-'+name) for name, values in limits.items()}
        self.incoming = queue.Queue(pending_limit)
        self.header_slots = threading.BoundedSemaphore(self.pending_limit)
        self.stopping = threading.Event()
        self.pending = 0
        self.peak_pending = 0
        self.rejected = 0
        self.ingress = threading.Thread(target=self._headers, name='http-headers', daemon=True)
        self.ingress.start()

    @staticmethod
    def lane(header):
        method, target, _ = header.split(b'\r\n', 1)[0].split(b' ', 2)
        path = urlsplit(target.decode('ascii')).path.rstrip('/') or '/'
        if method == b'GET' and path == '/api/health':
            return 'health'
        if (method == b'GET' and path == '/api/admin/system') or path in {
                '/api/admin/system/reconnect', '/api/admin/system/recovery/cancel',
                '/api/admin/system/oauth/start', '/api/admin/system/oauth/callback'}:
            return 'control'
        if method in (b'POST', b'PUT') and path in {
                '/api/admin/system/restore', '/api/admin/system/books', '/api/admin/system/import',
                '/api/user/books', '/api/user/texts', '/api/admin/ops/upload',
                '/api/automation/v1/texts', '/api/admin/automation/texts'}:
            return 'upload'
        if method == b'GET' and (path.startswith('/api/results') or path == '/api/arena' or path.endswith('/export')):
            return 'cpu'
        if method == b'GET' and (path in {
                '/', '/read', '/results', '/submit', '/admin', '/about', '/workspace', '/jobs', '/library',
                '/update', '/login', '/settings', '/integrations', '/operations', '/experiments',
                '/participate', '/automation', '/uploads', '/api/config', '/api/batches',
                '/api/admin/jobs', '/api/admin/generation-schedules', '/api/admin/workspace',
                '/api/admin/overview', '/api/admin/texts', '/api/admin/settings',
                '/api/admin/settings/model-test', '/api/admin/logs', '/api/admin/strategies',
                '/api/admin/batches', '/api/admin/model-groups', '/api/admin/model-profiles',
                '/api/admin/model-routing'} or path.startswith('/static/')):
            return 'read'
        # GET can write (battle issuance, accounts and management operations).
        return 'write'

    def reject(self, request, status=503):
        self.rejected += 1
        payload = b'{"error":"capacity or request deadline exceeded; retry later"}'
        try:
            request.setblocking(False)
            # Unread request bytes can reset TCP and discard our 503 on Windows.
            # Drain only a bounded prefix already available, never wait on input.
            try:
                request.recv(65536)
            except OSError:
                pass
            request.send(b'HTTP/1.0 ' + str(status).encode() + b' Busy\r\nConnection: close\r\n'
                         b'Content-Type: application/json\r\nCache-Control: no-store\r\nRetry-After: 1\r\n'
                         b'Content-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def process_request(self, request, address):
        # Brief accept-side backpressure lets the header dispatcher make room.
        # It also avoids resetting bursts before clients can send their headers.
        # At most one accepted socket waits here; workers never wait on admission.
        if self.stopping.is_set() or not self.header_slots.acquire(timeout=.025):
            self.reject(request)
            return
        try:
            self.incoming.put_nowait((request, address, time.monotonic()))
        except queue.Full:
            self.header_slots.release()
            self.reject(request)

    def _headers(self):
        pending = {}
        with selectors.DefaultSelector() as selector:
            while not self.stopping.is_set():
                while True:
                    try:
                        request, address, since = self.incoming.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        request.setblocking(False)
                        selector.register(request, selectors.EVENT_READ)
                    except OSError:
                        self.header_slots.release()
                        self.shutdown_request(request)
                        continue
                    pending[request] = (address, since)
                self.pending = len(pending)
                self.peak_pending = max(self.peak_pending, self.pending)
                if not pending:
                    # Windows select() rejects an empty descriptor set.
                    self.stopping.wait(.002)
                    continue
                for key, _ in selector.select(.005):
                    request = key.fileobj
                    address, since = pending[request]
                    try:
                        header = request.recv(16385, socket.MSG_PEEK)
                        if not header:
                            raise ValueError('closed')
                        end = header.find(b'\r\n\r\n')
                        if end < 0:
                            if len(header) <= 16384:
                                continue
                            raise ValueError('headers too long')
                        if end + 4 > 16384:
                            raise ValueError('headers too long')
                        lane = self.classify(header[:end])
                        if lane not in self.pools:
                            raise ValueError('unsupported request lane')
                    except (OSError, ValueError, UnicodeError):
                        selector.unregister(request)
                        pending.pop(request)
                        self.header_slots.release()
                        self.reject(request, 400)
                        continue
                    selector.unregister(request)
                    pending.pop(request)
                    self.header_slots.release()
                    try:
                        pool = self.pools[lane]
                        lease = pool.reserve()
                    except Busy:
                        self.reject(request)
                        continue
                    request.settimeout(5)
                    try:
                        pool.run(lease, self._dispatch_socket, request, address, time.monotonic(), lane)
                    except RuntimeError:
                        self.reject(request)
                now = time.monotonic()
                for request, (_, since) in list(pending.items()):
                    if now-since >= self.header_timeout:
                        selector.unregister(request)
                        pending.pop(request)
                        self.header_slots.release()
                        self.reject(request, 408)
                # MSG_PEEK leaves incomplete headers readable; avoid a busy loop.
                if pending:
                    self.stopping.wait(.002)
            for request in pending:
                self.shutdown_request(request)
                self.header_slots.release()
        while True:
            try:
                self.shutdown_request(self.incoming.get_nowait()[0])
                self.header_slots.release()
            except queue.Empty:
                break

    def _dispatch_socket(self, request, address, queued, lane):
        if time.monotonic()-queued > self.queue_timeout or (self.honor_drain and draining() and lane != 'health'):
            self.reject(request)
            return
        try:
            self.finish_request(request, address)
        except (OSError, TimeoutError):
            pass
        except Exception:
            self.handle_error(request, address)
        finally:
            self.shutdown_request(request)

    def runtime_metrics(self):
        return dict(lanes={name: pool.snapshot() for name, pool in self.pools.items()},
                    pending_headers=self.pending, peak_headers=self.peak_pending,
                    rejected=self.rejected, background=_background.snapshot() if _background else {})

    def server_close(self):
        super().server_close()
        self.stopping.set()
        self.ingress.join(2)
        for pool in self.pools.values():
            pool.close()


class Monitor:
    """Local operational telemetry only; never serializes database contents."""
    def __init__(self, server):
        self.server = server
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name='runtime-monitor', daemon=True)
        if os.environ.get('NOVEL_RUNTIME_CONTROL'):
            self.thread.start()

    def snapshot(self):
        from . import config, cloud, models, model_diagnostics, updater
        metrics = self.server.runtime_metrics()
        lanes = metrics['lanes']
        idle = all(not p['active'] and not p['queued'] for name, p in lanes.items() if name != 'health')
        with _periodic_lock:
            metrics['periodic_active'] = _periodic_active
            idle = idle and not _periodic_active
        with models._slots:
            metrics['models'] = dict(active=models._inflight, waiting=len(models._waiting))
            idle = idle and not models._inflight and not models._waiting
        with model_diagnostics._lock:
            idle = idle and not any(t['status'] == 'running' for t in model_diagnostics._tasks.values())
        discovery = models._discovery_pool.snapshot()
        background = metrics['background']
        idle = idle and not (discovery['active'] + discovery['queued'])
        idle = idle and not (background.get('active', 0) + background.get('queued', 0))
        idle = idle and not updater._lock.locked()
        if config.STORAGE_BACKEND == 'drive':
            locked = cloud.store.lock.acquire(blocking=False)
            try:
                metrics['cloud_writer_busy'] = not locked
                idle = idle and locked and not cloud.store.active_tasks and not cloud.store.maintenance
            finally:
                if locked:
                    cloud.store.lock.release()
        try:
            drain_id = (Path(os.environ['NOVEL_RUNTIME_CONTROL']) / 'drain').read_text(encoding='ascii')
        except FileNotFoundError:
            drain_id = ''
        return dict(boot=os.environ.get('NOVEL_BLIND_EVAL_BOOT_ID', ''), at=time.time(), drain_id=drain_id,
                    drained=bool(drain_id and idle), paused=paused(), metrics=metrics)

    def run(self):
        directory = Path(os.environ['NOVEL_RUNTIME_CONTROL'])
        while not self.stop.is_set():
            try:
                payload = self.snapshot()
                temporary = directory / 'heartbeat.new'
                temporary.write_text(json.dumps(payload), encoding='utf-8')
                temporary.replace(directory / 'heartbeat.json')
            except (OSError, ValueError):
                pass  # Missing telemetry never authorizes a safe restart.
            self.stop.wait(.25)

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(2)
