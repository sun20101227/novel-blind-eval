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
import urllib.error
import urllib.request
from urllib.parse import urlsplit

try:
    from . import fanqie_rank
except ImportError:  # Docker executes this file directly.
    import fanqie_rank

REVISION = '76150dbd2827b4de97cde83cffb3ee367bc9be3a'
MAX_BYTES = 16 * 1024 * 1024
TIMEOUT = 600
DISCOVERY_MAX_BYTES = 512 * 1024
DISCOVERY_MAX_ITEMS = 50
DISCOVERY_TIMEOUT = 30
LOCK = threading.Lock()


class Error(Exception):
    def __init__(self, status, message, code=''):
        self.status, self.message, self.code = status, message, code


def _host_values(name):
    return {v.strip().lower() for v in os.environ.get(name, '').split(',') if v.strip()}


def allowed_hosts():
    return _host_values('COLLECTOR_ALLOWED_HOSTS')


def discovery_allowed_hosts():
    return _host_values('COLLECTOR_DISCOVERY_ALLOWED_HOSTS')


def proxy_allowed_hosts():
    # The loopback proxy is shared by the Java downloader and discovery. Both
    # sets are explicit exact host names; neither accepts wildcards.
    return allowed_hosts() | discovery_allowed_hosts()


def addresses(host, port, hosts=None):
    if hosts is None:
        hosts = allowed_hosts()
    if host.lower() not in hosts or port not in (80, 443):
        raise Error(403, 'Host is not allowlisted')
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not answers or any(not ipaddress.ip_address(a[4][0]).is_global for a in answers):
            raise Error(403, 'Non-public destination')
        return answers
    except OSError:
        raise Error(422, 'Source DNS lookup failed') from None


def validate_url(url, hosts=None):
    if not isinstance(url, str) or len(url) > 2000 or any(c.isspace() for c in url):
        raise Error(400, 'Invalid URL')
    try:
        p = urlsplit(url)
        if p.scheme not in ('https', 'http') or not p.hostname or p.username or p.password or p.fragment:
            raise Error(400, 'Expected a public HTTP(S) book URL')
        addresses(p.hostname, p.port or (443 if p.scheme == 'https' else 80), hosts)
        return p
    except ValueError:
        raise Error(400, 'Invalid URL') from None


def public_socket(host, port):
    # Pin the resolved address: do not resolve the host again when connecting.
    answers = addresses(host, port, proxy_allowed_hosts())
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
            p = validate_url(self.path, proxy_allowed_hosts())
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
    parsed = validate_url(url)
    if parsed.hostname == fanqie_rank.HOST:
        raise Error(422, 'Fanqie text download backend is not configured')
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the discovery bearer token to a different endpoint.
        return None


def discovery_config(*, resolve=True):
    """Validate the optional operator-provided JSON ranking endpoint."""
    raw_url = os.environ.get('COLLECTOR_DISCOVERY_URL', '').strip()
    token = os.environ.get('COLLECTOR_DISCOVERY_TOKEN', '')
    hosts = discovery_allowed_hosts()
    if not raw_url or not token or not hosts:
        raise Error(503, 'Discovery not configured', 'discovery_unconfigured')
    if len(token) < 24 or len(token) > 4000 or not token.isascii() or any(c.isspace() for c in token):
        raise Error(503, 'Discovery configuration invalid', 'discovery_config')
    if len(raw_url) > 2000 or any(c.isspace() for c in raw_url):
        raise Error(503, 'Discovery configuration invalid', 'discovery_config')
    try:
        parsed = urlsplit(raw_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or
                parsed.password or parsed.query or parsed.fragment):
            raise Error(503, 'Discovery configuration invalid', 'discovery_config')
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if parsed.hostname not in hosts or port not in (80, 443):
            raise Error(503, 'Discovery configuration invalid', 'discovery_config')
        if resolve:
            addresses(parsed.hostname, port, hosts)
    except ValueError:
        raise Error(503, 'Discovery configuration invalid', 'discovery_config') from None
    return raw_url, token


def discovery_status():
    configured = bool(os.environ.get('COLLECTOR_DISCOVERY_URL', '').strip() and
                      os.environ.get('COLLECTOR_DISCOVERY_TOKEN', '') and
                      discovery_allowed_hosts())
    ready = False
    state = 'unconfigured'
    if configured:
        try:
            discovery_config(resolve=False)  # Health never waits for external DNS or a ranking request.
            ready = bool(PROXY_PORT)
            state = 'configured' if ready else 'proxy_unavailable'
        except Error:
            state = 'invalid'
    return dict(configured=configured, ready=ready,
                state=state, upstream_verified=False, protocol=1)


