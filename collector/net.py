"""Collector HTTPS transport: fixed hosts, pinned public DNS, absolute deadline.

No proxies, redirects, retries, cookies or platform credentials. DNS workers may
outlive a timeout but never perform I/O beyond resolution; their count is bounded.
"""
import http.client
import ipaddress
import socket
import threading
import time
import zlib

_resolver_slots = threading.BoundedSemaphore(2)


class Error(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


class Deadline:
    def __init__(self, timeout):
        self.end = time.monotonic() + timeout
        self.lock = threading.Lock()
        self.sockets = []
        self.expired = self.finished = False
        self.timer = threading.Timer(timeout, self.abort)
        self.timer.daemon = True
        self.timer.start()

    def check(self):
        remaining = self.end - time.monotonic()
        if self.expired or remaining <= 0:
            raise Error('Fanqie request deadline exceeded', 504)
        return remaining

    @staticmethod
    def stop(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()

    def watch(self, sock):
        with self.lock:
            if self.expired or time.monotonic() >= self.end:
                self.stop(sock)
                raise Error('Fanqie request deadline exceeded', 504)
            sock.settimeout(self.check())
            self.sockets.append(sock)
        return sock

    def connect(self, address, timeout=None, source_address=None):
        if not _resolver_slots.acquire(timeout=self.check()):
            raise Error('Fanqie DNS deadline exceeded', 504)
        ready, result = threading.Event(), []

        def resolve():
            try:
                result.append(socket.getaddrinfo(*address, type=socket.SOCK_STREAM))
            except Exception:
                result.append(None)
            finally:
                _resolver_slots.release()
                ready.set()

        threading.Thread(target=resolve, daemon=True).start()
        if not ready.wait(self.check()):
            raise Error('Fanqie DNS deadline exceeded', 504)
        self.check()
        answers = result[0]
        if not answers:
            raise Error('Fanqie DNS lookup failed')
        # Reject mixed public/private replies, then connect to the exact returned
        # sockaddr. TLS still verifies the original hostname (including SNI).
        if any(not ipaddress.ip_address(a[4][0]).is_global for a in answers):
            raise Error('Fanqie destination is not public', 403)
        for family, kind, proto, _, target in answers:
            sock = self.watch(socket.socket(family, kind, proto))
            try:
                sock.connect(target)
                self.check()
                return sock
            except OSError:
                sock.close()
        self.check()
        raise Error('Fanqie connection failed')

    def abort(self):
        with self.lock:
            if not self.finished:
                self.expired = True
                for sock in self.sockets:
                    self.stop(sock)

    def close(self):
        with self.lock:
            self.finished = True
            self.timer.cancel()
            for sock in self.sockets:
                self.stop(sock)


class HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, deadline):
        super().__init__(host, timeout=deadline.check())
        self.deadline = deadline
        self._create_connection = deadline.connect

    def connect(self):
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host,
                                              do_handshake_on_connect=False)
        self.deadline.watch(self.sock)
        self.sock.do_handshake()
        self.deadline.check()


def decompress(raw, encoding, limit):
    if encoding in ('', 'identity'):
        if len(raw) > limit:
            raise Error('Fanqie response exceeds size limit', 413)
        return raw
    if encoding not in ('gzip', 'deflate'):
        raise Error('Unsupported Fanqie content encoding')
    try:
        decoder = zlib.decompressobj(31 if encoding == 'gzip' else 15)
        data = decoder.decompress(raw, limit + 1)
        if len(data) > limit or decoder.unconsumed_tail:
            raise Error('Fanqie decompressed response exceeds size limit', 413)
        if not decoder.eof or decoder.unused_data:
            raise Error('Incomplete or trailing Fanqie compressed data')
        return data
    except zlib.error:
        raise Error('Invalid Fanqie compressed data') from None


def request(host, path, body, headers, timeout, limit, allowed_hosts):
    if host not in allowed_hosts or not path.startswith('/') or path.startswith('//') or any(ord(c) < 32 for c in path):
        raise Error('Fanqie destination is not allowed', 403)
    deadline = Deadline(timeout)
    connection = None
    try:
        connection = HTTPSConnection(host, deadline)
        connection.request('POST' if body is not None else 'GET', path, body, headers)
        response = connection.getresponse()
        deadline.check()
        # http.client does not follow Location. Never read or expose upstream
        # error bodies, which could contain device identifiers or HTML challenges.
        if response.status == 429:
            raise Error('Fanqie rate limit reached; retry later', 429)
        if response.status in (401, 403):
            raise Error('Fanqie denied access; check official client requirements', 403)
        if 300 <= response.status < 400:
            raise Error('Fanqie redirects are not supported')
        if response.status != 200:
            raise Error('Fanqie HTTP request failed')
        ctype = response.headers.get_content_type()
        if ctype not in ('application/json', 'text/json'):
            raise Error('Fanqie response is not JSON')
        if response.length is not None and response.length > limit:
            raise Error('Fanqie response exceeds size limit', 413)
        data = bytearray()
        while True:
            deadline.check()
            block = response.read1(min(65536, limit + 1 - len(data)))
            deadline.check()
            if not block:
                if response.length:
                    raise Error('Incomplete Fanqie response')
                break
            data.extend(block)
            if len(data) > limit:
                raise Error('Fanqie response exceeds size limit', 413)
        raw = decompress(bytes(data), response.headers.get('Content-Encoding', '').lower().strip(), limit)
        deadline.check()
        return raw
    except (OSError, http.client.HTTPException):
        if deadline.expired or time.monotonic() >= deadline.end:
            raise Error('Fanqie request deadline exceeded', 504) from None
        raise Error('Fanqie connection interrupted') from None
    finally:
        deadline.close()
        if connection is not None:
            connection.close()
