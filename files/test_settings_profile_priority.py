import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QDialogButtonBox, QWidget

from settings_network_profiles import ProfileEditor


class ProfilePriorityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.profile = {'id': 'wifi-id', 'name': 'Home', 'type': 'wifi', 'auto': True, 'priority': -3}

    def test_disabling_auto_preserves_dormant_priority(self):
        editor = ProfileEditor(self.profile, self.parent)
        editor.priority.setValue(10)
        editor.auto.setChecked(False)
        self.assertFalse(editor.priority.isEnabled())
        self.assertEqual(editor.changes(), {'auto': False})
        editor.auto.setChecked(True)
        self.assertEqual(editor.changes(), {'priority': 10})
        with patch.object(editor.worker, 'run') as run:
            editor.save()
        args, reply = run.call_args.args
        self.assertEqual(args, ['--save', 'wifi-id', 'Home', 'Home', 'yes', 'yes', '-3', '10'])
        reply({'error': 'changed'})
        self.assertFalse(editor.priority.isEnabled())
        self.assertFalse(editor.buttons.button(QDialogButtonBox.Save).isEnabled())

    def test_old_helper_and_vpn_keep_the_existing_editor(self):
        legacy = self.profile.copy()
        del legacy['priority']
        for profile in (legacy, dict(self.profile, type='vpn')):
            with self.subTest(profile=profile):
                editor = ProfileEditor(profile, self.parent)
                self.assertIsNone(editor.priority)
                editor.name.setText('Office')
                with patch.object(editor.worker, 'run') as run:
                    editor.save()
                self.assertEqual(run.call_args.args[0], ['--save', 'wifi-id', 'Home', 'Office', 'yes', 'yes'])
