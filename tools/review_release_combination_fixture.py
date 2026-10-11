"""Loopback-only UI acceptance fixture; all accounts, keys, Drive and model output are synthetic."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
os.environ['STORAGE_BACKEND'] = 'local'
os.environ['ADMIN_TOKEN'] = 'test-token'

from test_google_outage_acceptance import GoogleOutageAcceptance
from novel_blind_eval import admin_keys, config, db, llm, models, model_transport, server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    suite = GoogleOutageAcceptance()
    requests, setups = [], []
    lock = threading.Lock()
    mode = {'fail': False, 'synthetic_calls': 0}

    def write(name, data):
        temporary = out / (name + '.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(out / name)

    original_send = server.Handler.send_response
    def response(handler, code, *rest):
        with lock:
            requests.append({'method': handler.command, 'path': handler.path, 'status': code,
                             'key_present': bool(handler.headers.get('X-API-Key')),
                             'cookie_present': bool(handler.headers.get('Cookie'))})
        return original_send(handler, code, *rest)

    def chat(*args, **kwargs):
        mode['synthetic_calls'] += 1
        if mode['fail']:
            raise llm.LLMError('synthetic acceptance model unavailable')
        return 'OK'

    def routes():
        with db.read() as c:
            return json.loads(db.get_meta(c, 'model_routing') or '{}')

    original_setup = models.quick_setup
    def quick(body):
        before = routes()
        result = original_setup(body)
        with lock:
            setups.append({'requested_group': body.get('group_id'), 'model': body.get('model'),
                           'group_id': result.get('group_id'), 'profile_id': result.get('profile_id'),
                           'ok': result.get('ok'), 'needs_model': result.get('needs_model'),
                           'before': before, 'after': routes()})
        return result

    try:
        suite.setUp()
        with ExitStack() as patches:
            patches.enter_context(patch.object(config, 'PUBLIC_URL', f'http://127.0.0.1:{suite.http.server_port}'))
            patches.enter_context(patch.object(model_transport, 'open_request', side_effect=AssertionError('real model forbidden')))
            patches.enter_context(patch.object(model_transport, 'discover', return_value=['good', 'candidate']))
            patches.enter_context(patch.object(models, 'start_discovery'))
            patches.enter_context(patch.object(llm, 'chat', side_effect=chat))
            patches.enter_context(patch.object(server.Handler, 'send_response', response))
            good = models.quick_setup({'base_url': 'https://baseline.invalid/v1', 'api_key': 'synthetic-baseline', 'model': 'good'})
            assert good['ok'], good
            baseline = routes()
            mode.update(fail=True, synthetic_calls=0)
            patches.enter_context(patch.object(models, 'quick_setup', side_effect=quick))
            key = admin_keys.regenerate()['key']
            write('ready.json', {'url': f'http://127.0.0.1:{suite.http.server_port}/settings', 'synthetic_key': key})
            print('Loopback fixture ready', flush=True)
            seen = None
            until = time.monotonic() + 2400
            while time.monotonic() < until:
                command_file = out / 'control.json'
                command = json.loads(command_file.read_text(encoding='utf-8-sig')) if command_file.exists() else None
                if command and command['id'] != seen:
                    seen = command['id']
                    action = command['action']
                    if action == 'stop':
                        break
                    if action != 'inspect':
                        raise ValueError(action)
                    with db.read() as c:
                        counts = {name: c.execute('SELECT COUNT(*) FROM ' + name).fetchone()[0]
                                  for name in ('model_groups', 'model_profiles')}
                    with lock:
                        write('state.json', {'id': seen, 'baseline_routes': baseline, 'routes': routes(),
                              'counts': counts, 'synthetic_calls': mode['synthetic_calls'],
                              'initial_key_valid': admin_keys.authorized(key), 'key_exists': admin_keys.status()['exists'],
                              'requests': list(requests), 'setups': list(setups)})
                time.sleep(.1)
            write('shutdown.json', {'stopped': True, 'synthetic_calls': mode['synthetic_calls'], 'real_model_calls': 0})
    finally:
        suite.doCleanups()
        # Only the throwaway credential file created by this fixture is removed.
        (out / 'ready.json').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
