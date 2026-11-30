import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from lumen_i18n import tr
from settings_ethernet import EthernetConnection


PROFILE = {'id': 'c18d45e1-c9bb-4ebf-9516-4b4c30ea6d37', 'name': 'Studio <Team>'}
OLD = '21f92e52-44b3-48f1-8f41-5a30e8fda729'


def adapter(device, active='', name=''):
    return {'id': device, 'name': device, 'active_id': active, 'active_name': name}


class EthernetConnectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.run = self.enterContext(patch('settings_process.SettingsProcess.run'))
        self.dialog = EthernetConnection(PROFILE, self.parent)
        self.dialog.open()
        self.assertEqual(self.run.call_args.args[0], ['--ethernet-devices', PROFILE['id']])

    def reply(self, value):
        self.run.call_args.args[1](value)

    def test_cancel_while_loading_does_not_activate(self):
        self.assertFalse(self.dialog.action.isEnabled())
        with patch.object(self.dialog.worker, 'cancel') as cancel:
            self.dialog.reject()
            cancel.assert_called_once_with()
        self.assertFalse(self.dialog.isVisible())
        self.assertEqual(self.run.call_count, 1)

    def test_multiple_adapters_require_selection_then_confirm_exact_replacement(self):
        d = self.dialog
        self.reply({'devices': [adapter('enp1s0'), adapter('enp2s0', OLD, '<Office>')]})
        self.assertEqual(d.adapters.currentIndex(), -1)
        self.assertFalse(d.action.isEnabled())
        d.submit()
        self.assertEqual(self.run.call_count, 1)
        d.adapters.setCurrentIndex(1)
        self.assertIn('<Office>', d.status.text())
        self.assertIn('enp2s0', d.status.text())
        self.assertEqual(d.status.textFormat(), Qt.PlainText)
        d.action.click()
        self.assertEqual(self.run.call_args.args[0], ['--connect-ethernet', PROFILE['id'], 'enp2s0', OLD])
        d.reject()
        d.submit()
        self.assertEqual(self.run.call_count, 2)
        self.assertTrue(d.isVisible())
        self.reply({'connected': PROFILE['id']})
        self.assertEqual(d.result(), QDialog.Accepted)

    def test_changed_or_removed_adapter_requires_a_fresh_confirmation(self):
        d = self.dialog
        self.reply({'devices': [adapter('enp1s0')]})
        d.action.click()
        self.assertEqual(self.run.call_args.args[0], ['--connect-ethernet', PROFILE['id'], 'enp1s0', ''])
        self.reply({'error': 'changed', 'details': '<private>'})
        self.assertNotIn('private', d.status.text())
        self.assertEqual(d.action.text(), tr('Aktualisieren'))
        d.action.click()
        self.assertEqual(self.run.call_args.args[0], ['--ethernet-devices', PROFILE['id']])
        self.reply({'devices': [adapter('enp2s0', OLD, 'Backup')]})
        self.assertIn('Backup', d.status.text())
        self.assertEqual(self.run.call_count, 3)
        d.action.click()
        self.assertEqual(self.run.call_args.args[0], ['--connect-ethernet', PROFILE['id'], 'enp2s0', OLD])
        self.reply({'error': 'denied'})
        self.assertIn(tr('Du hast keine Berechtigung, diese Verbindung zu aktivieren.'), d.status.text())
        self.assertTrue(d.cancel.isEnabled())

    def test_lost_confirmation_rechecks_only_the_attempted_adapter(self):
        d = self.dialog
        self.reply({'devices': [adapter('enp1s0')]})
        d.action.click()
        self.reply({})
        d.action.click()
        self.reply({'devices': [adapter('enp2s0', PROFILE['id'], PROFILE['name']), adapter('enp1s0')]})
        self.assertTrue(d.isVisible())
        d.adapters.setCurrentIndex(1)
        d.action.click()
        self.reply({'error': 'timeout'})
        d.action.click()
        self.reply({'devices': [adapter('enp1s0', PROFILE['id'], PROFILE['name'])]})
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual([c.args[0][0] for c in self.run.call_args_list],
                         ['--ethernet-devices', '--connect-ethernet', '--ethernet-devices',
                          '--connect-ethernet', '--ethernet-devices'])

    def test_empty_incomplete_or_already_active_devices_do_not_connect(self):
        d = self.dialog
        self.reply({'devices': [{'id': 'enp1s0', 'name': 'missing active state'}]})
        self.assertFalse(d.adapters.isEnabled())
        self.assertEqual(d.action.text(), tr('Aktualisieren'))
        d.action.click()
        self.reply({'error': 'adapter'})
        self.assertEqual(d.status.text(), tr('Der Adapter ist nicht mehr für dieses Profil verfügbar.'))
        d.action.click()
        self.reply({'devices': [adapter('enp1s0', PROFILE['id'], PROFILE['name'])]})
        self.assertFalse(d.action.isEnabled())
        self.assertTrue(d.cancel.isEnabled())
        self.assertTrue(d.isVisible())

    def test_wrapped_replacement_text_is_fully_visible_in_a_narrow_dialog(self):
        d = self.dialog
        d.resize(248, d.sizeHint().height())
        self.reply({'devices': [adapter('enp1s0'), adapter('enp2s0', OLD, 'Büro Netzwerk Erdgeschoss')]})
        d.adapters.setCurrentIndex(1)
        self.app.processEvents()
        self.assertGreater(d.status.heightForWidth(d.status.width()), d.fontMetrics().height())
        self.assertGreaterEqual(d.status.height(), d.status.heightForWidth(d.status.width()))
