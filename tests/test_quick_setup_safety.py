"""Quick setup promotion and concurrent changes, using only fake Drive/model transport."""
import json
import threading
import unittest
from unittest.mock import patch

import test_cloud
from novel_blind_eval import db, llm, models, model_transport


class QuickSetupSafety(unittest.TestCase):
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def setUp(self):
        test_cloud.CloudTest.setUp(self)
        self.attach()
        self.enterContext(patch.object(models, 'start_discovery'))
        self.enterContext(patch.object(model_transport, 'discover', return_value=['good', 'candidate']))
        self.chat = self.enterContext(patch.object(llm, 'chat', return_value='OK'))

    def setup_model(self, model='good', **data):
        return models.quick_setup(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic-key', model=model, **data))

    def routes(self):
        with db.read() as c:
            return json.loads(db.get_meta(c, 'model_routing') or '{}')

    def test_failed_test_preserves_working_routes_during_and_after_call(self):
        good = self.setup_model()
        self.assertTrue(good['ok'])
        original = self.routes()
        def fail(*args, **kwargs):
            self.assertEqual(self.routes(), original)
            self.assertEqual(models.default_snapshot()['profile_id'], good['profile_id'])
            raise llm.LLMError('synthetic unavailable')
        self.chat.side_effect = fail
        failed = self.setup_model('candidate')
        self.assertFalse(failed['ok'])
        self.assertEqual(self.routes(), original)
        self.assertNotIn('routing', [step['step'] for step in failed['steps']])

    def test_failed_first_setup_does_not_activate_registry_or_default(self):
        with db.read() as c:
            before = models._routing_test_state(c)
        def fail(*args, **kwargs):
            with db.read() as c:
                self.assertEqual(models._routing_test_state(c), before)
            self.assertIsNone(models.default_snapshot())
            raise llm.LLMError('synthetic first failure')
        self.chat.side_effect = fail
        self.assertFalse(self.setup_model()['ok'])
        with db.read() as c:
            self.assertEqual(models._routing_test_state(c), before)
        self.assertIsNone(models.default_snapshot())

    def test_two_stage_and_repeat_reuse_group_profile_parameters_and_revision(self):
        first = models.quick_setup(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic-key'))
        self.assertTrue(first['needs_model'])
        self.chat.assert_not_called()
        # Also support older clients that resend the same key on the second request.
        good = self.setup_model(group_id=first['group_id'])
        with db.write(), db.connect() as c:
            models.bind(c, dict(name='existing custom name', parameters={'temperature': .25, 'max_tokens': 4096, 'stream': False}), good['profile_id'])
            before = models.profile(c, good['profile_id'])
            group_before = models.group(c, first['group_id'])
            # A newer optional profile with the same model must not replace the active custom profile.
            models.bind(c, dict(group_id=first['group_id'], model='good', parameters={'temperature': 1.5}))
        def inspect(*args, **kwargs):
            snap = models._routing.snapshot
            self.assertEqual(snap['parameters']['temperature'], .25)
            self.assertEqual(kwargs['max_tokens'], 4096)
            return 'OK'
        self.chat.side_effect = inspect
        again = models.quick_setup(dict(group_id=first['group_id'], model='good'))
        self.assertTrue(again['ok'], again)
        self.assertEqual((again['group_id'], again['profile_id']), (first['group_id'], good['profile_id']))
        with db.read() as c:
            after = models.profile(c, good['profile_id'])
            for key in ('name', 'revision', 'snapshot', 'enabled'):
                self.assertEqual(after[key], before[key])
            self.assertEqual(models.group(c, first['group_id'])['revision'], group_before['revision'])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_groups').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_profiles').fetchone()[0], 2)
        self.assertNotIn(b'synthetic-key', self.remote.data)

    def test_reuse_does_not_reenable_disabled_profile(self):
        good = self.setup_model()
        with db.write(), db.connect() as c:
            models.bind(c, {'enabled': False}, good['profile_id'])
        self.chat.reset_mock()
        out = models.quick_setup(dict(group_id=good['group_id'], model='good'))
        self.assertFalse(out['ok'])
        self.chat.assert_not_called()
        with db.read() as c:
            self.assertFalse(models.profile(c, good['profile_id'])['enabled'])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_profiles').fetchone()[0], 1)

    def test_failed_changed_key_is_staged_without_breaking_existing_group(self):
        good = self.setup_model()
        before = self.routes()
        with db.read() as c:
            old_group = models.group(c, good['group_id'])
        self.chat.side_effect = llm.LLMError('synthetic bad credentials')
        out = models.quick_setup(dict(group_id=good['group_id'], api_key='new-synthetic-key', model='good'))
        self.assertFalse(out['ok'])
        self.assertNotEqual(out['group_id'], good['group_id'])
        self.assertEqual(self.routes(), before)
        with db.read() as c:
            self.assertEqual(models.group(c, good['group_id']), old_group)
        self.assertEqual(models.resolve()['key'], 'synthetic-key')

    def test_new_endpoint_requires_key_and_does_not_send_saved_secret(self):
        good = self.setup_model()
        self.chat.reset_mock()
        with patch.object(model_transport, 'discover') as discover:
            out = models.quick_setup(dict(group_id=good['group_id'], base_url='https://other.invalid', model='good'))
        self.assertFalse(out['ok'])
        discover.assert_not_called()
        self.chat.assert_not_called()
        self.assertEqual(models.resolve()['key'], 'synthetic-key')

    def test_route_change_while_test_waits_is_not_overwritten(self):
        good = self.setup_model()
        entered, release = threading.Event(), threading.Event()
        results = []
        def wait(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return 'OK'
        self.chat.side_effect = wait
        thread = threading.Thread(target=lambda: results.append(self.setup_model('candidate')))
        try:
            thread.start()
            self.assertTrue(entered.wait(3))
            # A different thread can read/write while the HTTP probe is waiting.
            with db.write(), db.connect() as c:
                models.routing(c, {'generation': '', 'analysis': good['profile_id']})
            newer = self.routes()
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]['ok'], results)
        self.assertEqual(self.routes(), newer)
        self.assertEqual(results[0]['steps'][-1]['step'], 'routing')

    def test_route_changed_and_restored_is_detected(self):
        good = self.setup_model()
        original = self.routes()
        def edit(*args, **kwargs):
            with db.write(), db.connect() as c:
                models.routing(c, {'generation': ''})
                models.routing(c, {'generation': good['profile_id']})
            return 'OK'
        self.chat.side_effect = edit
        out = self.setup_model('candidate')
        self.assertFalse(out['ok'])
        self.assertEqual(self.routes(), original)

    def test_concurrent_profile_group_or_catalog_edits_reject_test_result(self):
        good = self.setup_model()
        original = self.routes()
        for change in ('parameters', 'key', 'disable_profile', 'delete_profile', 'disable_group', 'delete_group', 'catalog'):
            with self.subTest(change=change):
                def edit(*args, **kwargs):
                    snap = models._routing.snapshot
                    with db.write(), db.connect() as c:
                        if change == 'parameters':
                            models.bind(c, {'parameters': {'temperature': .4}}, snap['profile_id'])
                        elif change in ('disable_profile', 'delete_profile'):
                            c.execute("UPDATE model_profiles SET enabled=0,deleted_at=? WHERE id=?", ('deleted' if change == 'delete_profile' else '', snap['profile_id']))
                        elif change in ('disable_group', 'delete_group'):
                            c.execute("UPDATE model_groups SET enabled=0,deleted_at=? WHERE id=?", ('deleted' if change == 'delete_group' else '', snap['group_id']))
                        elif change == 'catalog':
                            c.execute("UPDATE model_groups SET catalog='[]' WHERE id=?", (snap['group_id'],))
                    if change == 'key':
                        models.save_group({'api_key': 'changed-key'}, snap['group_id'])
                        models.discover(snap['group_id'])
                    return 'OK'
                self.chat.side_effect = edit
                out = self.setup_model('candidate')
                self.assertFalse(out['ok'], out)
                self.assertEqual(self.routes(), original)
                with db.read() as c:
                    row = c.execute('SELECT tested_at FROM model_profiles WHERE id=?', (out['profile_id'],)).fetchone()
                    self.assertIsNone(row['tested_at'], 'A changed profile must not receive a stale test success')

    def test_changes_after_test_before_promotion_are_rechecked(self):
        good = self.setup_model()
        original = self.routes()
        actual = models.test_profile
        def test_then_change(pid, **kwargs):
            result = actual(pid, **kwargs)
            self.assertTrue(result['ok'])
            with db.write(), db.connect() as c:
                models.bind(c, {'parameters': {'temperature': .3}}, pid)
            return result
        with patch.object(models, 'test_profile', side_effect=test_then_change):
            out = self.setup_model('candidate')
        self.assertFalse(out['ok'])
        self.assertEqual(self.routes(), original)

    def test_group_change_during_discovery_stops_before_model_test(self):
        good = self.setup_model()
        original = self.routes()
        self.chat.reset_mock()
        def directory(*args):
            models.save_group({'api_key': 'concurrent-key'}, good['group_id'])
            return ['good', 'candidate']
        with patch.object(model_transport, 'discover', side_effect=directory):
            out = models.quick_setup(dict(group_id=good['group_id'], model='candidate'))
        self.assertFalse(out['ok'])
        self.assertEqual(self.routes(), original)
        self.chat.assert_not_called()

    def test_reused_anthropic_group_keeps_protocol_when_omitted(self):
        good = self.setup_model(protocol='anthropic')
        out = models.quick_setup(dict(group_id=good['group_id'], model='good'))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['profile_id'], good['profile_id'])
        self.assertEqual(models.default_snapshot()['protocol'], 'anthropic')

    def test_two_concurrent_setups_reuse_one_profile_and_only_one_promotes(self):
        first = models.quick_setup(dict(base_url='https://synthetic.invalid/v1', api_key='synthetic-key'))
        rendezvous = threading.Barrier(2)
        results, errors = [], []
        def wait(*args, **kwargs):
            rendezvous.wait(timeout=5)
            return 'OK'
        def configure():
            try:
                results.append(models.quick_setup(dict(group_id=first['group_id'], model='candidate')))
            except Exception as exc:
                errors.append(exc)
        self.chat.side_effect = wait
        threads = [threading.Thread(target=configure) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(8)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(result['ok'] for result in results), 1)
        self.assertEqual(len({result['profile_id'] for result in results}), 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_profiles').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM model_groups').fetchone()[0], 1)


