import unittest
from unittest.mock import patch

from novel_blind_eval import arena_governance as compat, generation_control as control


class CompatibilityTest(unittest.TestCase):
    identity = dict(subsystem='long_context', task_id='1', operation_id='1:0:prose')

    def test_only_absent_module_and_absent_interface_allow_legacy(self):
        with patch.object(compat.importlib.util, 'find_spec', return_value=None), patch.object(control, 'request_scope', None, create=True):
            with compat.request_scope(**self.identity):
                pass
        with patch.object(compat.importlib.util, 'find_spec', return_value=object()), patch.object(control, 'request_scope', None, create=True), patch.object(compat.importlib, 'import_module'):
            with self.assertRaisesRegex(control.Paused, '初始化失败'):
                compat.request_scope(**self.identity)

    def test_present_module_import_failure_never_bypasses_governance(self):
        with patch.object(compat.importlib.util, 'find_spec', return_value=object()), patch.object(compat.importlib, 'import_module', side_effect=ImportError('broken install')):
            with self.assertRaisesRegex(control.Paused, '初始化失败'):
                compat.request_scope(**self.identity)

    def test_incomplete_installation_does_not_use_partial_interface(self):
        with patch.object(compat.importlib.util, 'find_spec', return_value=None), patch.object(control, 'request_scope', create=True) as scope:
            with self.assertRaisesRegex(control.Paused, '安装不完整'):
                compat.request_scope(**self.identity)
            scope.assert_not_called()
