"""Restricted Fanqie public-reader adapter used by the download collector.

This module deliberately implements only the public book/detail, directory,
registerkey and reader endpoints needed to export a book the operator is
allowed to use.  It does not implement privilege injection, login bypass,
search scraping, or automatic retries across unrelated hosts.  The adapter is
disabled unless ``COLLECTOR_ENABLE_FANQIE=1`` and the submitted book URL is in
the collector's existing allowlist.

The upstream recovered client used third-party HTTP and crypto packages.  The
collector image is intentionally small and dependency-free, so AES-128-CBC is
implemented locally and all network calls use urllib with redirects disabled.
The implementation is covered by offline tests; real Fanqie responses are not
part of CI and may change or require an official client signature.
"""

import base64
import gzip
import json
import os
import random
import re
import ipaddress
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from dataclasses import dataclass


MAX_BYTES = 16 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
MAX_CHAPTERS = 5000
BATCH_SIZE = 20
TIMEOUT = 30

APP_HOSTS = (
    "api5-normal-sinfonlinec.fqnovel.com",
    "api5-normal-lf.fqnovel.com",
    "api5-normal-hl.fqnovel.com",
)
WEB_HOST = "fanqienovel.com"
WEB_NOVEL_HOST = "novel.snssdk.com"
REGISTER_HOSTS = (
    "log.snssdk.com",
    "log.isnssdk.com",
    "log.tiktokv.com",
    "log.byteoversea.com",
)
OFFICIAL_HOSTS = frozenset((*APP_HOSTS, WEB_HOST, WEB_NOVEL_HOST, *REGISTER_HOSTS))

EP_DETAIL = "/reading/bookapi/detail/v/"
EP_DIRECTORY = "/reading/bookapi/directory/all_items/v/"
EP_BATCH_FULL = "/reading/reader/batch_full/v/"
EP_READER_FULL = "/reading/reader/full/v/"
EP_REGISTERKEY = "/reading/crypt/registerkey"
EP_WEB_DIRECTORY = "/api/reader/directory/detail"
DEVICE_REGISTER_PATH = "/service/2/device_register/"

AES_KEY_FIXED = bytes.fromhex("ac25c67ddd8f38c1b37a2348828e222e")
AID = 1967
VERSION_CODE = 57700
VERSION_NAME = "3.7.0-rc.25-fanqie-xiaoshuosdk"
APP_PACKAGE = "com.dragon.read.oversea.gp"
TT_OK = "3.12.13.4-tiktok"


class Error(Exception):
    """A sanitized collector-facing failure."""


def enabled():
    return os.environ.get("COLLECTOR_ENABLE_FANQIE", "0").strip().lower() in ("1", "true", "yes")


def is_book_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in {WEB_HOST, "www." + WEB_HOST}
    except ValueError:
        return False


def book_id_from_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in {WEB_HOST, "www." + WEB_HOST}:
            raise Error("Fanqie book URL must use https://fanqienovel.com")
        if parsed.username or parsed.password or parsed.fragment or parsed.query:
            raise Error("Fanqie book URL cannot include credentials, query or fragment")
        match = re.fullmatch(r"/page/(\d+)/?", parsed.path or "")
        if not match:
            raise Error("Fanqie URL must be a book page such as /page/123456")
        return match.group(1)
    except ValueError:
        raise Error("Invalid Fanqie URL") from None


def _gf_mul(a, b):
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        a = ((a << 1) ^ (0x11B if a & 0x80 else 0)) & 0xFF
        b >>= 1
    return result


def _gf_pow(a, exponent):
    result = 1
    while exponent:
        if exponent & 1:
            result = _gf_mul(result, a)
        a = _gf_mul(a, a)
        exponent >>= 1
    return result


def _rotl8(value, amount):
    return ((value << amount) | (value >> (8 - amount))) & 0xFF


def _make_sboxes():
    sbox, inverse = [], [0] * 256
    for value in range(256):
        inv = 0 if value == 0 else _gf_pow(value, 254)
        mapped = inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2) ^ _rotl8(inv, 3) ^ _rotl8(inv, 4) ^ 0x63
        sbox.append(mapped)
        inverse[mapped] = value
    return sbox, inverse


SBOX, INV_SBOX = _make_sboxes()
RCON = [0, 1, 2, 4, 8, 16, 32, 64, 128, 27, 54]


def _matrix(data):
    return [list(data[i:i + 4]) for i in range(0, len(data), 4)]


def _bytes(matrix):
    return bytes(value for row in matrix for value in row)


