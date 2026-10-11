"""Capture pre-public-inventory SQLite fixtures using the actual old scheduler.

Only run on the fixed old application tree. DBs contain synthetic identities and
stay under ignored outputs; publish the hash manifest, not the databases.
"""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
from unittest.mock import patch

import review_public_stock as fixture
from novel_blind_eval import credentials, db, llm, model_transport

OLD = '8ef9a513279fe0f6b8e4ce71ad486d9a87a89c98'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = fixture.ROOT
    if subprocess.check_output(['git', 'diff', OLD, '--', 'novel_blind_eval'], cwd=root):
        raise SystemExit('Legacy fixture must be captured from the unchanged old application tree')
    args.output.mkdir(parents=True, exist_ok=True)
    suite = fixture.LegacyInventory('test_restarting_legacy_ready_failed_unknown_preserves_all_rows_and_output')
    snapshots = []

    def save(name):
        target = (args.output / name).resolve()
        if target.exists():
            raise RuntimeError('Refusing to overwrite a captured legacy database')
        with db.read() as c:
            destination = sqlite3.connect(target)
            try:
                c.backup(destination)
            finally:
                destination.close()
            states = {r[0]: r[1] for r in c.execute('SELECT status,COUNT(*) FROM human_ai_tasks GROUP BY status')}
        rows = suite.frozen()
        snapshots.append(dict(file=name, sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                              task_states=states, output_count=len(rows['blind_outputs']),
                              frozen_rows_sha256=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()))

    with tempfile.TemporaryDirectory() as temporary, \
         patch.object(credentials, 'path', return_value=Path(temporary) / 'credentials.json'), \
         patch.object(socket.socket, 'connect', fixture.connect_loopback_only(socket.socket.connect)), \
         patch.object(model_transport, 'open_request', side_effect=AssertionError('Real model transport forbidden')):
        try:
            suite.setUp()
            suite.seed_old_pool()
            save('old-seven-ready.db')
            before = suite.frozen()
            with patch.object(llm, 'chat', side_effect=AssertionError('Legacy claim must reuse saved content')):
                status, result = suite.client.call('POST', '/api/human-ai', {'request_key': 'legacy-claimed'})
            suite.assertEqual(status, 200, result)
            suite.assertEqual(suite.frozen()['blind_calls'], before['blind_calls'])
            save('old-one-claimed.db')
        finally:
            suite.doCleanups()
    report = dict(application_base=OLD, head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(),
                  capture_tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  fixture_tool_sha256=hashlib.sha256(Path(fixture.__file__).read_bytes()).hexdigest(),
                  same_source_note='Old per-owner scheduler legitimately produced these duplicate-source cases. New dedupe must not erase historical content; new source eligibility is checked separately.',
                  scope='Synthetic local accounts and model replies; live HTTP claim; no external services', snapshots=snapshots)
    (args.output / 'manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
