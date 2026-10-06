"""Optional So Novel adapter, protocol 1. No platform credentials or Drive access.

Run with the supplied Docker definition: read-only root, bounded tmpfs, no swap.
Only operators may choose the upstream rules and allowlisted egress hosts.
"""
import configparser
import hmac
import ipaddress
import json
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

if __package__:
    from . import fanqie
else:  # Running /opt/collector/service.py directly in the image.
    import fanqie

REVISION = '76150dbd2827b4de97cde83cffb3ee367bc9be3a'
MAX_BYTES = 16 * 1024 * 1024
TIMEOUT = 600
LOCK = threading.Lock()


class Error(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def allowed_hosts():
    return {v.strip().lower() for v in os.environ.get('COLLECTOR_ALLOWED_HOSTS', '').split(',') if v.strip()}


def addresses(host, port):
    if host not in allowed_hosts() or port not in (80, 443):
        raise Error(403, 'Host is not allowlisted')
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not answers or any(not ipaddress.ip_address(a[4][0]).is_global for a in answers):
            raise Error(403, 'Non-public destination')
        return answers
    except OSError:
        raise Error(422, 'Source DNS lookup failed') from None


def validate_url(url):
    if not isinstance(url, str) or len(url) > 2000 or any(c.isspace() for c in url):
        raise Error(400, 'Invalid URL')
    try:
        p = urlsplit(url)
        if p.scheme not in ('https', 'http') or not p.hostname or p.username or p.password or p.fragment:
            raise Error(400, 'Expected a public HTTP(S) book URL')
        addresses(p.hostname, p.port or (443 if p.scheme == 'https' else 80))
        return p
    except ValueError:
        raise Error(400, 'Invalid URL') from None


def public_socket(host, port):
    # Pin the resolved address: do not resolve the host again when connecting.
    answers = addresses(host, port)
    for family, socktype, proto, _, addr in answers:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(15)
            sock.connect(addr)
            return sock
        except OSError:
            sock.close()
    raise Error(422, 'Source connection failed')


def relay(left, right):
    until = time.monotonic() + 60
    while time.monotonic() < until:
        ready, _, _ = select.select([left, right], [], [], 5)
        if not ready:
            continue
        for src in ready:
            data = src.recv(65536)
            if not data:
                return
            (right if src is left else left).sendall(data)
        until = time.monotonic() + 60


class EgressProxy(BaseHTTPRequestHandler):
    """Loopback-only HTTP proxy; validates every HTTP request / CONNECT target."""
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def do_CONNECT(self):
        try:
            p = urlsplit('https://' + self.path)
            if not p.hostname or p.port != 443 or p.path or p.username or p.password:
                raise Error(403, 'Invalid tunnel')
            with public_socket(p.hostname, 443) as remote:
                self.send_response(200)
                self.end_headers()
                relay(self.connection, remote)
        except (Error, OSError, ValueError):
            self.close_connection = True

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        try:
            p = validate_url(self.path)
            if p.scheme != 'http' or self.headers.get('Transfer-Encoding'):
                raise Error(403, 'Only bounded HTTP requests are supported')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 <= length <= 65536:
                raise Error(413, 'Request too large')
            with public_socket(p.hostname, p.port or 80) as remote:
                path = (p.path or '/') + ('?' + p.query if p.query else '')
                head = [f'{self.command} {path} HTTP/1.1', f'Host: {p.netloc}', 'Connection: close']
                excluded = {'host', 'connection', 'proxy-connection', 'proxy-authorization', 'upgrade'}
                head.extend(f'{k}: {v}' for k, v in self.headers.items() if k.lower() not in excluded)
                remote.sendall(('\r\n'.join(head) + '\r\n\r\n').encode('iso-8859-1') + self.rfile.read(length))
                while True:
                    part = remote.recv(65536)
                    if not part:
                        break
                    self.connection.sendall(part)
        except (Error, OSError, ValueError):
            pass
        finally:
            self.close_connection = True


def workspace_root():
    root = Path(os.environ.get('COLLECTOR_WORK_DIR', '/work')).resolve()
    # Explicit opt-out only for local development; never set in production.
    if os.environ.get('COLLECTOR_ALLOW_DISK') != '1':
        try:
            mounts = Path('/proc/self/mountinfo').read_text().splitlines()
            if not any(line.split()[4] == str(root) and ' - tmpfs ' in line for line in mounts):
                raise Error(503, 'Collector work directory must be a tmpfs mount')
        except OSError:
            raise Error(503, 'Use the supplied Linux Docker configuration') from None
    return root


def download(url):
    if fanqie.is_book_url(url):
        try:
            fanqie.book_id_from_url(url)
        except fanqie.Error as exc:
            raise Error(exc.status, str(exc)) from None
        if urlsplit(url).hostname not in allowed_hosts():
            raise Error(403, 'Host is not allowlisted')
        if not fanqie.enabled():
            raise Error(403, 'Fanqie adapter is disabled')
        if not LOCK.acquire(blocking=False):
            raise Error(409, 'Collector busy')
        try:
            return fanqie.Client(book_timeout=TIMEOUT, hosts=allowed_hosts()).download(url)
        except fanqie.Error as exc:
            raise Error(exc.status, str(exc)) from None
        finally:
            LOCK.release()
    validate_url(url)
    if not LOCK.acquire(blocking=False):
        raise Error(409, 'Collector busy')
    try:
        root = workspace_root()
        source = Path(os.environ.get('SONOVEL_HOME', '/opt/sonovel'))
        with tempfile.TemporaryDirectory(prefix='book-', dir=root) as tmp:
            work = Path(tmp)
            shutil.copytree(source / 'rules', work / 'rules')
            # All sources use the guarded proxy. This also tells BookParser not
            # to search unrelated third-party sites for a replacement cover.
            for rule_file in (work / 'rules').glob('*.json'):
                rules = json.loads(rule_file.read_text(encoding='utf-8-sig'))
                if not isinstance(rules, list):
                    continue
                for rule in rules:
                    rule['needProxy'] = True
                    rule['crawl'] = dict(concurrency=3, minInterval=500, maxInterval=1000, maxAttempts=2,
                                         retryMinInterval=2000, retryMaxInterval=4000)
                rule_file.write_text(json.dumps(rules, ensure_ascii=False), encoding='utf-8')
            cfg = configparser.ConfigParser(interpolation=None)
            cfg.read(source / 'config.ini', encoding='utf-8-sig')
            overrides = {'global': {'auto-update': '0', 'cf-bypass': '', 'gh-proxy': ''},
                         'download': {'download-path': 'downloads', 'extname': 'txt', 'txt-encoding': 'UTF-8',
                                      'preserve-chapter-cache': '0', 'enable-progressbar': '0'},
                         'crawl': {'concurrency': '3', 'min-interval': '500', 'max-interval': '1000',
                                   'max-retries': '2'}, 'web': {'enabled': '0'},
                         'proxy': {'enabled': '1', 'host': '127.0.0.1', 'port': str(PROXY_PORT)}}
            for section, values in overrides.items():
                if not cfg.has_section(section):
                    cfg.add_section(section)
                cfg[section].update(values)
            with (work / 'config.ini').open('w', encoding='utf-8') as f:
                cfg.write(f)
            cmd = ['java', '-Xmx384m', '-XX:-UsePerfData', '-Dfile.encoding=UTF-8', '-Dmode=cli',
                   '-Djava.io.tmpdir=' + str(work), '-Duser.home=' + str(work),
                   '-Dhttp.proxyHost=127.0.0.1', '-Dhttp.proxyPort=' + str(PROXY_PORT),
                   '-Dhttps.proxyHost=127.0.0.1', '-Dhttps.proxyPort=' + str(PROXY_PORT),
                   '-Dconfig.file=' + str(work / 'config.ini'), '-jar', str(source / 'app.jar'),
                   '--url', url, '--ext', 'txt']
            # No shell; no tokens passed to Java; all logs/caches live in the workspace.
            env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'JAVA_HOME', 'LD_LIBRARY_PATH')}
            env.update(HOME=str(work), TMPDIR=str(work))
            try:
                result = subprocess.run(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                raise Error(504, 'Book download timed out') from None
            if result.returncode != 0:
                raise Error(422, 'So Novel failed')
            # So Novel may exit zero after a chapter error: reject its error logs.
            for log in work.rglob('*.log'):
                if log.stat().st_size > 4 * 1024 * 1024:
                    raise Error(422, 'Excessive crawler errors')
                content = log.read_text(encoding='utf-8', errors='replace')
                if '[ERROR]' in content or ' ERROR ' in content:
                    raise Error(422, 'Chapter download errors; result not imported')
            files = list((work / 'downloads').glob('*.txt'))
            if len(files) != 1 or files[0].is_symlink():
                raise Error(422, 'Expected one completed TXT, not chapter caches')
            if files[0].stat().st_size > MAX_BYTES:
                raise Error(413, 'TXT exceeds 16 MiB')
            raw = files[0].read_bytes()
            if not raw or not raw.decode('utf-8-sig').strip():
                raise Error(422, 'Empty TXT')
            return raw
    finally:
        LOCK.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # No book URLs, query parameters, or tokens in access logs.

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def reply(self, status, raw, mime='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        secret = os.environ.get('NOVEL_COLLECTOR_TOKEN', '')
        return len(secret) >= 24 and hmac.compare_digest(self.headers.get('Authorization', '').encode(), ('Bearer ' + secret).encode())

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        try:
            if not self.authorized():
                raise Error(401, 'Unauthorized')
            if self.path == '/health' and self.command == 'GET':
                root = workspace_root()
                source = Path(os.environ.get('SONOVEL_HOME', '/opt/sonovel'))
                sonovel_ready = (source / 'app.jar').is_file() and (source / 'rules').is_dir() and bool(allowed_hosts())
                fanqie_ready = fanqie.ready(allowed_hosts())
                ready = root.is_dir() and (sonovel_ready or fanqie_ready)
                return self.reply(200, json.dumps(dict(engine='so-novel', protocol=1, revision=REVISION,
                                                       engines=['so-novel'] + (['fanqie'] if fanqie_ready else []), fanqie_enabled=fanqie.enabled(),
                                                       fanqie_ready=fanqie_ready,
                                                       fanqie_verified=False,
                                                       allowed_hosts=sorted(allowed_hosts()), ready=ready)).encode())
            if self.path != '/download' or self.command != 'POST':
                raise Error(404, 'Not found')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192 or self.headers.get('Transfer-Encoding'):
                raise Error(413, 'Request too large')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or set(body) != {'url'}:
                raise Error(400, 'Expected a URL object')
            return self.reply(200, download(body['url']), 'text/plain; charset=utf-8')
        except Error as e:
            self.reply(e.status, json.dumps({'error': e.message}).encode())
        except (ValueError, UnicodeError):
            self.reply(422, b'{"error":"Invalid request or TXT"}')
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.reply(500, b'{"error":"Collector configuration or runtime failure"}')


PROXY_PORT = 0


def main():
    global PROXY_PORT
    if len(os.environ.get('NOVEL_COLLECTOR_TOKEN', '')) < 24:
        raise SystemExit('Set NOVEL_COLLECTOR_TOKEN to at least 24 random ASCII characters')
    workspace_root()
    proxy = ThreadingHTTPServer(('127.0.0.1', 0), EgressProxy)
    PROXY_PORT = proxy.server_port
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', 8787), Handler).serve_forever()


if __name__ == '__main__':
    main()
