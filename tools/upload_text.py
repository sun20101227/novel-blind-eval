"""Upload TXT files to the website's authenticated, idempotent text protocol.

No local status database: deterministic request keys make reruns safe. The input
files belong to the caller; this client never deletes or rewrites them.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


def endpoint(value):
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('上传地址须为 HTTPS，只有本机测试可以使用 HTTP')
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise ValueError('--url 请填写网站根地址，不带密钥、路径或查询参数')
    return value.rstrip('/') + '/api/automation/v1/texts'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('接口发生重定向，已停止以避免令牌转发；请核对网站根地址')


def send(url, token, body=None, key=None, method=None):
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode() if body is not None else None
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
    if key:
        headers['Idempotency-Key'] = key
    request = urllib.request.Request(url, raw, headers, method=method)
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(4):
        try:
            with opener.open(request, timeout=150) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 502, 503, 504) and attempt < 3:
                exc.close()
                time.sleep(2 ** attempt)
                continue
            try:
                with exc:
                    reason = json.load(exc).get('error', '服务器拒绝请求')
            except (ValueError, AttributeError):
                reason = '服务器拒绝请求'
            raise ValueError(f'HTTP {exc.code}: {reason}') from None
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise ValueError('连接失败或响应不确定；再次运行同一命令会复用原任务') from None
            time.sleep(2 ** attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?', help='TXT 文件或含 TXT 的目录（不递归）')
    parser.add_argument('--url', required=True, help='例如 https://novel.yachiyo8000.cn')
    parser.add_argument('--source-id', help='单文件的稳定书籍编号，例如 fanqie:12345')
    parser.add_argument('--source-prefix', help='目录上传的来源前缀，和文件名一起构成稳定编号')
    parser.add_argument('--source-kind', choices=['human', 'ai'])
    parser.add_argument('--genre', default='')
    parser.add_argument('--samples', type=int, choices=range(1, 6), default=1)
    parser.add_argument('--max-rounds', type=int, choices=range(1, 6), default=3)
    parser.add_argument('--min-readers', type=int, default=5)
    parser.add_argument('--manual-improve', action='store_true')
    parser.add_argument('--encoding', default='utf-8-sig')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--status', metavar='ID', help='查询已接收任务，无需传文件')
    args = parser.parse_args()
    try:
        base = endpoint(args.url)
        token = os.environ.get('NOVEL_UPLOAD_TOKEN', '')
        if not args.dry_run and not token:
            raise ValueError('请先设置 NOVEL_UPLOAD_TOKEN 环境变量，不要把令牌写进命令参数或网址')
        if args.status:
            if not all(c in '0123456789abcdef' for c in args.status) or len(args.status) != 32:
                raise ValueError('任务编号不正确')
            result = send(base + '/' + args.status, token)
            print(json.dumps({k: result[k] for k in ('id', 'status', 'round', 'message', 'calls', 'tokens')}, ensure_ascii=False))
            return
        if not args.path or not args.source_kind:
            raise ValueError('上传需要 path 和 --source-kind human 或 ai')
        path = Path(args.path)
        files = sorted(path.glob('*.txt')) if path.is_dir() else [path]
        if not files or not args.source_id and not args.source_prefix or len(files) > 1 and args.source_id:
            raise ValueError('单文件请指定 --source-id；目录请指定 --source-prefix，并确保有 TXT 文件')
        for file in files:
            if not file.is_file() or file.stat().st_size > 16 * 1024 * 1024:
                raise ValueError('文件不存在或超过 16 MiB：' + file.name)
            body = dict(text=file.read_text(encoding=args.encoding), title=file.stem,
                        source_id=args.source_id or args.source_prefix + ':' + file.stem,
                        source_kind=args.source_kind, genre=args.genre, sample_count=args.samples,
                        max_rounds=args.max_rounds, min_readers=args.min_readers, auto_improve=not args.manual_improve)
            key = 'txt-' + hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if args.dry_run:
                print(json.dumps(dict(file=file.name, request_key=key, initial_calls=2+2*args.samples,
                                      max_calls=2+2*args.samples+(args.max_rounds-1)*(1+args.samples)), ensure_ascii=False))
            else:
                print(json.dumps(dict(file=file.name, **send(base, token, body, key)), ensure_ascii=False), flush=True)
    except (ValueError, OSError, UnicodeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
