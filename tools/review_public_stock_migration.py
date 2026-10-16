"""Check frozen legacy SQLite copies against an exact archived application tree.

No database is published or modified in place. This verifies preservation and
repeatable initialization, not refill, source eligibility or HTTP issuance.
"""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, default=lambda b: {'bytes': b.hex()})


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def contents(path):
    # immutable disables sidecars on the source capture as well as writes.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as c:
        return connection_contents(c)


def connection_contents(c):
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    result = {}
    for table in tables:
        columns = [r[1] for r in c.execute('PRAGMA table_info(' + quoted(table) + ')')]
        rows = [dict(zip(columns, row)) for row in c.execute('SELECT * FROM ' + quoted(table))]
        # The generic database revision can increment even on no-op migration
        # bookkeeping. All other metadata and every domain row are compared.
        if table == 'meta':
            rows = [r for r in rows if r['key'] != 'data_version']
        result[table] = dict(columns=columns, rows=sorted(rows, key=encoded))
    return result


def preservation(before, after):
    for table, old in before.items():
        if table == 'meta':
            continue  # migration is allowed to add/version its own metadata
        assert table in after, f'Original table removed: {table}'
        assert set(old['columns']) <= set(after[table]['columns']), f'Original columns removed: {table}'
        projected = [{k: row[k] for k in old['columns']} for row in after[table]['rows']]
        if table == 'human_ai_plans':
            # Only a new config field may be added; old values, timestamps,
            # model snapshots and audit owners must stay unchanged.
            expected = {r['id']: r for r in old['rows']}
            for row in projected:
                original = expected[row['id']]
                old_spec, new_spec = json.loads(original['spec']), json.loads(row['spec'])
                assert all(new_spec.get(k) == v for k, v in old_spec.items()), 'Old plan configuration changed during migration'
                assert set(new_spec) - set(old_spec) <= {'target_inventory'}, 'Unexpected plan configuration migration'
                row['spec'] = original['spec']
        assert encoded(sorted(projected, key=encoded)) == encoded(old['rows']), f'Original rows changed/added/removed: {table}'


