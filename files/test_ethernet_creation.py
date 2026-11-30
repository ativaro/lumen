import unittest
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtWidgets import QApplication, QDialogButtonBox, QWidget

from lumen_i18n import tr
from settings_network_profiles import NetworkProfiles


class EthernetCreationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.page = NetworkProfiles(self.parent)
        self.addCleanup(self.parent.close)
        actions = self.page.add_profile.menu().actions()
        next(action for action in actions if action.text() == tr('Ethernet-Profil erstellen …')).trigger()
        self.dialog = self.page.editor
        self.save = self.dialog.buttons.button(QDialogButtonBox.Save)

    def test_cancel_and_invalid_names_never_write(self):
        with patch.object(self.dialog.worker, 'run') as write:
            for invalid in ('', '   ', 'Office\x01'):
                self.dialog.entry.setText(invalid)
                self.assertFalse(self.save.isEnabled())
                self.dialog.save()
            self.dialog.entry.setText('Office')
            self.assertTrue(self.save.isEnabled())
            self.dialog.reject()
            self.assertIsNone(self.page.editor)
            write.assert_not_called()

    def test_uncertain_save_recovers_own_profile_by_uuid(self):
        name = 'Büro: West'
        self.dialog.entry.setText(name)
        uuid = self.dialog.profile_id
        row = dict(id=uuid, name=name, type='802-3-ethernet', active=False, auto=False, readonly=False)
        other = dict(row, id=str(uuid4()))
        with patch.object(self.page.worker, 'run') as refresh, patch.object(self.dialog.worker, 'run') as write:
            self.save.click()
            self.dialog.save()
            self.dialog.reject()
            write.assert_called_once()
            self.assertEqual(write.call_args.args[0], ['--create-ethernet', uuid])
            self.assertEqual(write.call_args.kwargs['payload'], {'name': name})
            self.assertFalse(self.dialog.entry.isEnabled())
            write.call_args.args[1]({'error': 'timeout'})
            self.assertEqual(write.call_args.args[0], ['--list'])
            write.call_args.args[1]({'profiles': [other]})
            self.assertIs(self.page.editor, self.dialog)
            self.assertTrue(self.save.isEnabled())
            self.save.click()
            self.assertEqual(write.call_args.args[0], ['--create-ethernet', uuid])
            write.call_args.args[1]({})
            write.call_args.args[1]({'profiles': [other, row]})
            self.assertIsNone(self.page.editor)
            self.assertEqual(refresh.call_args.args[0], ['--list'])
            refresh.call_args.args[1]({'profiles': [other, row]})
            self.assertEqual(self.page.current()['id'], uuid)
            self.assertFalse(self.page.connect_button.isHidden())

    def test_rejected_save_keeps_name_editable(self):
        self.dialog.entry.setText('Office')
        with patch.object(self.dialog.worker, 'run') as write:
            self.save.click()
            write.call_args.args[1]({'error': 'denied'})
            self.assertIs(self.page.editor, self.dialog)
            self.assertTrue(self.dialog.entry.isEnabled())
            self.assertEqual(self.dialog.entry.text(), 'Office')
            self.assertIn(tr('Du hast keine Berechtigung, dieses Profil zu speichern.'), self.dialog.status.text())
