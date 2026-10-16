import threading
import time
import unittest
from unittest.mock import patch

import test_human_ai as fixture
from novel_blind_eval import auth, config, db, llm, models, human_ai_tasks as tasks, blind_protocol as blind


class RemoteGuardTest(unittest.TestCase):
    setUp = fixture.HumanAITest.setUp
    storage = fixture.HumanAICloudTest.storage
    reader = fixture.HumanAITest.reader

    def test_revoked_remote_source_while_waiting_slot_blocks_send_and_keeps_ledger(self):
        tid = tasks.request(self.client.pid, blind.snapshot(fixture.ENDPOINT))['task']['id']
        with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, '_legacy_chat') as wire:
            with models.slot():
                thread = threading.Thread(target=tasks.process, args=(tid,)); thread.start()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with db.read() as c:
                        if c.execute('SELECT 1 FROM blind_calls').fetchone():
                            break
                    time.sleep(.01)
                else:
                    self.fail('no durable reservation before slot wait')
                self.fixture.remote.files[self.source_file['id']]['appProperties']['visibility'] = 'private'
                thread.join(5)
            thread.join(5)
            self.assertFalse(thread.is_alive())
            wire.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 1)
            self.assertFalse(c.execute('SELECT 1 FROM blind_outputs').fetchone())
        self.assertFalse(config.DB_PATH.exists())

    def test_metadata_read_does_not_hold_db_lock_and_cancellation_blocks_send(self):
        tid = tasks.request(self.client.pid, blind.snapshot(fixture.ENDPOINT))['task']['id']
        # Source preparation is itself outside the DB connection.
        case = blind.select_case(self.client.pid, 'pool:' + tid, blind.snapshot(fixture.ENDPOINT))
        with db.connect() as c:
            c.execute("UPDATE human_ai_tasks SET case_id=? WHERE id=?", (case['id'], tid))
        entered, release = threading.Event(), threading.Event()
        original = self.fixture.store.client.file_info
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return original(*args, **kwargs)
        with patch.object(self.fixture.store.client, 'file_info', side_effect=slow), patch.object(llm, '_legacy_chat') as wire:
            thread = threading.Thread(target=tasks.process, args=(tid,)); thread.start()
            cancellation = None
            cancellation_errors = []
            def cancel_as_admin():
                try:
                    tasks.control('', tid, 'cancel', admin=True)
                except Exception as exc:
                    cancellation_errors.append(exc)
            try:
                self.assertTrue(entered.wait(5))
                # A request owner cannot maintain shared stock. The privileged
                # service operation must still finish while remote I/O waits.
                with self.assertRaises(auth.AuthError) as denied:
                    tasks.control(self.client.pid, tid, 'cancel')
                self.assertEqual(denied.exception.status, 403)
                cancellation = threading.Thread(target=cancel_as_admin)
                cancellation.start(); cancellation.join(2)
                self.assertFalse(cancellation.is_alive(), 'cancellation waited for remote metadata under a DB lock')
                self.assertEqual(cancellation_errors, [])
                with db.read() as c:
                    self.assertEqual(tasks.get(c, self.client.pid, tid)['status'], 'cancelled')
            finally:
                release.set(); thread.join(5)
                if cancellation:
                    cancellation.join(5)
            self.assertFalse(thread.is_alive())
            wire.assert_not_called()
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 0)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_outputs').fetchone()[0], 0)
