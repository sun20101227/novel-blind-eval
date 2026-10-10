"""Local synthetic preview only. Uses real server routes and temporary fixtures.

Run from the repository root, then open the printed loopback URL. Sign in with
admin/admin or operator-user/operator-password. No production data or services.
Stop with Ctrl+C to close the server and remove its temporary identity database.
"""
from pathlib import Path
import sys
import threading

sys.path[:0] = [str(Path(__file__).resolve().parents[1]),
               str(Path(__file__).resolve().parents[1] / 'tests')]
from test_account_management_complete import LocalManagement
from novel_blind_eval import config


if __name__ == '__main__':
    fixture = LocalManagement('runTest')
    try:
        fixture.setUp()
        config.PUBLIC_URL = fixture.base
        print(f'Synthetic preview: {fixture.base}/login?next=/users', flush=True)
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        fixture.doCleanups()
