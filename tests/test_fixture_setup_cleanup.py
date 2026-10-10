"""Injected setup failures must unwind fixtures without hashes or model work."""
from contextlib import ExitStack
import importlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import test_account_management_complete as management
import test_account_management_pages as pages
import test_auto_generation as generation
import test_client_prompt_sync as clients
import test_cloud
from novel_blind_eval import auth, cloud, config, credentials, db, models, server, updater


class SetupFailure(RuntimeError):
    pass


class FixtureCleanup(unittest.TestCase):
    def state(self):
        return ({name: getattr(config, name) for name in (
                    'STORAGE_BACKEND', 'ADMIN_TOKEN', 'PUBLIC_URL', 'DATA_DIR', 'DB_PATH',
                    'BACKUP_DIR', 'PRIVATE', 'RATE_LIMIT_PER_MIN', 'CHAPTER_CHARS', 'LLM_CONCURRENCY')},
                cloud.store, credentials.path, models.start_discovery, auth.send_mail,
                server._rate, updater.directory, dict(os.environ))

    def run_failed(self, base, *, after_setup=False):
        class Probe(base):
            def setUp(self):
                super().setUp()
                if after_setup:
                    raise SetupFailure('after setup')

            def runTest(self):
                self.fail('The injected failure must prevent the test body')

        case = Probe('runTest')
        self.addCleanup(case.doCleanups)  # Also unwind the pre-fix case on a failed assertion.
        before = self.state()
        result = unittest.TestResult()
        case.run(result)  # Real unittest skips tearDown on setup failure.
        self.assertEqual(len(result.errors), 1, result.errors)
        self.assertIn('SetupFailure', result.errors[0][1])
        self.assertEqual(result.failures, [])
        self.assertEqual(self.state(), before)
        # A drained cleanup stack must not roll back a later fixture's changes.
        with patch.object(config, 'CHAPTER_CHARS', 987654):
            case.doCleanups()
            self.assertEqual(config.CHAPTER_CHARS, 987654)
        return case

    def track_temps(self, stack):
        roots = []
        original = tempfile.TemporaryDirectory
        def create(*args, **kwargs):
            value = original(*args, **kwargs)
            roots.append(Path(value.name))
            return value
        stack.enter_context(patch.object(tempfile, 'TemporaryDirectory', side_effect=create))
        return roots

    def assert_removed(self, roots):
        self.assertTrue(roots)
        self.assertTrue(all(not root.exists() for root in roots))

    def test_nested_local_failure_before_database_init_restores_every_patch(self):
        for fixture in (management.LocalManagement, clients.LocalClient, pages.LocalAccountPages):
            with self.subTest(fixture=fixture.__name__), ExitStack() as stack:
                roots = self.track_temps(stack)
                stack.enter_context(patch.object(db, 'init', side_effect=SetupFailure('database init')))
                self.run_failed(fixture)
                self.assert_removed(roots)

    def test_nested_local_late_failure_closes_started_http_and_temp_volume(self):
        for fixture in (management.LocalManagement, clients.LocalClient, pages.LocalAccountPages):
            with self.subTest(fixture=fixture.__name__), ExitStack() as stack:
                roots = self.track_temps(stack)
                servers = []
                def fail_prepare(case):
                    servers.append((case.fx.http, case.fx.thread))
                    raise SetupFailure('prepare after HTTP start')
                stack.enter_context(patch.object(db, 'init', return_value=None))
                stack.enter_context(patch.object(management.ManagementChecks, 'prepare', fail_prepare))
                self.run_failed(fixture)
                self.assert_removed(roots)
                self.assertEqual(len(servers), 1)
                site, thread = servers[0]
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertEqual(site.socket.fileno(), -1)

    def test_nested_cloud_attach_failure_closes_connections_and_restores_authority(self):
        for fixture in (management.CloudManagement, clients.CloudClient, pages.DriveAccountPages):
            with self.subTest(fixture=fixture.__name__), ExitStack() as stack:
                roots = self.track_temps(stack)
                connections = []
                def fail_attach(case):
                    case.store.memory = sqlite3.connect(':memory:')
                    case.store.read_memory = sqlite3.connect(':memory:')
                    connections.extend((case.store.memory, case.store.read_memory))
                    (case.root / 'fixture-only').write_text('temporary', encoding='utf-8')
                    raise SetupFailure('attach')
                stack.enter_context(patch.object(test_cloud.CloudTest, 'attach', fail_attach))
                self.run_failed(fixture)
                self.assert_removed(roots)
                for connection in connections:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        connection.execute('SELECT 1')

    def test_cloud_setup_failure_between_patch_starts_restores_earlier_patches(self):
        with ExitStack() as stack:
            roots = self.track_temps(stack)
            patch_type = type(patch.object(credentials, 'path'))
            original = patch_type.start
            def fail_start(item):
                if item.attribute == 'path' and item.getter() is credentials:
                    raise SetupFailure('credential path patch')
                return original(item)
            stack.enter_context(patch.object(patch_type, 'start', fail_start))
            self.run_failed(test_cloud.CloudTest)
            self.assert_removed(roots)

    def test_cloud_close_failure_still_unwinds_remaining_resources(self):
        class Probe(test_cloud.CloudTest):
            def setUp(self):
                super().setUp()
                self.writer = self.store.memory = MagicMock()
                self.reader = self.store.read_memory = MagicMock()
                self.reader.close.side_effect = RuntimeError('reader close failed')
                raise SetupFailure('after connections acquired')

            def runTest(self):
                self.fail('The injected failure must prevent the test body')

        case = Probe('runTest')
        self.addCleanup(case.doCleanups)
        before = self.state()
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual(len(result.errors), 2, result.errors)
        self.assertIn('SetupFailure', result.errors[0][1])
        self.assertIn('reader close failed', result.errors[1][1])
        self.assertEqual(result.failures, [])
        self.assertEqual(self.state(), before)
        self.assertFalse(case.root.exists())
        self.assertIsNone(case.store.memory)
        self.assertIsNone(case.store.read_memory)
        case.doCleanups()
        case.reader.close.assert_called_once_with()
        case.writer.close.assert_called_once_with()

    def test_borrowed_cloud_teardown_remains_importable_and_cleans_once(self):
        governance = importlib.import_module('test_auto_generation_governance')
        groups = importlib.import_module('test_model_groups')
        self.assertTrue(callable(governance.AutoGenerationGovernance.tearDownCloud))
        self.assertTrue(callable(governance.AutoGenerationGovernance.tearDown))
        case = groups.Groups('runTest')
        self.addCleanup(case.doCleanups)
        before = self.state()
        case.setUp()  # Does not attach, initialize databases, or hash passwords.
        writer = case.store.memory = MagicMock()
        reader = case.store.read_memory = MagicMock()
        case.tearDown()  # Existing composed fixtures still call this directly.
        self.assertEqual(self.state(), before)
        self.assertFalse(case.root.exists())
        with patch.object(config, 'CHAPTER_CHARS', 987654):
            case.doCleanups()
            self.assertEqual(config.CHAPTER_CHARS, 987654)
        reader.close.assert_called_once_with()
        writer.close.assert_called_once_with()

    def test_supply_setup_stages_restore_global_configuration_without_teardown(self):
        for stage in ('attach', 'save_group', 'concurrency_patch', 'after_setup'):
            with self.subTest(stage=stage), ExitStack() as stack:
                roots = self.track_temps(stack)
                stack.enter_context(patch.object(generation.Supply, 'attach',
                    side_effect=SetupFailure('attach') if stage == 'attach' else None))
                stack.enter_context(patch.object(models, 'save_group', return_value={'id': 'fixture-group'},
                    side_effect=SetupFailure('save_group') if stage == 'save_group' else None))
                stack.enter_context(patch.object(models, 'discover', return_value={}))
                stack.enter_context(patch.object(models, 'bind', return_value={'id': 'fixture-profile'}))
                stack.enter_context(patch.object(models, 'select_snapshot', return_value={}))
                connection = MagicMock()
                connection.execute.return_value.lastrowid = 1
                connection.__enter__.return_value = connection
                stack.enter_context(patch.object(db, 'connect', return_value=connection))
                if stage == 'concurrency_patch':
                    patch_type = type(patch.object(config, 'LLM_CONCURRENCY'))
                    original = patch_type.start
                    def fail_start(item):
                        if item.attribute == 'LLM_CONCURRENCY' and item.getter() is config:
                            raise SetupFailure('concurrency patch')
                        return original(item)
                    stack.enter_context(patch.object(patch_type, 'start', fail_start))
                self.run_failed(generation.Supply, after_setup=stage == 'after_setup')
                self.assert_removed(roots)


if __name__ == '__main__':
    unittest.main()
