import unittest
from unittest.mock import patch
from uuid import UUID

from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QLineEdit, QWidget

from lumen_i18n import tr
from settings_network_profiles import NetworkProfiles, message


class WireGuardImportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.page = NetworkProfiles(self.parent)
        self.addCleanup(self.parent.close)
        self.path = '/local test/office.conf'

    def choose(self, path):
        with patch('settings_network_profiles.choose_local_path', return_value=path) as pick:
            self.page.import_wireguard()
        self.assertIs(pick.call_args.args[0], self.page)
        return self.page.editor

    def test_both_picker_and_confirmation_can_cancel_without_writing(self):
        with patch('settings_process.SettingsProcess.run') as run:
            self.assertIsNone(self.choose(''))
            dialog = self.choose(self.path)
            self.assertEqual(dialog.findChild(QLineEdit).text(), 'office.conf')
            dialog.reject()
            self.assertIsNone(self.page.editor)
            run.assert_not_called()

    def test_import_during_initial_load_waits_for_confirmation_and_selects_new_profile(self):
        with patch.object(self.page.worker, 'run') as list_query:
            self.page.load()
            dialog = self.choose(self.path)
            self.assertFalse(self.page.list.isEnabled())
            profile_id = dialog.profile_id
            self.assertEqual(UUID(profile_id).version, 4)
            with patch.object(dialog.worker, 'run') as write:
                button = dialog.buttons.button(QDialogButtonBox.Save)
                button.click()
                dialog.reject()
                self.assertIs(self.page.editor, dialog)
                self.assertFalse(button.isEnabled())
                dialog.save()
                write.assert_called_once()
                args, callback = write.call_args.args
                self.assertEqual(args, ['--import-wireguard', profile_id])
                self.assertEqual(write.call_args.kwargs['payload'], {'path': self.path})
                callback({'saved': True, 'id': profile_id})
            self.assertIsNone(self.page.editor)
            self.assertEqual(list_query.call_count, 2)
            self.assertEqual(list_query.call_args.args[0], ['--list'])
            refreshed = list_query.call_args.args[1]
            row = {'name': 'office', 'id': profile_id, 'type': 'wireguard',
                   'active': False, 'auto': False, 'readonly': False}
            refreshed({'profiles': [dict(row, name='Existing', id='other'), row]})
            self.assertEqual(self.page.current(), row)
            self.assertEqual(self.page.status.text(), tr('Profil gespeichert.'))

    def test_errors_leave_retry_available_and_ignore_untrusted_detail(self):
        dialog = self.choose(self.path)
        with patch.object(dialog.worker, 'run') as run, patch.object(self.page, 'load') as reload:
            for error in ('invalid-wireguard', 'wireguard-name', 'wireguard-hooks', 'wireguard-dns',
                          'denied', 'unavailable', 'timeout', 'changed'):
                with self.subTest(error=error):
                    dialog.save()
                    reply = {'error': error, 'details': 'synthetic private data'}
                    run.call_args.args[1](reply)
                    if error in ('timeout', 'changed', 'unavailable'):
                        run.call_args.args[1]({'profiles': []})
                    self.assertEqual(dialog.status.text(), message(reply))
                    self.assertNotIn(reply['details'], dialog.status.text())
                    self.assertTrue(dialog.buttons.button(QDialogButtonBox.Save).isEnabled())
                    self.app.processEvents()
                    for label in dialog.findChildren(QLabel):
                        if label.isVisible() and label.wordWrap():
                            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
            dialog.save()
            run.call_args.args[1]({'saved': True, 'id': 'wrong'})
            self.assertIs(self.page.editor, dialog)
            reload.assert_not_called()
            dialog.reject()
            reload.assert_called_once_with()

    def test_uncertain_write_recovers_exact_profile_without_second_import(self):
        for reply in ({'error': 'timeout'}, {'error': 'changed'}, {}):
            with self.subTest(reply=reply):
                dialog = self.choose(self.path)
                profile_id = dialog.profile_id
                with patch.object(dialog.worker, 'run') as run, patch.object(self.page, 'load') as reload:
                    dialog.save()
                    run.call_args.args[1](reply)
                    self.assertFalse(dialog.buttons.isEnabled())
                    self.assertEqual(run.call_args.args[0], ['--list'])
                    dialog.save()
                    dialog.reject()
                    self.assertIs(self.page.editor, dialog)
                    run.call_args.args[1]({'profiles': [{'id': profile_id, 'type': 'wireguard', 'name': 'office'}]})
                    self.assertIsNone(self.page.editor)
                    reload.assert_called_once_with(selected_id=profile_id)
                    self.assertEqual([call.args[0] for call in run.call_args_list],
                                     [['--import-wireguard', profile_id], ['--list']])

    def test_unrelated_profile_or_failed_readback_keeps_original_error(self):
        for different in ({'id': 'another'}, {'type': 'wifi'}, {'type': None}, {'name': 'elsewhere'}, None):
            with self.subTest(different=different):
                dialog = self.choose(self.path)
                with patch.object(dialog.worker, 'run') as run, patch.object(self.page, 'load'):
                    dialog.save()
                    reply = {'error': 'timeout'}
                    run.call_args.args[1](reply)
                    self.assertEqual(run.call_args.args[0], ['--list'])
                    row = {'id': dialog.profile_id, 'type': 'wireguard', 'name': 'office'}
                    if different is None:
                        inventory = {'error': 'unavailable'}
                    else:
                        row.update(different)
                        inventory = {'profiles': [{k: v for k, v in row.items() if v is not None}]}
                    run.call_args.args[1](inventory)
                    self.assertIs(self.page.editor, dialog)
                    self.assertEqual(dialog.status.text(), message(reply))
                    self.assertTrue(dialog.buttons.isEnabled())
                    self.assertEqual(run.call_count, 2)
                    dialog.reject()
