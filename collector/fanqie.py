"""Experimental adapter based on the supplied recovered client, not an official SDK.

Only the optional collector needs cryptography. No device/key/TXT files are
written. The recovered registration payload and unsigned API contract have not
been verified against live Fanqie responses; refusal stops the entire download.
"""
import base64
import json
import os
import re
import time
import uuid
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit

try:
    from . import net
except ImportError:  # Docker entrypoint imports modules from /opt/collector.
    import net

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:
    Cipher = algorithms = modes = None

Error = net.Error
MAX_BYTES = 16 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
MAX_CHAPTER = 1024 * 1024
MAX_CHAPTERS = 5000
BATCH_SIZE = 20
TIMEOUT = 30
BOOK_TIMEOUT = 600
MIN_INTERVAL = .5
APP_HOST = 'api5-normal-sinfonlinec.fqnovel.com'
WEB_HOST = 'fanqienovel.com'
REGISTER_HOST = 'log.snssdk.com'
OFFICIAL_HOSTS = frozenset((APP_HOST, WEB_HOST, REGISTER_HOST))
EP_DETAIL = '/reading/bookapi/detail/v/'
EP_DIRECTORY = '/reading/bookapi/directory/all_items/v/'
EP_BATCH_FULL = '/reading/reader/batch_full/v/'
EP_READER_FULL = '/reading/reader/full/v/'
EP_REGISTERKEY = '/reading/crypt/registerkey'
EP_WEB_DIRECTORY = '/api/reader/directory/detail'
DEVICE_REGISTER_PATH = '/service/2/device_register/'
# Protocol constant from the supplied reconstructed client; not an account key.
AES_KEY_FIXED = bytes.fromhex('ac25c67ddd8f38c1b37a2348828e222e')
VERSION_CODE = 57700
VERSION_NAME = '3.7.0-rc.25-fanqie-xiaoshuosdk'


def enabled():
    return os.environ.get('COLLECTOR_ENABLE_FANQIE', '0').lower().strip() in ('1', 'true', 'yes')


def ready(hosts):
    return enabled() and Cipher is not None and OFFICIAL_HOSTS.issubset(hosts)


def is_book_url(url):
    try:
        return urlsplit(url).hostname in (WEB_HOST, 'www.' + WEB_HOST)
    except (TypeError, ValueError):
        return False


def book_id_from_url(url):
    try:
        if not isinstance(url, str) or len(url) > 2000 or any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError()
        p = urlsplit(url)
        if (p.scheme != 'https' or p.hostname not in (WEB_HOST, 'www.' + WEB_HOST)
                or p.port not in (None, 443) or p.username or p.password or p.fragment or p.query):
            raise ValueError()
        match = re.fullmatch(r'/page/([0-9]{1,24})/?', p.path)
        if not match:
            raise ValueError()
        return match[1]
    except (ValueError, TypeError):
        raise Error('Expected an HTTPS Fanqie /page/<book ID> URL without query or fragment', 400) from None


def _id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not re.fullmatch(r'[1-9][0-9]{0,23}', str(value)):
        raise Error('Fanqie response contains an invalid ID')
    return str(value)


def _title(value, limit=160):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise Error('Fanqie metadata is invalid')
    return value.strip()


def decrypt_blob(blob, key, limit=MAX_CHAPTER):
    if Cipher is None:
        raise Error('Fanqie crypto dependency is missing; rebuild collector', 503)
    if len(key) != 16 or len(blob) < 32 or len(blob) % 16 or len(blob) > limit + 32:
        raise Error('Invalid Fanqie encrypted payload')
    dec = Cipher(algorithms.AES(key), modes.CBC(blob[:16])).decryptor()
    plain = dec.update(blob[16:]) + dec.finalize()
    pad = plain[-1]
    if not 1 <= pad <= 16 or plain[-pad:] != bytes([pad]) * pad:
        raise Error('Invalid Fanqie payload padding')
    plain = plain[:-pad]
    return net.decompress(plain, 'gzip' if plain.startswith(b'\x1f\x8b') else '', limit)