def verify_application(application, candidate):
    if (application / '.env').exists():
        raise AssertionError('Use a clean git archive with no .env')
    entries = subprocess.check_output(['git', 'ls-tree', '-r', candidate, '--', 'novel_blind_eval'], cwd=ROOT, text=True)
    expected = {}
    for entry in entries.splitlines():
        header, name = entry.split('\t', 1)
        _, kind, blob = header.split()
        assert kind == 'blob', 'Unexpected application tree entry'
        expected[name] = blob
    assert expected, 'Candidate application tree is empty'
    for name, blob in expected.items():
        value = (application / name).read_bytes()
        actual = hashlib.sha1(b'blob ' + str(len(value)).encode() + b'\0' + value).hexdigest()
        assert actual == blob, f'Application differs from fixed candidate: {name}'
    actual_python = {p.relative_to(application).as_posix() for p in (application / 'novel_blind_eval').rglob('*.py')}
    assert actual_python == {p for p in expected if p.endswith('.py')}, 'Unexpected application Python files'
    return dict(files=len(expected), git_tree=subprocess.check_output(['git', 'rev-parse', candidate + ':novel_blind_eval'], cwd=ROOT, text=True).strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--application', type=Path, required=True, help='Clean archive of the candidate')
    parser.add_argument('--candidate', required=True, help='Fixed Git SHA available in this repository')
    parser.add_argument('--fixtures', type=Path, required=True, help='Directory containing the immutable old DBs')
    parser.add_argument('--manifest', type=Path, default=ROOT / 'docs/evidence/public-stock/legacy-capture-manifest.json')
    parser.add_argument('--require-target-migration', action='store_true', help='Check effective legacy target via plan settings (persistence occurs on save)')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.application = args.application.resolve()
    args.fixtures = args.fixtures.resolve()
    candidate = subprocess.check_output(['git', 'rev-parse', args.candidate + '^{commit}'], cwd=ROOT, text=True).strip()
    report = dict(candidate=candidate, script_sha256=digest(Path(__file__).read_bytes()),
                  capture_manifest_sha256=digest(args.manifest.read_bytes()), checks=[],
                  scope='Exact archived application; immutable synthetic old database sources; two db.init calls per temporary copy; no model/network calls',
                  pending=['public eligibility/claimed reuse', 'old model_wait and explicit new binding', 'new-source refill and source dedupe', 'nonempty site unknown ledger migration'])
    report['application'] = verify_application(args.application, candidate)
    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    sys.path.insert(0, str(args.application))
    with tempfile.TemporaryDirectory(prefix='public-stock-migration-') as temporary, ExitStack() as stack:
        temporary = Path(temporary)
        stack.enter_context(patch.dict(os.environ, {'STORAGE_BACKEND': 'local', 'ADMIN_TOKEN': 'synthetic-migration-only',
                                                   'DATA_DIR': str(temporary), 'DB_PATH': str(temporary / 'unused.db')}))
        from novel_blind_eval import config, credentials, db, llm, model_transport
        assert Path(db.__file__).resolve().is_relative_to(args.application), 'Imported wrong application'
        stack.enter_context(patch.object(credentials, 'path', return_value=temporary / 'credentials.json'))
        model = stack.enter_context(patch.object(llm, 'chat', side_effect=AssertionError('Migration must not call models')))
        transport = stack.enter_context(patch.object(model_transport, 'open_request', side_effect=AssertionError('Transport forbidden')))
        network = stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')))
        for captured in manifest['snapshots']:
            name = captured['file']
            check = dict(file=name, result='fail')
            report['checks'].append(check)
            source = (args.fixtures / name).resolve()
            try:
                assert source.parent == args.fixtures, 'Fixture must be a direct child of the capture directory'
                before_hash = digest(source.read_bytes())
                assert before_hash == captured['sha256'], 'Source fixture hash mismatch'
                before = contents(source)
                check['source_sha256_before'] = before_hash
                check['old_table_counts'] = {k: len(v['rows']) for k, v in before.items()}
                check['site_unknown_rows'] = sum(r['status'] == 'uncertain' for r in before['site_model_calls']['rows'])
                target = temporary / name
                shutil.copyfile(source, target)
                with patch.object(config, 'DB_PATH', target):
                    db.init()
                    with db.read() as c:
                        first = connection_contents(c)
                    preservation(before, first)
                    if args.require_target_migration:
                        from novel_blind_eval import human_ai_plans as plans
                        targets = {}
                        for row in first['human_ai_plans']['rows']:
                            spec = json.loads(row['spec'])
                            old = next(r for r in before['human_ai_plans']['rows'] if r['id'] == row['id'])
                            old_spec = json.loads(old['spec'])
                            expected = old_spec.get('target_inventory', old_spec['max_pending'])
                            with db.read() as c:
                                effective = plans.settings(c, row['id'])['target_inventory']
                            assert effective == expected, 'Missing/wrong effective target_inventory migration'
                            targets[row['id']] = effective
                        check['migrated_targets'] = targets
                    db.init()
                    with db.read() as c:
                        second = connection_contents(c)
                        if args.require_target_migration:
                            assert targets == {pid: plans.settings(c, pid)['target_inventory'] for pid in targets}, 'Effective target drifted'
                    assert encoded(first) == encoded(second), 'Second initialization changed persistent domain data or migration metadata'
                    check['migrated_rows_sha256'] = digest(encoded(first).encode())
                    check['original_rows_preserved'] = True
                    check['second_initialization_unchanged'] = True
                    check['result'] = 'pass'
            except Exception as exc:
                check['reason'] = str(exc)
                traceback.print_exc()
            finally:
                if source.is_file():
                    check['source_sha256_after'] = digest(source.read_bytes())
                    if check['source_sha256_after'] != captured['sha256']:
                        check.update(result='fail', reason='Original captured DB changed')
            print(name + ': ' + check['result'], flush=True)
        report['model_calls'] = model.call_count
        report['transport_calls'] = transport.call_count
        report['network_calls'] = network.call_count
        if any((model.call_count, transport.call_count, network.call_count)):
            report['checks'].append(dict(file='external-effects', result='fail', reason='Forbidden external operation attempted'))
    report['application_after'] = verify_application(args.application, candidate)
    report['passed'] = sum(c['result'] == 'pass' for c in report['checks'])
    report['failed'] = sum(c['result'] != 'pass' for c in report['checks'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Preservation checks: {report['passed']} passed; {report['failed']} failed")
    return bool(report['failed'])


if __name__ == '__main__':
    raise SystemExit(main())
