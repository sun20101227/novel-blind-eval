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
        print(json.dumps(dict(name=f.name, id=result['id'], existing=result['existing'], uploader=result['uploader']), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
