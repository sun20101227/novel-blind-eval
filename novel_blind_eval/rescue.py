"""Supervisor-only loopback rescue. Fixed actions, independent of app DB and HTTP."""
import hmac
import json
import os
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from .runtime import BoundedHTTPServer
from . import logs


class Service:
    def __init__(self, directory, root, updater, port, drain_timeout=120):
        self.directory, self.root, self.updater = Path(directory), Path(root).resolve(), updater
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        token_path = self.directory / 'token'
        try:
            with open(token_path, 'x', encoding='ascii', opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
                f.write(secrets.token_urlsafe(32))
        except FileExistsError:
            pass
        self.token = token_path.read_text(encoding='ascii').strip()
        if len(self.token) < 32:
            raise ValueError('救援令牌长度不足，请用主机管理员权限重新配置')
        self.lock = threading.Lock()
        self.process = None
        self.boot = ''
        self.command = None
        self.message = 'ready'
        self.drain_timeout = drain_timeout
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(1)

            def reply(self, value, status=200):
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                value = self.headers.get('Authorization', '')
                return not self.headers.get('Origin') and hmac.compare_digest(value.encode(), ('Bearer '+owner.token).encode())

            def do_GET(self):
                if not self.authorized():
                    return self.reply({'error': 'unauthorized'}, 401)
                if self.path != '/status':
                    return self.reply({'error': 'unknown action'}, 404)
                self.reply(owner.status())

            def do_POST(self):
                if not self.authorized():
                    return self.reply({'error': 'unauthorized'}, 401)
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if self.headers.get('Transfer-Encoding') or not 0 < size <= 1024 or self.path != '/action':
                        raise ValueError('invalid request')
                    data = json.loads(self.rfile.read(size))
                    owner.request(data)
                    self.reply({'ok': True, **owner.status()}, 202)
                except (ValueError, OSError) as exc:
                    logs.event('rescue.request', error=exc)
                    self.reply({'error': str(exc)}, 409)

        self.http = BoundedHTTPServer(('127.0.0.1', port), Handler,
                                      limits={'read': (2, 2), 'write': (1, 1)},
                                      pending_limit=16, header_timeout=1, queue_timeout=.5, backlog=16,
                                      honor_drain=False, classify=lambda h: 'read' if h.startswith(b'GET ') else 'write')
        self.thread = threading.Thread(target=self.http.serve_forever, name='rescue', daemon=True)
        self.thread.start()

    def attach(self, process, boot):
        with self.lock:
            self.process, self.boot = process, boot
        (self.directory / 'drain').unlink(missing_ok=True)

    def heartbeat(self):
        try:
            data = json.loads((self.directory / 'heartbeat.json').read_text(encoding='utf-8'))
            if data.get('boot') == self.boot and 0 <= time.time()-data.get('at', 0) < 3:
                return data
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def status(self):
        with self.lock:
            return dict(supervisor_alive=True, process_alive=bool(self.process and self.process.poll() is None),
                        pid=getattr(self.process, 'pid', None), heartbeat=self.heartbeat(),
                        paused=(self.directory / 'paused').exists(),
                        pending=self.command['action'] if self.command else None, result=self.message,
                        events=logs.tail(20))

    def request(self, data):
        if not isinstance(data, dict) or set(data)-{'action', 'acknowledge'}:
            raise ValueError('invalid action')
        action = data.get('action')
        if action not in ('pause', 'resume', 'restart', 'rollback', 'force-restart'):
            raise ValueError('unknown action')
        if action == 'force-restart' and data.get('acknowledge') != 'inflight-may-be-uncertain':
            raise ValueError('force restart requires acknowledgement: inflight-may-be-uncertain')
        with self.lock:
            if self.command:
                raise ValueError('one recovery action is already pending')
            logs.event('rescue.'+action)
            if action == 'resume':
                (self.directory / 'paused').unlink(missing_ok=True)
                (self.directory / 'drain').unlink(missing_ok=True)
                self.message = 'resumed; saved jobs require their existing retry/resume flow'
                return
            (self.directory / 'paused').touch(mode=0o600)
            if action == 'pause':
                self.message = 'paused; in-flight calls still save their results'
                return
            current = self.updater.state()
            if current.get('pending') or current.get('recover_backup'):
                raise ValueError('upgrade/recovery is pending; use host console for stalled bootstrap')
            target = self.rollback_state(current) if action == 'rollback' else None
            drain_id = secrets.token_hex(16)
            (self.directory / 'drain').write_text(drain_id, encoding='ascii')
            self.command = dict(action=action, deadline=time.monotonic()+self.drain_timeout,
                                target=target, expected=current, drain_id=drain_id)
            self.message = 'waiting for confirmed writes and active work to drain'

    def rollback_state(self, current):
        if not current.get('previous'):
            raise ValueError('no recorded previous release')
        releases = (self.updater.directory() / 'releases').resolve()
        target = Path(current['previous']).resolve()
        live = Path(current['current']).resolve()
        for path in (target, live):
            if path != self.root and not path.is_relative_to(releases):
                raise ValueError('release path is outside this installation')
        try:
            old = json.loads((target / '.novel-blind-eval-release.json').read_text(encoding='utf-8'))
            new = json.loads((live / '.novel-blind-eval-release.json').read_text(encoding='utf-8'))
            if old.get('protocol') != 1 or old.get('data_capabilities', 0) < max(2, new.get('data_capabilities', 0)):
                raise ValueError('incompatible data capabilities')
            if not (target / 'run.py').is_file():
                raise ValueError('missing release entrypoint')
        except (OSError, ValueError, TypeError):
            raise ValueError('rollback cannot preserve current data; use reviewed recovery procedure') from None
        return dict(current=str(target), sha=current.get('previous_sha', 'initial'),
                    previous=str(live), previous_sha=current.get('sha', 'initial'), pending=False,
                    result='管理员救援回滚代码，保留当前业务数据；后台保持暂停')

    def poll(self):
        """Called only by the supervisor, never by request threads."""
        with self.lock:
            command = self.command
            if not command:
                return
            alive = self.process is not None and self.process.poll() is None
            heartbeat = self.heartbeat()
            drained = heartbeat.get('drained') is True and heartbeat.get('drain_id') == command['drain_id']
            force = command['action'] == 'force-restart'
            if alive and not drained and not force:
                if time.monotonic() >= command['deadline']:
                    self.message = 'blocked: business did not drain; paused; no process was killed'
                    self.command = None
                    (self.directory / 'drain').unlink(missing_ok=True)
                return
            if self.updater.state() != command['expected']:
                self.message = 'blocked: release state changed during drain'
                self.command = None
                (self.directory / 'drain').unlink(missing_ok=True)
                return
        # Do not hold the status lock while the child exits or is killed.
        try:
            if alive:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
            if command['target']:
                self.updater.save_state(command['target'])
            with self.lock:
                self.message = ('forced restart; inspect uncertain calls before retrying' if force else
                                'restart approved after drain; background remains paused')
        finally:
            with self.lock:
                self.command = None

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(2)