def _discovery_request(category, limit):
    """Fetch one bounded JSON response through the loopback egress proxy."""
    url, token = discovery_config()
    if not PROXY_PORT:
        raise Error(503, 'Discovery proxy unavailable', 'discovery_config')
    payload = json.dumps({'category': category, 'limit': limit}, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=payload, method='POST', headers={
        'Authorization': 'Bearer ' + token,
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    })
    return _discovery_fetch(req)


def _discovery_fetch(req):
    if not PROXY_PORT:
        raise Error(503, 'Discovery proxy unavailable', 'discovery_config')
    # Set the proxy on this request explicitly: urllib's ProxyHandler otherwise
    # honors NO_PROXY (including '*'), bypassing address pinning on some hosts.
    req.set_proxy('127.0.0.1:' + str(PROXY_PORT), 'http')
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=DISCOVERY_TIMEOUT) as response:
            if response.headers.get_content_type() != 'application/json':
                raise Error(502, 'Discovery response type invalid', 'discovery_protocol')
            raw = response.read(DISCOVERY_MAX_BYTES + 1)
            if len(raw) > DISCOVERY_MAX_BYTES:
                raise Error(413, 'Discovery response too large', 'discovery_protocol')
    except urllib.error.HTTPError as exc:
        code = ('Discovery endpoint redirected' if 300 <= exc.code < 400 else
                'Discovery authorization rejected' if exc.code in (401, 403) else
                'Discovery endpoint not found' if exc.code == 404 else
                'Discovery rate limited' if exc.code == 429 else
                'Discovery upstream unavailable' if exc.code >= 500 else
                'Discovery request rejected')
        exc.close()
        category = ('discovery_redirect' if 300 <= exc.code < 400 else
                    'discovery_auth' if exc.code in (401, 403) else
                    'discovery_rate_limited' if exc.code == 429 else
                    'discovery_protocol' if exc.code < 500 else 'discovery_unavailable')
        raise Error(502 if exc.code < 500 else 503, code, category) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Error(503, 'Discovery upstream unavailable', 'discovery_unavailable') from None
    try:
        return json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError):
        raise Error(502, 'Discovery response JSON invalid', 'discovery_protocol') from None


def discover_fanqie(category, limit):
    if os.environ.get('COLLECTOR_FANQIE_RANK_ENABLED') != '1':
        raise Error(503, 'Fanqie public ranking disabled', 'discovery_fanqie_config')
    try:
        url = fanqie_rank.query_url(category, limit)
    except ValueError:
        raise Error(400, 'Expected category such as 0_2_1139 and limit 1-10', 'discovery_fanqie_config') from None
    if fanqie_rank.HOST not in allowed_hosts() or fanqie_rank.HOST not in discovery_allowed_hosts():
        raise Error(503, 'Fanqie ranking host is not configured', 'discovery_fanqie_config')
    validate_url(url, discovery_allowed_hosts())
    # Public, credential-free request. Never send collector/external source tokens.
    result = _discovery_fetch(urllib.request.Request(url, headers={
        'Accept': 'application/json', 'User-Agent': 'NovelBlindEval-PublicRank/1.0'}))
    try:
        return fanqie_rank.parse_response(result, category, limit)
    except ValueError:
        raise Error(502, 'Fanqie ranking structure changed or access rejected', 'discovery_protocol') from None


