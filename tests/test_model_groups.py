"""Grouped credentials, catalogues and Drive transactions; all credentials are synthetic."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_cloud
from novel_blind_eval import cloud, config, credentials, db, llm, models, model_transport, schedules, updater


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
        # Isolate the models capability check from the newer account-store
        # rollback guard; this synthetic target already supports identities.
        package = self.root / 'novel_blind_eval'
        package.mkdir()
        (package / 'accounts.py').write_text('HOST_IDENTITY_VERSION = 1', encoding='utf-8')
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

    def removal(self, kind, identifier):
        with db.connect() as c:
            impact = models.deletion_preview(c, kind, identifier)
        return models.remove(kind, identifier, impact['confirmation'])

    def test_delete_group_preserves_history_and_blocks_default_without_fallback(self):
        self.attach(); a = self.group(); b = self.group('B', 'fake-B')
        self.discovered(a); self.discovered(b); sa = self.bind(a); sb = self.bind(b)
        with db.connect() as c:
            ref = models.group(c, a)['secret_ref']
            vid = c.execute("INSERT INTO variants(kind,name,status,model_snapshot) VALUES('prompt','history','approved',?)", (models.encode(sa),)).lastrowid
            impact = models.deletion_preview(c, 'group', a)
        self.assertEqual(impact['schemes'], 1); self.assertEqual(impact['routes'], ['generation', 'analysis', 'improvement'])
        self.removal('group', a)
        self.assertEqual(credentials.model_secret(ref), '')
        self.assertNotIn('fake-A', credentials.path().with_name('model-credentials.json').read_text())
        with db.connect() as c:
            data = models.settings(c)
            self.assertEqual([g['id'] for g in data['groups']], [b])
            self.assertEqual([p['id'] for p in data['profiles']], [sb['profile_id']])
            self.assertEqual(data['routing']['generation'], sa['profile_id'])
            self.assertEqual(json.loads(c.execute('SELECT model_snapshot FROM variants WHERE id=?', (vid,)).fetchone()[0]), sa)
            self.assertTrue(c.execute('SELECT 1 FROM model_profile_versions WHERE profile_id=?', (sa['profile_id'],)).fetchone())
        with self.assertRaisesRegex(ValueError, '移除'): models.default_snapshot()
        with self.assertRaisesRegex(ValueError, '删除'): models.resolve({'model_snapshot': sa})
        self.assertEqual(models.resolve({'model_snapshot': sb})['key'], 'fake-B')
        self.assertTrue(models.remove('group', a, '')['ok'])
        self.attach()
        with db.connect() as c:self.assertEqual(len(models.settings(c)['groups']), 1)

    def test_delete_failure_keeps_credentials_and_active_configuration(self):
        self.attach(); gid=self.group();self.discovered(gid);snap=self.bind(gid)
        self.remote.fail=True
        with self.assertRaises(cloud.Unavailable):self.removal('group',gid)
        self.remote.fail=False;self.attach()
        self.assertEqual(models.resolve({'model_snapshot':snap})['key'],'fake-A')

    def test_cleanup_failure_can_be_retried_after_durable_deletion(self):
        self.attach();gid=self.group();self.discovered(gid);self.bind(gid)
        original=credentials.model_secret
        def unavailable(ref,value=None):
            if value is not None:raise OSError('synthetic private path')
            return original(ref)
        with patch.object(credentials,'model_secret',side_effect=unavailable):
            result=self.removal('group',gid)
            self.assertIn('清理失败',result['warning']);self.assertNotIn('private',result['warning'])
            with db.connect() as c:self.assertEqual(models.settings(c)['pending_cleanup'][0]['id'],gid)
        models.remove('group',gid,'')
        with db.connect() as c:self.assertEqual(models.settings(c)['pending_cleanup'],[])

    def test_delete_preview_rejects_new_binding_and_profile_removal_keeps_group(self):
        self.attach();gid=self.group();self.discovered(gid);snap=self.bind(gid)
        with db.connect() as c:impact=models.deletion_preview(c,'group',gid)
        other=self.bind(gid,'unique')
        with self.assertRaisesRegex(ValueError,'配置已变化'):models.remove('group',gid,impact['confirmation'])
        self.removal('profile',snap['profile_id'])
        self.assertEqual(models.resolve({'model_snapshot':other})['key'],'fake-A')
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError,'移除'):models.bind(c,{'enabled':True},snap['profile_id'])
            self.assertTrue(models.settings(c)['groups'][0]['key_set'])

    def test_deletion_during_discovery_cannot_republish_catalog(self):
        self.attach();gid=self.group()
        def discover(*args):
            self.removal('group',gid)
            return ['stale-model']
        with patch.object(model_transport,'discover',side_effect=discover):self.assertTrue(models.discover(gid)['stale'])
        with db.connect() as c:self.assertEqual(models.settings(c)['groups'],[])

    def test_disabled_group_marks_binding_unavailable(self):
        self.attach();gid=self.group();self.discovered(gid);snap=self.bind(gid)
        with patch.object(models,'start_discovery'):models.save_group({'enabled':False},gid)
        with db.connect() as c:
            profile=models.settings(c)['profiles'][0]
            self.assertTrue(profile['enabled']);self.assertFalse(profile['available']);self.assertIn('停用',profile['unavailable_reason'])

    def test_waiting_call_and_retry_revalidate_removed_group(self):
        self.attach();gid=self.group();self.discovered(gid);snap=self.bind(gid)
        endpoint=models.resolve({'model_snapshot':snap})
        errors=[]
        def generate():
            try:llm.chat([],ep=endpoint)
            except Exception as exc:errors.append(exc)
        thread=threading.Thread(target=generate)
        with patch.object(config,'LLM_CONCURRENCY',1),patch.object(model_transport,'complete') as network:
            try:
                # Retain the production priority/check contract and real queue.
                with models.slot(priority='interactive'):
                    thread.start()
                    deadline=time.monotonic()+4
                    waiting=False
                    while time.monotonic()<deadline:
                        with models._slots:waiting=bool(models._waiting)
                        if waiting:break
                        time.sleep(.01)
                    self.assertTrue(waiting)
                    self.removal('group',gid)
                thread.join(3)
                self.assertFalse(thread.is_alive())
            finally:
                if thread.ident is not None:thread.join(5)
            self.assertEqual(len(errors),1)
            self.assertIsInstance(errors[0],ValueError)
            self.assertIn('删除',str(errors[0]))
            network.assert_not_called()
            self.assertEqual(models._inflight,0)
            self.assertEqual(len(models._waiting),0)
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0],0)
        gid=self.group('retry');self.discovered(gid);snap=self.bind(gid)
        def first_attempt(*args):
            self.removal('group',gid)
            raise model_transport.ModelError('rate limited',retryable=True)
        with patch.object(model_transport,'complete',side_effect=first_attempt) as network,patch.object(llm.time,'sleep'):
            with self.assertRaisesRegex(ValueError,'删除'):llm.chat([],ep=models.resolve({'model_snapshot':snap}))
            self.assertEqual(network.call_count,1)
        gid=self.group('healthy');self.discovered(gid);snap=self.bind(gid)
        with patch.object(model_transport,'complete',return_value=model_transport.Result('healthy','shared',{},'stop')) as network:
            self.assertEqual(llm.chat([],ep=models.resolve({'model_snapshot':snap})),'healthy')
            network.assert_called_once()
        with db.read() as c:
            self.assertEqual([r[0] for r in c.execute('SELECT status FROM site_model_calls ORDER BY rowid')],['failed','succeeded'])


if __name__ == '__main__':
    unittest.main()