class QuickSetupHttp(unittest.TestCase):
    def test_real_two_stage_http_then_failed_replacement(self):
        from test_auth_integration_regression import AuthIntegrationRegression
        fixture = AuthIntegrationRegression()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        path = '/api/admin/setup/quick'
        with patch.object(models, 'start_discovery'), patch.object(model_transport, 'discover', return_value=['good', 'candidate']), \
                patch.object(llm, 'chat', return_value='OK') as chat:
            code, first = fixture.primary.call('POST', path, dict(base_url='https://synthetic.invalid/v1', api_key='synthetic-key'))
            self.assertEqual(code, 200, first)
            self.assertTrue(first['needs_model'])
            chat.assert_not_called()
            code, good = fixture.primary.call('POST', path, dict(group_id=first['group_id'], model='good', protocol='openai'))
            self.assertEqual(code, 200, good)
            self.assertTrue(good['ok'], good)
            self.assertEqual(good['group_id'], first['group_id'])
            chat.side_effect = llm.LLMError('synthetic unavailable')
            code, failed = fixture.primary.call('POST', path, dict(group_id=first['group_id'], model='candidate'))
            self.assertEqual(code, 200, failed)
            self.assertFalse(failed['ok'])
            self.assertEqual(models.default_snapshot()['profile_id'], good['profile_id'])
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM model_groups').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