def _expand_key(key):
    if len(key) != 16:
        raise Error("Fanqie content key has an invalid length")
    columns = _matrix(key)
    index = 1
    while len(columns) < 44:
        word = columns[-1][:]
        if len(columns) % 4 == 0:
            word = word[1:] + word[:1]
            word = [SBOX[value] for value in word]
            word[0] ^= RCON[index]
            index += 1
        word = [a ^ b for a, b in zip(word, columns[-4])]
        columns.append(word)
    return [columns[i:i + 4] for i in range(0, 44, 4)]


def _xor(a, b):
    return [x ^ y for x, y in zip(a, b)]


def _add_round_key(state, key):
    for row in range(4):
        for column in range(4):
            state[row][column] ^= key[row][column]


def _inv_sub_bytes(state):
    for row in state:
        for i, value in enumerate(row):
            row[i] = INV_SBOX[value]


def _inv_shift_rows(state):
    # The outer list stores AES columns; rotate each numbered row across
    # columns, as required by inverse ShiftRows.
    for row in range(1, 4):
        values = [state[column][row] for column in range(4)]
        values = values[-row:] + values[:-row]
        for column, value in enumerate(values):
            state[column][row] = value


def _inv_mix_columns(state):
    for row in state:
        a, b, c, d = row
        row[:] = [
            _gf_mul(a, 14) ^ _gf_mul(b, 11) ^ _gf_mul(c, 13) ^ _gf_mul(d, 9),
            _gf_mul(a, 9) ^ _gf_mul(b, 14) ^ _gf_mul(c, 11) ^ _gf_mul(d, 13),
            _gf_mul(a, 13) ^ _gf_mul(b, 9) ^ _gf_mul(c, 14) ^ _gf_mul(d, 11),
            _gf_mul(a, 11) ^ _gf_mul(b, 13) ^ _gf_mul(c, 9) ^ _gf_mul(d, 14),
        ]


def _decrypt_block(block, round_keys):
    state = _matrix(block)
    _add_round_key(state, round_keys[-1])
    for key in round_keys[-2:0:-1]:
        _inv_shift_rows(state)
        _inv_sub_bytes(state)
        _add_round_key(state, key)
        _inv_mix_columns(state)
    _inv_shift_rows(state)
    _inv_sub_bytes(state)
    _add_round_key(state, round_keys[0])
    return _bytes(state)


def _aes_cbc_decrypt(ciphertext, key, iv):
    if len(key) != 16 or len(iv) != 16 or not ciphertext or len(ciphertext) % 16:
        raise Error("Fanqie encrypted payload has an invalid length")
    round_keys = _expand_key(key)
    previous = iv
    result = bytearray()
    for offset in range(0, len(ciphertext), 16):
        block = ciphertext[offset:offset + 16]
        result.extend(_xor(_decrypt_block(block, round_keys), previous))
        previous = block
    return bytes(result)


def _unpad(data):
    if not data:
        raise Error("Fanqie payload is empty")
    size = data[-1]
    if size < 1 or size > 16 or data[-size:] != bytes([size]) * size:
        raise Error("Fanqie payload padding is invalid")
    return data[:-size]


def _gunzip_limited(data):
    if not data.startswith(b"\x1f\x8b"):
        return data
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    plain = decompressor.decompress(data, MAX_BYTES + 1)
    if len(plain) > MAX_BYTES or decompressor.unconsumed_tail or not decompressor.eof:
        raise Error("Fanqie chapter exceeds the size limit")
    tail = decompressor.flush(MAX_BYTES + 1 - len(plain))
    if len(plain) + len(tail) > MAX_BYTES:
        raise Error("Fanqie chapter exceeds the size limit")
    return plain + tail


def decrypt_blob(blob, key):
    if len(blob) < 32 or len(blob) % 16:
        raise Error("Fanqie encrypted payload has an invalid length")
    plain = _aes_cbc_decrypt(blob[16:], key, blob[:16])
    return _gunzip_limited(_unpad(plain))


def _decode_b64(value, label):
    if not isinstance(value, str) or len(value) > MAX_RESPONSE * 2:
        raise Error("Fanqie " + label + " is invalid")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise Error("Fanqie " + label + " is invalid") from None


def _require_public_host(host):
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise Error("Fanqie API DNS lookup failed") from None
    if not answers or any(not ipaddress.ip_address(item[4][0]).is_global for item in answers):
        raise Error("Fanqie API destination is not public")


def decrypt_seed(seed):
    return decrypt_blob(_decode_b64(seed, "registerkey"), AES_KEY_FIXED)


