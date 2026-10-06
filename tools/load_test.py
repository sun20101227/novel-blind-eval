"""Isolated before/after HTTP + real job scheduler benchmark, all upstreams fake.

python tools/load_test.py --baseline-ref d6c89e2 --output data/load-report.json
No production credentials, remote Drive, model server or business data are used.
"""
import argparse
import asyncio
import ctypes
import io
import json
import math
import os
import platform
import secrets
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace


def resources():
    out = {'python_threads': threading.active_count()}
    if os.name == 'nt':
        from ctypes import wintypes
        class Memory(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('peak_ws', 'ws', 'peak_pool', 'pool', 'peak_nonpaged',
                                                    'nonpaged', 'pagefile', 'peak_pagefile')]
        kernel, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel.GetCurrentProcess()
        memory = Memory()
        memory.cb = ctypes.sizeof(memory)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
            out['rss_bytes'] = memory.ws
        count = wintypes.DWORD()
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        if kernel.GetProcessHandleCount(handle, ctypes.byref(count)):
            out['handles'] = count.value
    elif Path('/proc/self/status').exists():
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                out['rss_bytes'] = int(line.split()[1])*1024
        out['fds'] = len(list(Path('/proc/self/fd').iterdir()))
    return out


def target(args):
    sys.path.insert(0, str(Path(args.root).resolve()))
    from novel_blind_eval import auth, cloud, config, db, drive, llm, models, server
    from novel_blind_eval import generation_control as control
    from http.server import ThreadingHTTPServer
    config.STORAGE_BACKEND = 'drive'
    config.LLM_CONCURRENCY = 10
    config.LLM_BASE_URL, config.LLM_API_KEY, config.LLM_MODEL = 'http://127.0.0.1:1/v1', 'fake', 'fake'
    config.RATE_LIMIT_PER_MIN = 10**9
    config.PRIVATE = False

    class FakeDrive:
        folder, file_id = 'simulated', 'primary'
        def __init__(self):
            self.data = None
            self.delay = 0
            self.fail_at = math.inf
            self.uploads = 0
        def open(self):
            return self.data
        def save_primary(self, data):
            time.sleep(self.delay)
            self.uploads += 1
            self.data = data
            if self.uploads >= self.fail_at:
                raise drive.DriveError('simulated lost acknowledgement')

    remote = FakeDrive()
    cloud.store = cloud.Store()
    cloud.store.attach(remote)
    token = secrets.token_urlsafe(32)
    with db.connect() as c:
        admin = c.execute("SELECT id FROM users WHERE role='admin'").fetchone()[0]
        c.execute('INSERT INTO sessions VALUES(?,?,?,?)', (auth.digest(token), admin, 'fake-csrf', time.time()+3600))
        c.execute('UPDATE users SET must_change_password=0')
        pids = [c.execute('INSERT INTO premises(text) VALUES(?)', (f'synthetic-{i}',)).lastrowid for i in range(100)]
        vids = [c.execute("INSERT INTO variants(kind,name,status,workflow) VALUES('prompt',?,'approved','reviewed')",
                          (f'synthetic-{i}',)).lastrowid for i in range(2)]
        c.execute('CREATE TABLE benchmark_padding(payload BLOB)')
        c.execute('INSERT INTO benchmark_padding VALUES(zeroblob(?))', (args.mib*1024*1024,))
    model = dict(active=0, peak=0, calls=0, errors=0)
    model_lock = threading.Lock()
    model_delay = 1 if args.scenario == 'slow' else .2
    def generate(v, p):
        with models.slot():
            with model_lock:
                model['active'] += 1
                model['peak'] = max(model['peak'], model['active'])
                model['calls'] += 1
                index = model['calls']
            try:
                cid = control.begin(str(p['id']))
                time.sleep(model_delay)
                if args.scenario == 'failure' and index % 7 == 0:
                    control.finish(cid, uncertain=True)
                    with model_lock:
                        model['errors'] += 1
                    raise llm.LLMError('模拟模型超时，结果未确认')
                result = SimpleNamespace(text='仅用于负载测试的虚构文章。'*200, model='fake', usage={},
                                         finish_reason='stop', request_id='fake', elapsed=model_delay)
                control.finish(cid, result)
                return result.text[:900], result.text, False
            finally:
                with model_lock:
                    model['active'] -= 1
    llm.generate = generate
    for vid in vids:
        llm.start_job(vid, pids, samples=5)
    # Start with a visible set of ten active workers before applying injected delays.
    deadline = time.monotonic()+10
    while model['peak'] < 10 and time.monotonic() < deadline:
        time.sleep(.01)
    remote.delay = .15 if args.scenario == 'slow' else .01
    if args.scenario == 'failure':
        remote.fail_at = remote.uploads+30
    server_class = getattr(server, 'BoundedHTTPServer', ThreadingHTTPServer)
    httpd = server_class(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monitor = None
    if args.kind == 'after':
        from novel_blind_eval.runtime import Monitor
        monitor = Monitor(httpd)
    ready = dict(port=httpd.server_port, token=token, db_bytes=len(remote.data),
                 rescue_port=None, rescue_token=None)
    Path(args.ready).write_text(json.dumps(ready), encoding='utf-8')
    peaks = {}
    while True:
        current = resources()
        for key, value in current.items():
            peaks[key] = max(peaks.get(key, 0), value)
        metrics = httpd.runtime_metrics() if hasattr(httpd, 'runtime_metrics') else {}
        if metrics:
            peaks['queued_requests'] = max(peaks.get('queued_requests', 0), sum(p['queued'] for p in metrics['lanes'].values()))
            peaks['queued_jobs'] = max(peaks.get('queued_jobs', 0), metrics.get('background', {}).get('queued', 0))
            peaks['pending_headers'] = max(peaks.get('pending_headers', 0), metrics['pending_headers'])
        Path(args.metrics).write_text(json.dumps(dict(peaks=peaks, runtime=metrics, model=dict(model),
                                                      uploads=remote.uploads)), encoding='utf-8')
        time.sleep(.02)


async def request(port, path, token, timeout):
    start = time.perf_counter()
    writer = None
    cause = ''
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            authorization = ('Authorization: Bearer '+token) if path == '/status' else ('Cookie: rw_session='+token)
            writer.write(f'GET {path} HTTP/1.0\r\nHost: localhost\r\n{authorization}\r\n\r\n'.encode())
            await writer.drain()
            line = await reader.readline()
            status = int(line.split()[1])
            length = None
            while True:
                header = await reader.readline()
                if header in (b'\r\n', b'\n', b''):
                    break
                if header.lower().startswith(b'content-length:'):
                    length = int(header.split(b':', 1)[1])
            body = await reader.readexactly(length) if length is not None else await reader.read()
            if status in (429, 503):
                cause = 'admission' if b'capacity or request deadline' in body else 'application_unavailable'
    except TimeoutError:
        status, cause = 0, 'timeout'
    except ConnectionRefusedError:
        status, cause = 0, 'connection_refused'
    except ConnectionResetError:
        status, cause = 0, 'connection_reset'
    except (OSError, ValueError, IndexError, asyncio.IncompleteReadError) as exc:
        status = 0
        cause = type(exc).__name__
    finally:
        if writer:
            writer.close()
    return (time.perf_counter()-start)*1000, status, cause


def summarize(samples):
    if not samples:
        return {}
    values = sorted(item[0] for item in samples)
    def percentile(p):
        return round(values[max(0, math.ceil(len(values)*p)-1)], 2)
    statuses = {}
    causes = {}
    for _, status, cause in samples:
        statuses[str(status)] = statuses.get(str(status), 0)+1
        if cause:
            causes[cause] = causes.get(cause, 0)+1
    successes = sorted(t for t, status, _ in samples if status == 200)
    return dict(n=len(values), p50_ms=percentile(.5), p95_ms=percentile(.95), p99_ms=percentile(.99),
                success_p95_ms=round(successes[math.ceil(len(successes)*.95)-1], 2) if successes else None,
                statuses=statuses, causes=causes,
                rejection_pct=round(100*(statuses.get('503', 0)+statuses.get('429', 0))/len(values), 2),
                error_pct=round(100*sum(n for s, n in statuses.items() if s not in ('200', '503'))/len(values), 2))


async def clients(ready, level, rounds, timeout, duration):
    loop = asyncio.get_running_loop()
    late_resets = []
    def on_exception(loop, context):
        # Windows Proactor can log shutdown errors after a fully-read response.
        # Request-time resets remain explicit failures in request().
        if isinstance(context.get('exception'), ConnectionResetError):
            late_resets.append(1)
        else:
            loop.default_exception_handler(context)
    loop.set_exception_handler(on_exception)
    samples, health, maintenance, rescue_samples = [], [], [], []
    running = True
    paths = ['/api/admin/jobs', '/api/admin/workspace', '/jobs', '/api/results']
    async def client(i):
        n = 0
        while n < rounds or time.perf_counter()-start < duration:
            samples.append(await request(ready['port'], paths[(i+n)%len(paths)], ready['token'], timeout))
            n += 1
    async def probe(path, destination, port, token):
        while running:
            destination.append(await request(port, path, token, timeout))
            await asyncio.sleep(.05)
    probes = [asyncio.create_task(probe('/api/health', health, ready['port'], ready['token'])),
              asyncio.create_task(probe('/api/admin/system', maintenance, ready['port'], ready['token']))]
    if ready['rescue_port']:
        probes.append(asyncio.create_task(probe('/status', rescue_samples, ready['rescue_port'], ready['rescue_token'])))
    start = time.perf_counter()
    await asyncio.gather(*(client(i) for i in range(level)))
    elapsed = time.perf_counter()-start
    running = False
    await asyncio.gather(*probes)
    return dict(clients=level, seconds=round(elapsed, 3), requests_per_second=round(len(samples)/elapsed, 2),
                business=summarize(samples), health=summarize(health), maintenance=summarize(maintenance),
                rescue=summarize(rescue_samples), late_close_resets=len(late_resets))


def read_json(path):
    for _ in range(10):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            time.sleep(.03)
    raise RuntimeError('target did not produce valid metrics')


def run_case(args, root, kind, scenario, level):
    with tempfile.TemporaryDirectory(prefix='nbe-load-') as temp:
        temp = Path(temp)
        env = dict(os.environ, STORAGE_BACKEND='local', ADMIN_TOKEN='benchmark-only',
                   SECRETS_FILE=str(temp/'secrets.json'), UPDATES_DIR=str(temp/'updates'),
                   DATA_DIR=str(temp/'data'), PYTHONDONTWRITEBYTECODE='1', RESCUE_PORT='0')
        env.pop('NOVEL_RUNTIME_CONTROL', None)
        service = None
        if kind == 'after':
            from novel_blind_eval.rescue import Service
            class Updater:
                @staticmethod
                def state():
                    return dict(current=str(root), sha='load', previous=None)
            service = Service(temp/'control', root, Updater, 0)
            env.update(NOVEL_RUNTIME_CONTROL=str(temp/'control'), NOVEL_BLIND_EVAL_BOOT_ID='load')
        command = [sys.executable, '-X', 'utf8', '-B', str(Path(__file__).resolve()), '--target', '--root', str(root),
                   '--kind', kind, '--scenario', scenario, '--mib', str(args.mib),
                   '--ready', str(temp/'ready.json'), '--metrics', str(temp/'metrics.json')]
        with (temp/'target.log').open('w', encoding='utf-8') as log:
            process = subprocess.Popen(command, env=env, cwd=temp, stdout=log, stderr=log)
            try:
                if service:
                    service.attach(process, 'load')
                deadline = time.monotonic()+40
                while not (temp/'ready.json').exists():
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError((temp/'target.log').read_text(encoding='utf-8')[-4000:])
                    time.sleep(.05)
                ready = read_json(temp/'ready.json')
                if service:
                    ready.update(rescue_port=service.http.server_port, rescue_token=service.token)
                result = asyncio.run(clients(ready, level, args.rounds, args.timeout, args.duration))
                result.update(kind=kind, scenario=scenario, db_bytes=ready['db_bytes'], **read_json(temp/'metrics.json'))
                return result
            finally:
                process.kill()
                process.wait(timeout=5)
                if service:
                    service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-ref', default='d6c89e2')
    parser.add_argument('--output', default='data/load-report.json')
    parser.add_argument('--levels', default='10,100,500,1000')
    parser.add_argument('--scenarios', default='generation,slow,failure')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--timeout', type=float, default=3)
    parser.add_argument('--duration', type=float, default=3)
    parser.add_argument('--mib', type=int, default=4)
    parser.add_argument('--target', action='store_true')
    for name in ('root', 'kind', 'scenario', 'ready', 'metrics'):
        parser.add_argument('--'+name)
    args = parser.parse_args()
    if args.target:
        return target(args)
    if (not 1 <= args.rounds <= 100 or not .1 <= args.timeout <= 30 or not 1 <= args.duration <= 60
            or not 0 <= args.mib <= 64 or any(not 1 <= int(n) <= 1000 for n in args.levels.split(','))
            or set(args.scenarios.split(',')) - {'generation', 'slow', 'failure'}):
        parser.error('bounded benchmark: clients 1-1000, rounds 1-100, timeout .1-30, duration 1-60, MiB 0-64')
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo))
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(environment=dict(os=platform.platform(), python=sys.version, cpu=platform.processor(),
                                    logical_cpus=os.cpu_count(), client_on_same_host=True),
                  settings=dict(levels=args.levels, scenarios=args.scenarios, rounds=args.rounds,
                                timeout_seconds=args.timeout, minimum_seconds=args.duration, padding_mib=args.mib,
                                model_concurrency=10, model_seconds=dict(generation=.2, slow=1, failure=.2),
                                drive_seconds=dict(generation=.01, slow=.15, failure=.01)),
                  baseline=subprocess.check_output(['git', 'rev-parse', args.baseline_ref], cwd=repo, text=True).strip(),
                  candidate_base=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(), rows=[])
    with tempfile.TemporaryDirectory(prefix='nbe-baseline-') as base:
        archive = subprocess.check_output(['git', 'archive', args.baseline_ref], cwd=repo)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(base, filter='data')
        for scenario in args.scenarios.split(','):
            for level in map(int, args.levels.split(',')):
                for kind, root in (('before', base), ('after', repo)):
                    row = run_case(args, root, kind, scenario, level)
                    report['rows'].append(row)
                    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                    print(json.dumps(dict(kind=kind, scenario=scenario, clients=level, **row['business']), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
