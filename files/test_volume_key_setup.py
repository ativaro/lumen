import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

import lumen_desktop_setup as setup


class ShortcutLauncherTest(unittest.TestCase):
    def test_unusable_launcher_keeps_existing_shortcut_and_creates_no_receipt(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            entry = folder/'lumen-display-switch.desktop'
            entry.write_text('[Desktop Entry]\nType=Application\n')
            entry.chmod(0o644)
            with patch('PySide6.QtCore.QStandardPaths.locate', return_value=str(entry)), \
                 patch.object(setup, 'launch_shortcuts', return_value={'keys': [0x10000050]}) as native:
                with self.assertRaises(ValueError):
                    setup.configure_key_route('display-switch', folder)
                native.assert_called_once_with('--plan-display-switch')
                self.assertFalse((folder/'display-switch.json').exists())

    def test_unassigned_shortcut_needs_no_launcher(self):
        with patch.object(setup, 'launch_shortcuts', return_value={'keys': []}) as native, \
             patch('PySide6.QtCore.QStandardPaths.locate') as locate:
            self.assertIsNone(setup.configure_key_route('settings'))
            native.assert_called_once_with('--plan-settings')
            locate.assert_not_called()

    def test_clipboard_manager_started_during_handoff_leaves_no_receipt(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            entry = folder/'lumen-clipboard.desktop'
            entry.touch(mode=0o755)
            plan = {'keys': [0x10000056], 'owner': ':1.42'}
            with patch('PySide6.QtCore.QStandardPaths.locate', return_value=str(entry)), \
                 patch('lumen_launch.executable') as launcher, \
                 patch.object(setup, 'launch_shortcuts', side_effect=[plan, {'moved': [], 'deferred': 'external-clipboard'}]):
                self.assertIsNone(setup.configure_key_route('clipboard', folder))
                launcher.assert_called_once_with('lumen-clipboard')
                self.assertFalse((folder/'clipboard.json').exists())


class VolumeKeySetup(unittest.TestCase):
    def setUp(self):
        routes = patch.object(setup, 'volume_routes', return_value=['volume-up', 'volume-down'])
        routes.start()
        self.addCleanup(routes.stop)

    def test_second_failure_returns_only_the_key_moved_by_this_call(self):
        receipt = Path('backup/volume-up.json')
        with patch.object(setup, 'configure_key_route', side_effect=[receipt, RuntimeError('changed')]), \
             patch.object(setup, 'restore_key_route') as restore:
            with self.assertRaises(RuntimeError):
                setup.configure_volume_shortcuts()
            restore.assert_called_once_with('volume-up', receipt)

    def test_preexisting_assignment_creates_no_receipt(self):
        receipt = Path('backup/volume-down.json')
        with patch.object(setup, 'configure_key_route', side_effect=[None, receipt]) as configure:
            self.assertEqual(setup.configure_volume_shortcuts(receipt.parent), [receipt])
            self.assertEqual(configure.call_args_list, [
                call('volume-up', receipt.parent), call('volume-down', receipt.parent),
            ])


if __name__ == '__main__':
    unittest.main()
