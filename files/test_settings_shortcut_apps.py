import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QKeySequenceEdit, QLabel, QWidget

from lumen_i18n import tr
from settings_shortcuts import GlobalShortcuts, ShortcutEditor, problem


class ShortcutApplicationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.page = GlobalShortcuts(self.parent)
        self.calls = []

        def request(worker, args, callback, *, payload=None):
            self.calls.append((args[0], payload, callback))

        def capture(editor, sequence, focus=False):
            field = QKeySequenceEdit(QKeySequence(*sequence), editor)
            editor.captures.append(field)
            editor.rows.addWidget(field)
            field.keySequenceChanged.connect(editor.controls)

        self.enterContext(patch('settings_process.SettingsProcess.run', request))
        self.enterContext(patch.object(ShortcutEditor, 'append', capture))
        self.owner = ':1.12'
        self.apps = [{'id': id, 'name': 'Writer', 'icon': 'accessories-text-editor'}
                     for id in ('first.desktop', 'second.desktop')]
        self.page.receive({'owner': self.owner, 'rows': []}, '')

    def picker(self):
        self.page.add_application.click()
        command, _, loaded = self.calls[-1]
        self.assertEqual(command, '--applications')
        loaded({'owner': self.owner, 'apps': self.apps})
        return self.page.editor

    def select(self, picker, id):
        picker.search.setText(id)
        self.assertEqual(picker.list.count(), 1)
        picker.buttons.button(QDialogButtonBox.Ok).click()
        return self.page.editor

    def test_find_duplicates_and_cancel_at_either_step_without_writing(self):
        picker = self.picker()
        self.assertEqual([picker.list.item(i).text() for i in range(2)],
                         ['Writer · first.desktop', 'Writer · second.desktop'])
        picker.search.setText('missing')
        self.assertFalse(picker.buttons.button(QDialogButtonBox.Ok).isEnabled())
        picker.reject()
        self.assertIsNone(self.page.editor)
        editor = self.select(self.picker(), 'second.desktop')
        self.assertFalse(editor.save_button.isEnabled())
        editor.reject()
        self.assertEqual([call[0] for call in self.calls], ['--applications', '--applications', '--list'])

    def test_enter_opens_one_editor_and_preserves_application_identity(self):
        picker = self.picker()
        picker.search.setText('first.desktop')
        with patch.object(self.page, 'edit_row', wraps=self.page.edit_row) as edit_row:
            QTest.keyClick(picker.search, Qt.Key_Return)
            picker.accept()
            edit_row.assert_called_once()
        editor = self.page.editor
        titles = [label.text() for label in editor.findChildren(QLabel)]
        self.assertEqual(titles.count('Writer'), 1)
        self.assertIn('first.desktop', titles)
        editor.reject()

    def test_conflict_then_one_new_binding_with_exact_selected_id(self):
        self.parent.show()
        self.parent.activateWindow()
        self.app.processEvents()
        self.calls[-1][2]({'owner': self.owner, 'rows': []})
        self.page.search.setText('Writer')
        editor = self.select(self.picker(), 'first.desktop')
        editor.captures[0].setKeySequence(QKeySequence('Ctrl+Alt+1'))
        editor.save_button.click()
        command, payload, saved = self.calls[-1]
        target = ['first.desktop', 'default', '_launch']
        self.assertEqual(command, '--add-application')
        self.assertEqual(payload, {'owner': self.owner, 'id': target, 'before': [],
                                   'keys': editor.keys()})
        conflict = {'error': 'conflict', 'action': 'Other action', 'app': 'Notes'}
        saved(conflict)
        self.assertIs(self.page.editor, editor)
        self.assertEqual(editor.status.text(), problem(conflict))
        editor.captures[0].setKeySequence(QKeySequence('Ctrl+Alt+2'))
        editor.save_button.click()
        with patch('lumen_store.Store'), patch('lumen_history.record'):
            self.calls[-1][2]({'keys': editor.keys()})
        self.assertIsNone(self.page.editor)
        command, _, listed = self.calls[-1]
        self.assertEqual(command, '--list')
        self.assertIs(self.parent.focusWidget(), self.page.search)
        row = {'id': target, 'app': 'Writer', 'scope': '', 'label': 'Launch', 'keys': payload['keys']}
        listed({'owner': self.owner, 'rows': [dict(row, id=['aaa.desktop','default','_launch']), row]})
        self.assertEqual(self.page.list.currentItem().data(0, Qt.UserRole)['id'], target)
        self.assertIs(self.parent.focusWidget(), self.page.list)
        self.assertEqual(self.page.search.text(), 'Writer')
        self.assertEqual(self.page.list.currentItem().text(1), target[0])
        self.assertEqual(self.page.status.text(), tr('Tastenkürzel gespeichert.'))

    def test_new_app_with_changed_desktop_defaults_requires_a_fresh_selection(self):
        editor = self.select(self.picker(), 'first.desktop')
        editor.captures[0].setKeySequence(QKeySequence('Ctrl+Alt+1'))
        editor.save_button.click()
        self.calls[-1][2]({'error': 'app-defaults'})
        self.assertTrue(editor.stale)
        self.assertFalse(editor.save_button.isEnabled())
        self.assertEqual(editor.status.text(), problem({'error': 'app-defaults'}))
        editor.reject()

    def test_existing_launch_registration_is_edited_even_if_filtered_out(self):
        target = ['first.desktop', 'default', '_launch']
        self.page.receive({'owner': self.owner, 'rows': [
            {'id': target, 'app': 'Writer', 'scope': '', 'label': 'Launch', 'keys': []}]}, '')
        self.page.search.setText('unrelated')
        editor = self.select(self.picker(), 'first.desktop')
        command, request, loaded = self.calls[-1]
        self.assertEqual((command, request), ('--get', {'owner': self.owner, 'id': target}))
        loaded({'keys': [], 'defaults': []})
        editor.captures[0].setKeySequence(QKeySequence('Ctrl+Alt+1'))
        editor.save_button.click()
        self.assertEqual(self.calls[-1][0], '--save')
        self.calls[-1][2]({'error': 'changed'})
        self.assertTrue(editor.stale)
        editor.reject()

    def test_stale_catalogue_and_late_reply_cannot_open_editor(self):
        self.page.add_application.click()
        picker = self.page.editor
        loaded = self.calls[-1][2]
        loaded({'owner': ':1.55', 'apps': self.apps})
        self.assertFalse(picker.buttons.button(QDialogButtonBox.Ok).isEnabled())
        picker.reject()
        loaded({'owner': self.owner, 'apps': self.apps})
        self.assertIsNone(self.page.editor)
        self.assertEqual([call[0] for call in self.calls], ['--applications'])