def _decode(value, limit):
    if not isinstance(value, str) or len(value) > ((limit + 34) // 3) * 4:
        raise Error('Invalid Fanqie base64 payload')
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        raise Error('Invalid Fanqie base64 payload') from None


def decrypt_seed(seed):
    key = decrypt_blob(_decode(seed, 64), AES_KEY_FIXED, 64)
    if len(key) != 16:
        raise Error('Fanqie returned an invalid content key')
    return key


def decrypt_chapter(content, key):
    return decrypt_blob(_decode(content, MAX_CHAPTER), key)


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.blocked = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.blocked += 1
        if tag in ('p', 'div', 'br') and not self.blocked:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.blocked = max(0, self.blocked - 1)
        if tag in ('p', 'div') and not self.blocked:
            self.parts.append('\n')

    def handle_data(self, value):
        if not self.blocked:
            self.parts.append(value)


def chapter_text(raw):
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError:
        raise Error('Fanqie chapter is not UTF-8') from None
    if '\x00' in text or text.lstrip().lower().startswith(('<!doctype', '<html')):
        raise Error('Fanqie chapter contains a block page or invalid text')
    if re.search(r'</?(?:p|div|br|span|script|style)\b', text, re.I):
        parser = _PlainText()
        parser.feed(text)
        parser.close()
        text = ''.join(parser.parts)
    text = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
    if not text:
        raise Error('Fanqie chapter is empty')
    return text


class Client:
    def __init__(self, timeout=TIMEOUT, book_timeout=BOOK_TIMEOUT, hosts=None):
        self.timeout, self.end = timeout, time.monotonic() + book_timeout
        self.hosts = set(hosts if hosts is not None else os.environ.get('COLLECTOR_ALLOWED_HOSTS', '').lower().replace(' ', '').split(','))
        self.device_id = self.install_id = ''
        self.key, self.last_request = None, None

    def remaining(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise Error('Fanqie book deadline exceeded', 504)
        return left

    def _params(self):
        if not self.device_id or not self.install_id:
            raise Error('Fanqie device is not registered')
        return dict(aid=1967, app_name='novelapp', device_platform='android', os='android', ssmix='a',
                    iid=self.install_id, device_id=self.device_id, version_code=VERSION_CODE,
                    version_name=VERSION_NAME, manifest_version_code=VERSION_CODE, update_version_code=VERSION_CODE,
                    os_version='13', device_brand='google', device_type='Pixel 6', channel='appredcandle',
                    ac='wifi', pv_player=0, compliance_status=0, need_personal_recommend=0, player_so_load=0,
                    _rticket=int(time.time() * 1000))

    def _request(self, host, path, params=None, body=None):
        if host not in OFFICIAL_HOSTS or host not in self.hosts:
            raise Error('Fanqie API host is not allowlisted', 403)
        self.remaining()
        if self.last_request is not None:
            wait = max(0, MIN_INTERVAL - (time.monotonic() - self.last_request))
            if wait >= self.remaining():
                raise Error('Fanqie book deadline exceeded', 504)
            time.sleep(wait)
        self.last_request = time.monotonic()
        query = {**(self._params() if host == APP_HOST else {}), **(params or {})}
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'gzip, deflate',
                   'Content-Type': 'application/json; charset=utf-8'}
        if host == APP_HOST:
            headers.update({'User-Agent': f'com.dragon.read.oversea.gp/{VERSION_CODE} (Linux; U; Android 13; zh_CN; Pixel 6; Build/release-keys;tt-ok/3.12.13.4-tiktok)',
                            'x-ss-req-ticket': str(int(time.time() * 1000)), 'x-khronos': str(int(time.time()))})
        elif host == REGISTER_HOST:
            headers.update({'User-Agent': 'okhttp/4.10.0', 'Content-Type': 'application/octet-stream; tt-data=a'})
        else:
            headers.update({'User-Agent': 'Mozilla/5.0', 'x-xs-from-web': '1', 'x-reading-request': '1'})
        data = json.dumps(body).encode() if body is not None else None
        raw = net.request(host, path + ('?' + urlencode(query) if query else ''), data, headers,
                          min(self.timeout, self.remaining()), MAX_RESPONSE, self.hosts & OFFICIAL_HOSTS)
        self.remaining()
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise Error('Fanqie response is not valid JSON') from None
        if not isinstance(result, dict):
            raise Error('Fanqie response is not an object')
        code = result.get('code', result.get('status_code', 0))
        if result.get('error') or code not in (0, '0', None):
            raise Error('Fanqie rejected the request; no automatic retry', 403)
        return result

    def register(self):
        # The supplied archive labels this body as inferred. Never turn an
        # empty/error reply into successful registration using made-up IDs.
        profile = dict(aid=1967, manifest_version_code=VERSION_CODE, version_code=VERSION_CODE,
                       version_name=VERSION_NAME, os='Android', os_version='13', os_api='33',
                       device_model='Pixel 6', device_brand='google', device_manufacturer='google',
                       language='zh_CN', channel='appredcandle', cdid=str(uuid.uuid4()), openudid=uuid.uuid4().hex[:16])
        result = self._request(REGISTER_HOST, DEVICE_REGISTER_PATH, {'tt_data': 'a'},
                               dict(magic_tag='ss_app_log', header=profile, device_register=1))
        data = result.get('data', result)
        if not isinstance(data, dict):
            raise Error('Fanqie device registration failed')
        self.device_id, self.install_id = _id(data.get('device_id')), _id(data.get('install_id'))

    def _data(self, path, params, body=None, web=False):
        data = self._request(WEB_HOST if web else APP_HOST, path, params, body).get('data')
        if not isinstance(data, dict):
            raise Error('Fanqie response is missing data')
        return data

    def directory(self, book_id):
        data = self._data(EP_DIRECTORY, {'book_id': book_id})
        # Web fallback only for a successful but unsupported directory shape;
        # never retry access-denied, rate-limited or interrupted requests.
        if not any(k in data for k in ('chapters', 'chapterList', 'chapterListWithVolume')):
            data = self._data(EP_WEB_DIRECTORY, {'bookId': book_id}, web=True)
        rows = data.get('chapters', data.get('chapterList'))
        if rows is None and isinstance(data.get('chapterListWithVolume'), list):
            volumes = data['chapterListWithVolume']
            if any(not isinstance(v, list) for v in volumes):
                raise Error('Unsupported Fanqie directory shape')
            rows = [row for volume in volumes for row in volume]
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CHAPTERS:
            raise Error('Fanqie directory is empty or too large')
        found, result = set(), []
        for row in rows:
            if not isinstance(row, dict):
                raise Error('Invalid Fanqie directory entry')
            cid = _id(row.get('item_id', row.get('chapter_id', row.get('id'))))
            if cid in found:
                raise Error('Fanqie directory contains duplicate chapter IDs')
            found.add(cid)
            result.append((cid, _title(row.get('title') or row.get('chapter_title') or cid)))
        return result

    def refresh_key(self):
        data = self._data(EP_REGISTERKEY, {'key_register_ts': int(time.time() * 1000)})
        self.key = decrypt_seed(data.get('seed'))

    @staticmethod
    def items(data, expected, single=False):
        rows = data.get('item_data_list', data.get('itemDataList'))
        if rows is None and single and 'content' in data:
            rows = [data]
        if not isinstance(rows, list):
            raise Error('Unsupported Fanqie chapter response')
        mapped = {}
        for row in rows:
            if not isinstance(row, dict):
                raise Error('Invalid Fanqie chapter entry')
            cid = _id(row.get('item_id', row.get('chapter_id')))
            if cid not in expected or cid in mapped:
                raise Error('Fanqie returned duplicate or unexpected chapter IDs')
            if row.get('code', 0) not in (0, '0') or row.get('error'):
                raise Error('Fanqie denied a chapter', 403)
            mapped[cid] = row
        return mapped

    def chapters(self, book_id):
        directory = self.directory(book_id)
        self.refresh_key()
        for start in range(0, len(directory), BATCH_SIZE):
            group = directory[start:start + BATCH_SIZE]
            ids = [cid for cid, _ in group]
            data = self._data(EP_BATCH_FULL, dict(item_ids=','.join(ids), book_id=book_id, novel_text_type=1, req_type=1), body={})
            mapped = self.items(data, ids)
            for offset, (cid, title) in enumerate(group, start + 1):
                self.remaining()
                if cid not in mapped:
                    single = self.items(self._data(EP_READER_FULL, dict(item_id=cid)), {cid}, single=True)
                    if cid not in single:
                        raise Error('Fanqie response is missing a chapter')
                    mapped.update(single)
                # A decrypt error is a failed task, never a reason to request new
                # privileges or silently export a blank chapter.
                text = chapter_text(decrypt_chapter(mapped[cid].get('content'), self.key))
                self.remaining()
                heading = title if re.match(r'^第.+[章节回卷]', title) else f'第{offset}章 {title}'
                yield heading, text

    def download(self, url):
        book_id = book_id_from_url(url)
        if not OFFICIAL_HOSTS.issubset(self.hosts) or Cipher is None:
            raise Error('Fanqie adapter dependencies or allowed hosts are incomplete', 503)
        self.register()
        detail = self._data(EP_DETAIL, {'book_id': book_id})
        title = _title(detail.get('book_name') or detail.get('original_book_name') or detail.get('title'))
        author = _title(detail.get('author') or detail.get('authorName') or '未提供')
        output = bytearray(f'书名：{title}\n作者：{author}\n来源：https://{WEB_HOST}/page/{book_id}\n'.encode())
        for heading, text in self.chapters(book_id):
            part = f'\n{heading}\n{text}\n'.encode('utf-8')
            if len(output) + len(part) > MAX_BYTES:
                raise Error('Fanqie TXT exceeds 16 MiB', 413)
            output.extend(part)
        self.remaining()
        return bytes(output)
