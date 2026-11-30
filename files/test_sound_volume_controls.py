import json
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget

from sound_volume_controls import VolumeControls


class VolumeControlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.calls = []
        with patch('settings_process.SettingsProcess.run', side_effect=lambda *args: self.calls.append(args)):
            self.dialog = VolumeControls(self.parent)

    def test_only_changed_supported_settings_are_submitted(self):
        data = {'values': {'VolumeStep': 5, 'VolumeOsd': True, 'MuteOsd': False}, 'locked': ['VolumeOsd']}
        self.calls[0][1](data)
        self.assertFalse(self.dialog.fields['VolumeOsd'].isEnabled())
        self.assertTrue(self.dialog.fields['AudioFeedback'].isHidden())
        self.dialog.step.setValue(8)
        with patch.object(self.dialog.worker, 'run') as run:
            self.dialog.apply()
        args, reply = run.call_args.args
        self.assertEqual(json.loads(args[1]), {'VolumeStep': [5, 8]})
        reply({'error': 'changed'})
        self.assertFalse(self.dialog.reload.isHidden())
        self.assertFalse(self.dialog.save.isEnabled())

    def test_no_backend_has_a_retry_and_no_editable_defaults(self):
        self.calls[0][1]({'error': 'unavailable'})
        self.assertFalse(self.dialog.save.isEnabled())
        self.assertFalse(self.dialog.reload.isHidden())
        self.assertTrue(all(widget.isHidden() for widget in self.dialog.fields.values()))
