#!/usr/bin/env python3
"""Read-only HTTP probe. --demo starts an isolated local app; no paid calls.

Measures all responses and success-only latency separately. Resource samples
are 100 ms observations, not hard upper bounds. Linux /proc is optional; absent
metrics (including queue depth) are null rather than reported as zero.
"""
import argparse
import asyncio
from collections import Counter
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

LIMIT = 2 * 1024 * 1024
READ_PATHS = {'/api/health', '/api/config', '/api/admin/jobs', '/api/admin/system', '/login', '/about'}


def summary(values):
    ordered = sorted(values)
    return {f'p{p}_ms': round(ordered[min(len(ordered)-1, math.ceil(len(ordered)*p/100)-1)], 2)
            if ordered else None for p in (50, 95, 99)}


def proc_sample(pid):
    if not pid or not Path(f'/proc/{pid}/status').exists():
        return {}
    try:
        status = Path(f'/proc/{pid}/status').read_text(encoding='ascii')
        values = {k: int(v.split()[0]) for k, v in
                  (line.split(':', 1) for line in status.splitlines()) if k in ('VmRSS', 'Threads')}
        return {'rss_kib': values.get('VmRSS'), 'threads': values.get('Threads'),
                'fd': len(os.listdir(f'/proc/{pid}/fd'))}
    except (OSError, ValueError):
        return {}


async def request(host, port, path, timeout, token=''):
    started = time.perf_counter()
    writer = None
    try:
        # One total deadline across connect, headers and the complete body.
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port, limit=65536)
            credential = f'X-Admin-Token: {token}\r\n' if token else ''
            writer.write((f'GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n'
                          f'{credential}Accept: application/json,text/html\r\n\r\n').encode('ascii'))
            await writer.drain()
            head = await reader.readuntil(b'\r\n\r\n')
            status = int(head.split(b' ', 2)[1])
            headers = dict(line.split(b':', 1) for line in head.lower().split(b'\r\n')[1:] if b':' in line)
            length = int(headers[b'content-length'].strip()) if b'content-length' in headers else None
            if length is not None:
                if not 0 <= length <= LIMIT:
                    raise ValueError('response too large')
                await reader.readexactly(length)
            else:
                total = 0
                while chunk := await reader.read(65536):
                    total += len(chunk)
                    if total > LIMIT:
                        raise ValueError('response too large')
            return {'ok': 200 <= status < 300, 'status': str(status), 'path': path,
                    'ms': (time.perf_counter()-started)*1000}
    except Exception as exc:
        return {'ok': False, 'status': type(exc).__name__, 'path': path,
                'ms': (time.perf_counter()-started)*1000}
    finally:
        if writer:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), .2)
            except (OSError, TimeoutError):
                pass


async def wave(host, port, paths, clients, requests, timeout, pid, token):
    started = time.perf_counter()
    samples, peaks = [], {}
    stop = asyncio.Event()

    async def monitor():
        while not stop.is_set():
            for key, value in proc_sample(pid).items():
                if value is not None:
                    peaks[key] = max(peaks.get(key, 0), value)
            try:
                await asyncio.wait_for(stop.wait(), .1)
            except TimeoutError:
                pass

    async def client(n):
        for i in range(requests):
            samples.append(await request(host, port, paths[(n+i) % len(paths)], timeout, token))

    monitoring = asyncio.create_task(monitor())
    try:
        await asyncio.gather(*(client(n) for n in range(clients)))
    finally:
        stop.set()
        await monitoring
    elapsed = time.perf_counter()-started
    endpoints = {}
    for path in paths:
        values = [s for s in samples if s['path'] == path]
        good = [s['ms'] for s in values if s['ok']]
        endpoints[path] = {'requests': len(values), 'statuses': dict(Counter(s['status'] for s in values)),
                           'all_responses': summary([s['ms'] for s in values]), 'success_only': summary(good)}
    return {'clients': clients, 'requests': len(samples), 'elapsed_ms': round(elapsed*1000, 2),
            'throughput_rps': round(len(samples)/elapsed, 2),
            'error_rate': sum(not s['ok'] for s in samples)/len(samples), 'endpoints': endpoints,
            'sampled_peaks': {key: peaks.get(key) for key in ('rss_kib', 'threads', 'fd')}, 'queue_depth': None}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo', action='store_true')
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--paths', default='/api/health,/api/config')
    parser.add_argument('--clients', default='10,100,500,1000')
    parser.add_argument('--requests', type=int, default=5)
    parser.add_argument('--timeout', type=float, default=5)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', default='load-web.json')
    args = parser.parse_args()
    levels = [int(v) for v in args.clients.split(',')]
    paths = args.paths.split(',')
    parsed = urlsplit(args.url)
    if (not levels or len(levels) > 10 or any(n < 1 or n > 1000 for n in levels)
            or not 1 <= args.requests <= 100 or not .1 <= args.timeout <= 60):
        parser.error('bounded probe: 1-1000 clients, 1-100 requests, .1-60 second deadline')
    if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost')
            or any(p not in READ_PATHS for p in paths)):
        parser.error('local HTTP and allowlisted status/page paths only; question-issuing GETs are excluded')
    child = None
    with tempfile.TemporaryDirectory(prefix='nbe-load-') as temp:
        host, port, pid, token = parsed.hostname, parsed.port or 80, args.pid, ''
        with open(Path(temp)/'server.log', 'w', encoding='utf-8') as log:
            try:
                if args.demo:
                    host = '127.0.0.1'
                    with socket.socket() as probe:
                        probe.bind((host, 0)); port = probe.getsockname()[1]
                    token = 'synthetic-read-benchmark'
                    child = subprocess.Popen([sys.executable, '-u', 'run.py', '--demo', '--host', host, '--port', str(port)],
                        cwd=Path(__file__).resolve().parents[1], stdout=log, stderr=log,
                        env={**os.environ, 'STORAGE_BACKEND': 'local', 'DATA_DIR': temp,
                             'DB_PATH': str(Path(temp)/'demo.db'), 'ADMIN_TOKEN': token, 'ACCESS_TOKEN': '',
                             'LLM_BASE_URL': '', 'LLM_API_KEY': '', 'RATE_LIMIT_PER_MIN': '1000000'},
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                    pid = child.pid
                    for _ in range(100):
                        if (await request(host, port, '/api/health', 1))['ok']:
                            break
                        if child.poll() is not None:
                            raise RuntimeError('Demo server exited; inspect local environment')
                        await asyncio.sleep(.1)
                    else:
                        raise RuntimeError('Demo server readiness timeout')
                # Warm each endpoint before the measured staircase.
                for path in paths:
                    await request(host, port, path, args.timeout, token)
                results = []
                for clients in levels:
                    row = await wave(host, port, paths, clients, args.requests, args.timeout, pid, token)
                    results.append(row)
                    print(json.dumps(row), flush=True)
                report = {'mode': 'isolated_demo' if args.demo else 'local_external', 'paths': paths,
                          'timeout_seconds': args.timeout, 'sample_interval_ms': 100, 'results': results,
                          'limitations': ['read-only probe; no model/Drive failure simulation',
                              'resource metrics require Linux /proc; null means not measured',
                              'queue depth requires backend runtime metrics; not inferred from latency']}
                Path(args.output).write_text(json.dumps(report, indent=2), encoding='utf-8')
            finally:
                if child:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill(); child.wait(timeout=5)


if __name__ == '__main__':
    asyncio.run(main())
