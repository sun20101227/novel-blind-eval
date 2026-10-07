"""Bridge completed TXT exports from POf-L/Fanqie-novel-Downloader to the site.

No undocumented downloader API, account cookies, or downloader installation is
used. This observes the directory the user explicitly selects. Stable files are
a heuristic; --require-ready uses a SHA-256 completion marker for strict mode.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

try:
    from . import upload_text, upload_user_book
except ImportError:
    import upload_text, upload_user_book

MAX_BYTES = 16 * 1024 * 1024


def signature(file):
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or file.is_symlink():
        raise ValueError('只接收普通文件，不读取符号链接')
    if not 0 < info.st_size <= MAX_BYTES:
        raise ValueError('TXT 为空或超过 16 MiB')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def read_stable(file, expected):
    if signature(file) != expected:
        raise ValueError('文件仍在变化，稍后再读')
    with file.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != expected:
            raise ValueError('文件在打开期间变化，稍后再读')
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) != expected[2] or signature(file) != expected:
        raise ValueError('文件在读取期间变化，稍后再读')
    return raw


def decode(raw, encoding):
    if encoding != 'auto':
        return raw.decode(encoding)
    for value in ('utf-8-sig', 'gb18030', 'big5'):
        try:
            return raw.decode(value)
        except UnicodeDecodeError:
            pass
    raise ValueError('无法解码 TXT，请指定 --encoding')


def payload(file, raw, args):
    """Optional sidecar preserves a real book ID without guessing filename syntax."""
    metadata = {}
    sidecar = file.with_suffix('.meta.json')
    if sidecar.exists():
        if sidecar.is_symlink() or sidecar.stat().st_size > 8192:
            raise ValueError('书籍信息文件无效或超过 8 KiB')
        metadata = json.loads(sidecar.read_text(encoding='utf-8-sig'))
        if not isinstance(metadata, dict) or set(metadata) - {'source_id', 'title', 'genre', 'source_kind'}:
            raise ValueError('书籍信息文件字段不正确')
    source_id = metadata.get('source_id') or args.source_prefix + ':' + file.stem
    if not isinstance(source_id, str) or not source_id or len(source_id) > 200 or '#' in source_id:
        raise ValueError('来源编号无效，请用同名 .meta.json 填写稳定 source_id')
    source_kind = metadata.get('source_kind', args.source_kind)
    if source_kind not in ('human', 'ai'):
        raise ValueError('必须声明原文是 human 或 ai')
    text = decode(raw, args.encoding)
    return dict(text=text, title=metadata.get('title') or file.stem, source_id=source_id,
                source_kind=source_kind, genre=metadata.get('genre', args.genre),
                sample_count=args.samples, max_rounds=args.max_rounds,
                min_readers=args.min_readers, auto_improve=not args.manual_improve)


class Bridge:
    def __init__(self, args, sender=None, emit=print, clock=time.monotonic):
        self.mode = getattr(args, 'mode', 'learn')
        self.args, self.emit, self.clock = args, emit, clock
        self.sender = sender or (upload_user_book.send_text if self.mode == 'library' else upload_text.send)
        self.base = upload_text.endpoint(args.url)
        if self.mode == 'library':
            self.base = self.base.removesuffix('/api/automation/v1/texts') + '/api/user/texts'
        self.cooldown_until = 0
        self.directory = Path(args.directory).resolve(strict=True)
        if not self.directory.is_dir():
            raise ValueError('请选择下载器的 TXT 导出目录')
        self.observed, self.delivered, self.errors, self.retry_after = {}, {}, {}, {}

    def output(self, **value):
        self.emit(json.dumps(value, ensure_ascii=False))

    def scan(self):
        now, attempted = self.clock(), 0
        if now < self.cooldown_until:
            return 0
        files = sorted(p for p in self.directory.iterdir() if p.suffix.lower() == '.txt')
        current = set(files)
        for table in (self.observed, self.delivered, self.errors, self.retry_after):
            for path in set(table) - current:
                del table[path]
        for file in files:
            if attempted >= self.args.batch_size:
                break
            sending = False
            try:
                sig = signature(file)
                # Sidecar changes must invalidate a previous successful observation too.
                meta = file.with_suffix('.meta.json')
                meta_sig = signature(meta) if meta.exists() else None
                ready = file.with_suffix(file.suffix + '.ready')
                ready_sig = signature(ready) if ready.exists() else None
                state = (sig, meta_sig, ready_sig)
                previous = self.observed.get(file)
                if not previous or previous[0] != state:
                    self.observed[file] = (state, now)
                    self.errors.pop(file, None)
                    self.retry_after.pop(file, None)
                    if self.args.settle_seconds > 0:
                        continue
                elif now - previous[1] < self.args.settle_seconds:
                    continue
                if self.delivered.get(file) == state:
                    continue
                if now < self.retry_after.get(file, 0):
                    continue
                if self.args.require_ready and ready_sig is None:
                    continue
                raw = read_stable(file, sig)
                if self.args.require_ready:
                    if ready_sig[2] > 128:
                        raise ValueError('完成标记超过 128 字节')
                    marker = read_stable(ready, ready_sig)
                    if not re.fullmatch(rb'[0-9a-fA-F]{64}\s*', marker) or marker.decode().strip().lower() != hashlib.sha256(raw).hexdigest():
                        raise ValueError('完成标记中的 SHA-256 与 TXT 不一致，等待导出完成')
                body = payload(file, raw, self.args)
                if self.mode == 'library':
                    if body['source_kind'] != 'human':
                        raise ValueError('书库桥接只接收声明为 human 的原文；AI 内容请使用 learn 模式')
                    body = dict(name=str(body['title']) + '.txt', text=body['text'])
                if signature(file) != sig or (signature(meta) if meta.exists() else None) != meta_sig:
                    raise ValueError('正文或书籍信息发生变化，稍后重新读取')
                key = 'txt-' + hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                attempted += 1
                if self.args.dry_run:
                    self.output(file=file.name, status='preview', mode=self.mode, request_key=key,
                                initial_calls=0 if self.mode == 'library' else 2+2*self.args.samples)
                else:
                    token_name = 'NOVEL_USER_API_KEY' if self.mode == 'library' else 'NOVEL_UPLOAD_TOKEN'
                    token = os.environ.get(token_name, '')
                    if not token:
                        raise ValueError('缺少 ' + token_name + ' 环境变量')
                    sending = True
                    result = self.sender(self.base, token, body, key)
                    self.output(file=file.name, status='accepted', **result)
                # Remember only metadata, never retain novel contents or tokens in memory.
                self.delivered[file] = state
                self.errors.pop(file, None)
                self.retry_after.pop(file, None)
            except (ValueError, OSError, UnicodeError) as exc:
                message = str(exc)
                if self.errors.get(file) != message:
                    self.output(file=file.name, status='error', message=message)
                    self.errors[file] = message
                # One failed upstream request per scan avoids hammering a full/offline site.
                if sending:
                    # Allow later files through on the next scan, even if this input is rejected.
                    if isinstance(exc, upload_user_book.DeliveryError):
                        self.retry_after[file] = now + exc.retry_seconds if exc.retry_seconds else float('inf')
                        if exc.retry_seconds:
                            self.cooldown_until = now + exc.retry_seconds
                    else:
                        self.retry_after[file] = now + 60
                    break
        return attempted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', help='下载器的 TXT 导出目录；不递归，不修改输入文件')
    parser.add_argument('--url', required=True, help='网站 HTTPS 根地址')
    parser.add_argument('--mode', choices=['learn', 'library'], default='learn',
                        help='library 只入公共书库，零模型调用；默认 learn 保留自动文本学习行为')
    parser.add_argument('--source-prefix', default='fanqie-export', help='无书籍元信息时使用的稳定来源前缀')
    parser.add_argument('--source-kind', required=True, choices=['human', 'ai'])
    parser.add_argument('--genre', default='')
    parser.add_argument('--encoding', default='auto')
    parser.add_argument('--samples', type=int, choices=range(1, 6), default=1)
    parser.add_argument('--max-rounds', type=int, choices=range(1, 6), default=1)
    parser.add_argument('--min-readers', type=int, choices=range(3, 51), default=5)
    parser.add_argument('--manual-improve', action='store_true')
    parser.add_argument('--settle-seconds', type=int, default=60)
    parser.add_argument('--poll-seconds', type=int, default=15)
    parser.add_argument('--batch-size', type=int, default=10)
    parser.add_argument('--require-ready', action='store_true', help='仅处理有 TXT.ready SHA-256 完成标记的文件')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--once', action='store_true', help='等待稳定窗口后扫描一次，然后退出')
    args = parser.parse_args()
    try:
        if args.settle_seconds < 1 or not 5 <= args.poll_seconds <= 3600 or not 1 <= args.batch_size <= 100:
            raise ValueError('稳定窗口须大于 0，扫描间隔为 5–3600 秒，每轮 1–100 本')
        token_name = 'NOVEL_USER_API_KEY' if args.mode == 'library' else 'NOVEL_UPLOAD_TOKEN'
        if not args.dry_run and not os.environ.get(token_name):
            raise ValueError('请先设置 ' + token_name + ' 环境变量')
        bridge = Bridge(args)
        bridge.output(status='watching', mode=args.mode, max_rounds=args.max_rounds if args.mode == 'learn' else 0,
                      strict=args.require_ready, message=('仅入公共书库，零模型调用。' if args.mode == 'library' else '自动学习可能调用模型。') +
                      '只桥接 TXT 导出，不控制下载器。Ctrl+C 停止；不会删除原文件。')
        bridge.scan()
        if args.once:
            time.sleep(args.settle_seconds)
            bridge.scan()
            bridge.output(status='scan_finished', accepted=len(bridge.delivered),
                          pending=len(bridge.observed)-len(bridge.delivered), errors=len(bridge.errors))
            if bridge.errors:
                parser.exit(1, '部分文件尚未成功接收，见错误记录；可安全重跑。\n')
            return
        while True:
            time.sleep(args.poll_seconds)
            bridge.scan()
    except KeyboardInterrupt:
        return
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