def discover(category, limit):
    """Return normalized, authorized book entries from the configured endpoint."""
    result = _discovery_request(category, limit)
    if not isinstance(result, dict) or set(result) != {'items'} or not isinstance(result['items'], list):
        raise Error(502, 'Discovery response format invalid', 'discovery_protocol')
    if len(result['items']) > limit:
        raise Error(502, 'Discovery returned too many items', 'discovery_protocol')
    books = []
    for item in result['items']:
        if not isinstance(item, dict) or set(item) != {'item_id', 'title', 'url'}:
            raise Error(502, 'Discovery item format invalid', 'discovery_protocol')
        item_id = item['item_id']
        title = item['title']
        if (not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 120 or
                any(c.isspace() for c in item_id)):
            raise Error(502, 'Discovery item format invalid', 'discovery_protocol')
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
            raise Error(502, 'Discovery item format invalid', 'discovery_protocol')
        # Result URLs are book URLs and therefore use the source allowlist,
        # not the ranking endpoint allowlist.
        try:
            parsed = validate_url(item['url'])
        except Error:
            # A malformed or non-allowlisted upstream item is a protocol
            # failure, never a client error and never a reason to log the URL.
            raise Error(502, 'Discovery item URL invalid', 'discovery_protocol') from None
        books.append(dict(item_id=item_id.strip(), title=title.strip(),
                          url=parsed.geturl()))
    return books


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
        if status >= 400:
            self.close_connection = True
            self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(raw)
        if status >= 400:
            self.discard_rejected_body()

    def discard_rejected_body(self):
        """Finish a sent rejection without resetting late, small request bodies."""
        lengths = self.headers.get_all('Content-Length') or []
        if len(lengths) != 1 or self.headers.get('Transfer-Encoding'):
            return
        try:
            remaining = min(8192, int(lengths[0]) - getattr(self, '_body_bytes_read', 0))
        except ValueError:
            return
        deadline = time.monotonic() + .1
        try:
            self.wfile.flush()
            while remaining > 0:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                block = self.rfile.read1(min(8192, remaining))
                if not block:
                    break
                remaining -= len(block)
        except OSError:
            pass  # Response already sent; cleanup never invokes a download.

    def authorized(self):
        secret = os.environ.get('NOVEL_COLLECTOR_TOKEN', '')
        return len(secret) >= 24 and hmac.compare_digest(self.headers.get('Authorization', '').encode(), ('Bearer ' + secret).encode())

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        self._body_bytes_read = 0
        try:
            if not self.authorized():
                raise Error(401, 'Unauthorized')
            if self.path == '/health' and self.command == 'GET':
                root = workspace_root()
                source = Path(os.environ.get('SONOVEL_HOME', '/opt/sonovel'))
                ready = root.is_dir() and (source / 'app.jar').is_file() and (source / 'rules').is_dir() and bool(allowed_hosts())
                return self.reply(200, json.dumps(dict(engine='so-novel', protocol=1, revision=REVISION,
                                                       allowed_hosts=sorted(allowed_hosts()), ready=ready,
                                                       fanqie_ranking=dict(provider=fanqie_rank.PROVIDER,
                                                           configured=os.environ.get('COLLECTOR_FANQIE_RANK_ENABLED') == '1'
                                                               and fanqie_rank.HOST in allowed_hosts()
                                                               and fanqie_rank.HOST in discovery_allowed_hosts(),
                                                           download_ready=False, upstream_verified=False),
                                                       discovery=discovery_status()),
                                             separators=(',', ':')).encode())
            if self.path in ('/discover', '/discover/fanqie') and self.command == 'POST':
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192 or self.headers.get('Transfer-Encoding'):
                    raise Error(413, 'Request too large')
                raw = self.rfile.read(length)
                self._body_bytes_read = len(raw)
                body = json.loads(raw)
                if (not isinstance(body, dict) or set(body) != {'category', 'limit'} or
                        not isinstance(body.get('category'), str) or len(body['category']) > 80 or
                        not isinstance(body.get('limit'), int) or isinstance(body['limit'], bool) or
                        not 1 <= body['limit'] <= DISCOVERY_MAX_ITEMS):
                    raise Error(400, 'Expected category and limit')
                discoverer = discover_fanqie if self.path == '/discover/fanqie' else discover
                return self.reply(200, json.dumps({'items': discoverer(body['category'], body['limit'])},
                                                  ensure_ascii=False, separators=(',', ':')).encode())
            if self.path != '/download' or self.command != 'POST':
                raise Error(404, 'Not found')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192 or self.headers.get('Transfer-Encoding'):
                raise Error(413, 'Request too large')
            raw = self.rfile.read(length)
            self._body_bytes_read = len(raw)
            body = json.loads(raw)
            if not isinstance(body, dict) or set(body) != {'url'}:
                raise Error(400, 'Expected a URL object')
            return self.reply(200, download(body['url']), 'text/plain; charset=utf-8')
        except Error as e:
            self.reply(e.status, json.dumps({'error': e.message, **({'code': e.code} if e.code else {})}).encode())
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
