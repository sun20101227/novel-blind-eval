"""Temporary loopback server for real desktop-client contract integration.

Run with --control-dir <new temporary directory>. It writes only base.json and
reads optional commands from command.json: replace, rollback, disable, stop.
Each command is applied once then removed; state.json acknowledges it. Accounts
are synthetic: target-reader / old-reader-password; admin / admin. Never deploy.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control-dir', required=True, type=Path)
    parser.add_argument('--loopback-origin', action='store_true', help='Use loopback PUBLIC_URL for browser UI checks only')
    options = parser.parse_args()
    # Force ephemeral local data before importing any application/test modules.
    with tempfile.TemporaryDirectory(prefix='nbe-client-contract-') as temp:
        os.environ['DATA_DIR'] = temp
        os.environ['STORAGE_BACKEND'] = 'local'
        from test_client_prompt_sync import seed_release
        from test_account_management_complete import LocalManagement
        from novel_blind_eval import config, db
        control = options.control_dir.resolve()
        control.mkdir(parents=True, exist_ok=False)
        fx = LocalManagement('runTest')
        try:
            fx.setUp()
            with patch.object(config, 'PUBLIC_URL', fx.base if options.loopback_origin else 'https://novel.yachiyo8000.cn'):
                with db.connect() as c:
                    first, variant = seed_release(c)
                (control / 'base.json').write_text(json.dumps({'base_url': fx.base}), encoding='utf-8')
                print(json.dumps({'base_url': fx.base}), flush=True)
                second = None
                deadline = time.monotonic() + 1800
                while time.monotonic() < deadline:
                    command_path = control / 'command.json'
                    if command_path.exists():
                        command = json.loads(command_path.read_text(encoding='utf-8-sig'))['command']
                        command_path.unlink()
                        if command == 'stop':
                            break
                        with db.connect() as c:
                            if command == 'replace':
                                c.execute("UPDATE evolution_releases SET status='superseded' WHERE id=?", (first,))
                                second, _ = seed_release(c, '新版正式提示词', previous=first)
                            elif command == 'rollback' and second:
                                c.execute("UPDATE evolution_releases SET status='rolled_back',rolled_back_at=? WHERE id=?", (db.now(), second))
                                c.execute("UPDATE evolution_releases SET status='active' WHERE id=?", (first,))
                            elif command == 'disable':
                                c.execute("UPDATE variants SET status='rejected' WHERE id=?", (variant,))
                            else:
                                raise ValueError('Unknown fixture command')
                        (control / 'state.json').write_text(json.dumps({'completed': command}), encoding='utf-8')
                    time.sleep(.1)
        finally:
            fx.doCleanups()


if __name__ == '__main__':
    main()
