"""Grouped credentials, catalogues and Drive transactions; all credentials are synthetic."""
import json
import threading
import unittest
from unittest.mock import patch

import test_cloud
from novel_blind_eval import cloud, credentials, db, llm, models, model_transport, schedules, updater


class Groups(unittest.TestCase):
    setUp = test_cloud.CloudTest.setUp
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def group(self, name='A', key='fake-A'):
        with patch.object(models, 'start_discovery'):
            return models.save_group(dict(name=name, api_key=key))['id']

    def discovered(self, gid, names=('shared', 'unique')):
        with patch.object(model_transport, 'discover', return_value=list(names)):
            return models.discover(gid)

    def bind(self, gid, name='shared'):
        with db.connect() as c:
            p = models.bind(c, dict(group_id=gid, model=name))
            return models.select_snapshot(c, p['id'])

    def test_separate_keys_same_model_and_catalog_only_binding(self):
        self.attach()
        a, b = self.group(), self.group('B', 'fake-B')
        self.discovered(a); self.discovered(b, ['shared'])
        sa, sb = self.bind(a), self.bind(b)
        self.assertEqual(models.resolve({'model_snapshot':sa})['key'], 'fake-A')
        self.assertEqual(models.resolve({'model_snapshot':sb})['key'], 'fake-B')
        with db.connect() as c:
            with self.assertRaises(ValueError):
                models.bind(c, dict(group_id=b, model='not-discovered'))
            safe = json.dumps(models.settings(c))
        self.assertNotIn('fake-A', safe)
        self.assertNotIn(b'fake-A', self.remote.data)
        self.assertFalse(self.root.joinpath('never-created').exists())

    def test_rotation_invalidation_and_same_scheme_after_success(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        with patch.object(models, 'start_discovery'):
            models.save_group({'api_key':'fake-new'}, gid)
        with self.assertRaisesRegex(ValueError, '重新获取'):
            models.resolve({'model_snapshot':snap})
        self.discovered(gid)
        self.assertEqual(models.resolve({'model_snapshot':snap})['key'], 'fake-new')
        with db.connect() as c:
            self.assertEqual(models.bind(c, {'enabled':True}, snap['profile_id'])['revision'], 1)

    def test_failed_cloud_rotation_preserves_old_credential(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        self.remote.fail = True
        with patch.object(models, 'start_discovery'), self.assertRaises(cloud.Unavailable):
            models.save_group({'api_key':'fake-new'}, gid)
        self.remote.fail = False; self.attach()
        self.assertEqual(models.resolve({'model_snapshot':snap})['key'], 'fake-A')

    def test_disabling_binding_pauses_existing_snapshot(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        with db.connect() as c:
            models.bind(c, {'enabled':False}, snap['profile_id'])
        with self.assertRaisesRegex(ValueError, '停用'):
            models.resolve({'model_snapshot':snap})
        with db.connect() as c:
            models.bind(c, {'enabled':True}, snap['profile_id'])
        self.assertEqual(models.resolve({'model_snapshot':snap})['key'], 'fake-A')

    def test_address_change_never_sends_old_key_and_old_binding_pauses(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        with patch.object(models, 'start_discovery'):
            result = models.save_group({'base_url':'https://elsewhere.invalid/proxy/v1'}, gid)
        self.assertFalse(result['key_set'])
        with patch.object(model_transport, 'discover') as network:
            models.discover(gid)
            network.assert_not_called()
        with self.assertRaises(ValueError):
            models.resolve({'model_snapshot':snap})

    def test_failure_keeps_catalog_but_successful_removal_blocks_model(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        with patch.object(model_transport, 'discover', side_effect=ValueError('network failed')):
            status = models.discover(gid)
        self.assertEqual(status['catalog'], ['shared','unique'])
        models.resolve({'model_snapshot':snap})
        self.discovered(gid, ['unique'])
        with self.assertRaisesRegex(ValueError, '不在'):
            models.resolve({'model_snapshot':snap})

    def test_stale_discovery_cannot_replace_new_key_catalog(self):
        self.attach(); gid = self.group(); entered, release = threading.Event(), threading.Event()
        def directory(*args):
            entered.set(); release.wait(3); return ['old-only']
        with patch.object(model_transport, 'discover', side_effect=directory):
            t = threading.Thread(target=models.discover, args=(gid,)); t.start()
            self.assertTrue(entered.wait(1))
            with patch.object(models, 'start_discovery'):
                models.save_group({'api_key':'fake-new'}, gid)
            release.set(); t.join(3)
        self.discovered(gid, ['new-only'])
        with db.connect() as c:
            self.assertEqual(models.settings(c)['groups'][0]['catalog'], ['new-only'])

    def test_migration_is_repeatable_and_old_code_needs_recovery_point(self):
        self.attach()
        with db.connect() as c:
            models.migrate(c)
            n = c.execute('SELECT COUNT(*) FROM model_profiles').fetchone()[0]
            models.migrate(c)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_profiles').fetchone()[0], n)
            db.set_meta(c, 'requires_models_v2', '1')
        with self.assertRaisesRegex(ValueError, '恢复点'):
            updater.require_compatible(self.root)

    def test_idle_window_does_not_rewrite_cloud(self):
        self.attach(); gid = self.group(); self.discovered(gid); snap = self.bind(gid)
        with db.connect() as c:
            vid = c.execute("INSERT INTO variants(kind,name,status,model_snapshot) VALUES('prompt','one','approved',?)",(models.encode(snap),)).lastrowid
            c.execute("UPDATE premises SET active=0")
            wid = schedules.run_once(c, dict(variant_ids=[vid]))['run_id']
        schedules.run_window(wid)
        version = self.remote.version
        schedules.run_window(wid)
        self.assertEqual(self.remote.version, version)


if __name__ == '__main__':
    unittest.main()