def decrypt_chapter(content, key):
    return decrypt_blob(_decode_b64(content, "chapter"), key)


@dataclass
class Device:
    install_id: str
    device_id: str

    @classmethod
    def fresh(cls):
        return cls(str(random.randint(10**18, 10**19 - 1)), str(random.randint(10**18, 10**19 - 1)))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Error("Fanqie returned an unsupported redirect")


class Client:
    def __init__(self, timeout=TIMEOUT):
        self.device = Device.fresh()
        self.timeout = timeout
        self.key = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _params(self):
        return {
            "aid": AID, "app_name": "novelapp", "device_platform": "android", "os": "android",
            "ssmix": "a", "iid": self.device.install_id, "device_id": self.device.device_id,
            "version_code": VERSION_CODE, "version_name": VERSION_NAME, "manifest_version_code": VERSION_CODE,
            "update_version_code": VERSION_CODE, "ac": "wifi", "pv_player": 0, "compliance_status": 0,
            "need_personal_recommend": 0, "player_so_load": 0, "_rticket": int(time.time() * 1000),
        }

    def _app_headers(self):
        return {
            "User-Agent": f"{APP_PACKAGE}/{VERSION_CODE} (Linux; U; Android 13; zh_CN; Pixel 6; Build/release-keys;tt-ok/{TT_OK})",
            "Accept": "application/json", "Accept-Encoding": "gzip, deflate",
            "Content-Type": "application/json; charset=utf-8", "x-ss-req-ticket": str(int(time.time() * 1000)),
            "x-khronos": str(int(time.time())), "x-argus": "", "x-ladon": "", "x-ss-stub": "",
        }

    def _web_headers(self):
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json", "Accept-Encoding": "gzip, deflate", "x-xs-from-web": "1",
            "x-reading-request": "1", "x-vc-bdturing-sdk-version": "4.0.0", "lcsdk-version": "1.0.0",
            "passport-sdk-version": "19", "x-tt-store-region": "cn-zj", "x-tt-store-region-src": "did",
            "x-helios": "1", "Cookie": "store-region=cn-zj; store-region-src=did; install_id=" + self.device.install_id,
        }

    def _request(self, host, path, params=None, body=None, web=False, limit=MAX_RESPONSE):
        if host not in OFFICIAL_HOSTS or not path.startswith("/"):
            raise Error("Fanqie request host is not allowlisted")
        _require_public_host(host)
        query = urllib.parse.urlencode(params or {}, doseq=True)
        url = "https://" + host + path + ("?" + query if query else "")
        raw_body = json.dumps(body or {}, separators=(",", ":")).encode() if body is not None else None
        request = urllib.request.Request(url, data=raw_body, headers=self._web_headers() if web else self._app_headers(), method="POST" if body is not None else "GET")
        if raw_body is not None:
            request.add_header("Content-Length", str(len(raw_body)))
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                if response.status >= 300:
                    raise Error("Fanqie HTTP request failed")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise Error("Fanqie response exceeds the size limit")
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise Error("Fanqie rate limit reached") from None
            raise Error("Fanqie HTTP request failed") from None
        except (OSError, TimeoutError):
            raise Error("Fanqie network request failed") from None
        if data.lstrip().startswith((b"<html", b"<!doctype")):
            raise Error("Fanqie returned an HTML block page")
        try:
            parsed = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise Error("Fanqie response is not JSON") from None
        if not isinstance(parsed, dict):
            raise Error("Fanqie response has an invalid shape")
        return parsed

    def register(self):
        profile = {
            "magic_tag": "ss_app_log",
            "header": {"aid": AID, "device_id": self.device.device_id, "install_id": self.device.install_id,
                        "manifest_version_code": VERSION_CODE, "version_code": VERSION_CODE,
                        "version_name": VERSION_NAME, "os": "Android", "os_version": "13",
                        "os_api": "33", "device_model": "Pixel 6", "device_brand": "google",
                        "device_manufacturer": "google", "language": "zh_CN", "channel": "appredcandle",
                        "cdid": str(uuid.uuid4()), "openudid": uuid.uuid4().hex[:16]},
            "device_register": 1,
        }
        last = None
        for host in REGISTER_HOSTS:
            try:
                result = self._request(host, DEVICE_REGISTER_PATH + "?tt_data=a", body=profile)
                data = result.get("data") if isinstance(result.get("data"), dict) else result
                if isinstance(data, dict):
                    self.device.device_id = str(data.get("device_id") or self.device.device_id)
                    self.device.install_id = str(data.get("install_id") or self.device.install_id)
                    return
            except Error as exc:
                last = exc
        raise last or Error("Fanqie device registration failed")

    def _get_data(self, path, params, web=False, body=None):
        hosts = (WEB_HOST,) if web else APP_HOSTS
        last = None
        for host in hosts:
            try:
                result = self._request(host, path, params=params, body=body, web=web)
                data = result.get("data")
                if not isinstance(data, dict) or not data:
                    raise Error("Fanqie response is missing data")
                return data
            except Error as exc:
                last = exc
        raise last or Error("Fanqie response is unavailable")

    def book_detail(self, book_id):
        return self._get_data(EP_DETAIL, {"book_id": book_id})

    def directory(self, book_id):
        try:
            return self._get_data(EP_DIRECTORY, {"book_id": book_id})
        except Error:
            return self._get_data(EP_WEB_DIRECTORY, {"bookId": book_id}, web=True)

    def refresh_key(self):
        data = self._get_data(EP_REGISTERKEY, {"key_register_ts": int(time.time() * 1000)})
        seed = data.get("seed")
        if not seed:
            raise Error("Fanqie registerkey response has no seed")
        self.key = decrypt_seed(seed)
        return self.key

    def batch(self, book_id, item_ids):
        ids = ",".join(str(i) for i in item_ids if str(i).strip())
        if not ids:
            raise Error("Fanqie chapter list is empty")
        return self._get_data(EP_BATCH_FULL, {"item_ids": ids, "book_id": book_id, "novel_text_type": 1, "req_type": 1}, body={})

    def full(self, item_id):
        return self._get_data(EP_READER_FULL, {"item_id": item_id})

    @staticmethod
    def items(data):
        for key in ("item_data_list", "itemDataList"):
            if isinstance(data.get(key), list):
                return data[key]
        return []

    def chapters(self, book_id):
        directory = self.directory(book_id)
        chapters = directory.get("chapters") or directory.get("chapterList") or []
        if not isinstance(chapters, list) or not chapters or len(chapters) > MAX_CHAPTERS:
            raise Error("Fanqie directory is empty or too large")
        meta = {}
        for chapter in chapters:
            if not isinstance(chapter, dict):
                continue
            cid = str(chapter.get("item_id") or chapter.get("chapter_id") or chapter.get("id") or "")
            if cid:
                meta[cid] = chapter
        ids = list(meta)
        if not ids:
            raise Error("Fanqie directory has no chapter IDs")
        key = self.key or self.refresh_key()
        result = []
        for start in range(0, len(ids), BATCH_SIZE):
            group = ids[start:start + BATCH_SIZE]
            try:
                payload = self.batch(book_id, group)
                items = self.items(payload)
            except Error:
                self.refresh_key()
                payload = self.batch(book_id, group)
                items = self.items(payload)
            if not items:
                items = []
                for cid in group:
                    items.extend(self.items(self.full(cid)))
            got = {str(item.get("item_id") or item.get("chapter_id") or "") for item in items if isinstance(item, dict)}
            if not set(group).issubset(got):
                raise Error("Fanqie response is missing a chapter")
            for item in items:
                cid = str(item.get("item_id") or item.get("chapter_id") or "")
                content = item.get("content")
                if not content:
                    raise Error("Fanqie response contains an empty chapter")
                try:
                    text = decrypt_chapter(content, key)
                except Error:
                    key = self.refresh_key()
                    text = decrypt_chapter(content, key)
                if not text:
                    raise Error("Fanqie chapter is empty")
                info = meta[cid]
                result.append((ids.index(cid), str(info.get("title") or item.get("chapter_title") or cid), text))
        return [item[1:] for item in sorted(result)]

    def download(self, url):
        book_id = book_id_from_url(url)
        self.register()
        detail = self.book_detail(book_id)
        title = str(detail.get("book_name") or detail.get("original_book_name") or book_id).strip()
        author = str(detail.get("author") or detail.get("authorName") or "").strip()
        if not title or any(ord(c) < 32 for c in title + author):
            raise Error("Fanqie book metadata is invalid")
        output = [title, author, "=" * 40]
        for chapter_title, text in self.chapters(book_id):
            output.extend(("", "", chapter_title, "-" * 30, text))
            if sum(len(part.encode("utf-8")) for part in output) > MAX_BYTES:
                raise Error("Fanqie TXT exceeds the size limit")
        raw = ("\n".join(output) + "\n").encode("utf-8")
        if len(raw) > MAX_BYTES or len(raw) < 32:
            raise Error("Fanqie TXT is empty or exceeds the size limit")
        return raw
