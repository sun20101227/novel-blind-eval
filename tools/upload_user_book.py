"""Upload TXT files as a reader. Standard library only; never starts paid processing."""
import argparse
import base64
import getpass
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DeliveryError(ValueError):
    """Safe public error; never carries the remote response or credential."""
    def __init__(self, message, retry_seconds=None):
        super().__init__(message)
        self.retry_seconds = retry_seconds


def send_text(url, key, body, request_key=None):
    """Shared-library bridge transport. Deduplication belongs to Drive, not a local DB."""
    if not key.startswith('nbe_user_'):
        raise DeliveryError('书库模式需要 NOVEL_USER_API_KEY 中的个人 nbe_user_ 密钥')
    headers = {'Content-Type': 'application/json', 'X-API-Key': key}
    access = os.environ.get('NOVEL_ACCESS_TOKEN', '')
    if access:
        headers['X-Access-Token'] = access
    req = urllib.request.Request(url, json.dumps(body, ensure_ascii=False).encode(), headers)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=150) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('oversized response')
            result = json.loads(raw)
            if not isinstance(result, dict) or not isinstance(result.get('id'), str) or type(result.get('existing')) is not bool:
                raise ValueError('invalid response')
            return {key: result[key] for key in ('id', 'existing')}
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 429:
            raise DeliveryError('上传次数已达限制，整批冷却一小时后继续', 3600) from None
        if 300 <= code < 400:
            raise DeliveryError('上传发生跳转，已停止；请填写最终站点地址') from None
        if code < 500:
            raise DeliveryError(f'HTTP {code}：上传被拒绝；按文档检查配置后重启桥接') from None
        raise DeliveryError(f'HTTP {code}：保存结果未确认；核对云端书库后重启桥接，使用摘要去重') from None
    except (OSError, ValueError):
        raise DeliveryError('保存结果未确认；核对云端书库后重启桥接，使用摘要去重') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Site root, e.g. https://novel.yachiyo8000.cn')
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args()
    base = args.url.rstrip('/')
    url = urllib.parse.urlsplit(base)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
        parser.error('--url must be an HTTPS site root without credentials or query parameters')
    if len(args.files) > 20:
        parser.error('Upload at most 20 files per batch (20 requests per account per hour)')
    for f in args.files:
        if not f.is_file() or f.suffix.lower() != '.txt' or not 0 < f.stat().st_size <= 16*1024*1024:
            parser.error(f'{f.name}: expected a nonempty TXT file up to 16 MiB')
    key = os.environ.get('NOVEL_USER_API_KEY') or getpass.getpass('Personal API key: ')
    if not key.startswith('nbe_user_'):
        parser.error('Use a personal nbe_user_ key from /uploads')
    access = os.environ.get('NOVEL_ACCESS_TOKEN') or getpass.getpass('Reader invitation token (empty for public local mode): ')
    opener = urllib.request.build_opener(NoRedirect)
    for f in args.files:
        body = json.dumps(dict(name=f.name, data=base64.b64encode(f.read_bytes()).decode()), ensure_ascii=False).encode()
        req = urllib.request.Request(base+'/api/user/books', data=body,
                                     headers={'Content-Type':'application/json', 'X-API-Key':key, 'X-Access-Token':access})
        try:
            with opener.open(req, timeout=150) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            # Do not echo a remote response that might contain a credential or novel text.
            print(f'{f.name}: HTTP {exc.code}; check the documented error codes. Completed uploads remain saved.', file=sys.stderr)
            return 1
        except (OSError, ValueError):
            print(f'{f.name}: response unconfirmed. Rerun to reconcile using content deduplication.', file=sys.stderr)
            return 1
        print(json.dumps(dict(name=f.name, id=result['id'], existing=result['existing']), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
