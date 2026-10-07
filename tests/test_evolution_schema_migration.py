import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, credentials, db, self_evolution


class EvolutionSchemaMigrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'test.db'),
                  patch.object(credentials, 'path', return_value=Path(tmp.name) / 'credentials.json')):
            p.start()
            self.addCleanup(p.stop)

    def legacy(self, c):
        c.executescript(self_evolution.SCHEMA.replace('self_evolution', 'evolution'))
        for table in ('evolution_runs', 'evolution_candidates', 'evolution_events'):
            columns = c.execute(f'PRAGMA table_info({table})').fetchall()
            c.execute(f"INSERT INTO {table} VALUES({','.join('?' for _ in columns)})",
                      [1 if row['type'] in ('INTEGER', 'REAL') else 'preserved' for row in columns])
        c.commit()

    def snapshot(self, c):
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: [tuple(r) for r in c.execute(f'SELECT * FROM {t}')] for t in tables}

    def test_new_init_is_idempotent_and_both_schemas_coexist(self):
        db.init()
        db.init()
        with db.connect() as c:
            self.assertIn('candidate_id', {r['name'] for r in c.execute('PRAGMA table_info(evolution_runs)')})
            self.assertIn('base_variant_id', {r['name'] for r in c.execute('PRAGMA table_info(self_evolution_runs)')})
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_legacy_init_keeps_all_rows_and_repeat_init_is_safe(self):
        with db.connect() as c:
            self.legacy(c)
            before = self.snapshot(c)
        db.init()
        db.init()
        with db.connect() as c:
            for table, rows in before.items():
                self.assertEqual([tuple(r) for r in c.execute(f'SELECT * FROM self_{table}')], rows)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_runs').fetchone()[0], 0)
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_partial_legacy_schema_fails_before_any_rename(self):
        with db.connect() as c:
            self.legacy(c)
            c.execute('ALTER TABLE evolution_candidates RENAME COLUMN strategy TO unknown_strategy')
            c.commit()
            before = self.snapshot(c)
            with self.assertRaisesRegex(RuntimeError, '结构不完整'):
                self_evolution.migrate_legacy_tables(c)
            self.assertEqual(self.snapshot(c), before)

    def test_duplicate_destination_fails_without_changing_data(self):
        with db.connect() as c:
            self.legacy(c)
            c.executescript(self_evolution.SCHEMA)
            before = self.snapshot(c)
            with self.assertRaisesRegex(RuntimeError, '同时存在'):
                self_evolution.migrate_legacy_tables(c)
            self.assertEqual(self.snapshot(c), before)

    def test_ddl_failure_rolls_back_all_renames(self):
        with db.connect() as c:
            self.legacy(c)
            before = self.snapshot(c)
            calls = []
            def authorize(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_ALTER_TABLE:
                    calls.append(second)
                    if len(calls) == 2:
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            c.set_authorizer(authorize)
            with self.assertRaises(sqlite3.DatabaseError):
                self_evolution.migrate_legacy_tables(c)
            c.set_authorizer(None)
            self.assertEqual(len(calls), 2)
            self.assertEqual(self.snapshot(c), before)

    def test_production_schema_and_records_are_not_renamed(self):
        db.init()
        with db.connect() as c:
            c.execute("INSERT INTO evolution_candidates(name,strategy_json,created_at,updated_at) VALUES('production','{}','now','now')")
            c.commit()
            before = self.snapshot(c)
            self_evolution.migrate_legacy_tables(c)
            self.assertEqual(self.snapshot(c), before)
