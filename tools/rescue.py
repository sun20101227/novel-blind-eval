"""Host-side client for the independent loopback supervisor, no token in argv."""
import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=9001)
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--acknowledge-uncertain', action='store_true')
    parser.add_argument('action', choices=['status', 'pause', 'resume', 'restart', 'rollback', 'force-restart'])
    args = parser.parse_args()
    if args.action == 'force-restart' and not args.acknowledge_uncertain:
        parser.error('force-restart requires --acknowledge-uncertain; in-flight model/Drive outcomes may be unknown')
    token = args.token_file.read_text(encoding='ascii').strip()
    data = {'action': args.action}
    if args.acknowledge_uncertain:
        data['acknowledge'] = 'inflight-may-be-uncertain'
    request = urllib.request.Request(f'http://127.0.0.1:{args.port}/'+('status' if args.action == 'status' else 'action'),
                data=None if args.action == 'status' else json.dumps(data).encode(),
                headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        with exc:
            print(exc.read(8192).decode('utf-8', errors='replace'))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
