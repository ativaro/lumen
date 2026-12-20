"""Closing the settings window asks before entries that no Übernehmen button has written are lost."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QMessageBox
from settings_dialog import SettingsDialog
from test_settings_navigation import SettingsFixture

SAVE, DISCARD, CANCEL = (QMessageBox.StandardButton.Save, QMessageBox.StandardButton.Discard,
                         QMessageBox.StandardButton.Cancel)


class Asking(SettingsFixture):
    def setUp(self):
        # Started first, so it ends after the fixture closed the window.
        patcher = patch.object(QMessageBox, 'question', return_value=DISCARD)
        self.question = patcher.start(); self.addCleanup(patcher.stop)
        super().setUp()
        self.finished = []
        self.dialog.finished.connect(self.finished.append)
        self.dialog.show(); self.app.processEvents()

    def asked_about(self):
        self.assertEqual(self.question.call_count, 1)
        return self.question.call_args.args


class ClosingTest(Asking):
    def test_an_untouched_window_closes_without_asking(self):
        self.dialog.reject()
        self.question.assert_not_called()
        self.assertEqual(self.finished, [0])

    def test_the_question_uses_the_wording_of_the_other_dialogs(self):
        self.dialog.hidden.setChecked(True)
        self.dialog.reject()
        _, title, text, buttons, default = self.asked_about()
        self.assertEqual(title, 'Änderungen speichern?')
        self.assertTrue(text.startswith('Änderungen vor dem Schließen speichern?'), text)
        self.assertEqual(buttons, SAVE | DISCARD | CANCEL)
        self.assertEqual(default, CANCEL)

    def test_the_question_names_every_page_with_unsaved_entries_once(self):
        d = self.dialog
        d.hidden.setChecked(True); d.delay.setValue(900); d.workdir.setText('/')
        d.reject()
        text = self.asked_about()[2]
        self.assertIn('Dateien und Vorschau', text); self.assertIn('Vorgaben für Gespräche', text)
        self.assertEqual(text.count('Dateien und Vorschau'), 1)
        self.assertNotIn('Sprache und Darstellung', text)

    def test_english_wording(self):
        with patch('lumen_i18n.language', return_value='en'):
            d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
            self.addCleanup(d.deleteLater)
            d.hidden.setChecked(True)
            d.reject()
        _, title, text, *_ = self.asked_about()
        self.assertEqual(title, 'Save changes?')
        self.assertTrue(text.startswith('Save changes before closing?'), text)
        self.assertIn('Files and preview', text)

    def test_cancel_keeps_the_window_and_shows_the_page_with_the_entry(self):
        d = self.dialog
        self.question.return_value = CANCEL
        d.open_page(d.appearance_page)
        d.hidden.setChecked(True)
        d.reject()
        self.assertEqual(self.finished, [])
        self.assertTrue(d.isVisible())
        self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Dateien und Vorschau')
        self.assertTrue(d.hidden.isChecked())

    def test_the_window_close_button_and_escape_ask_as_well(self):
        self.question.return_value = CANCEL
        self.dialog.hidden.setChecked(True)
        self.dialog.close()
        self.assertEqual(self.question.call_count, 1)
        self.assertTrue(self.dialog.isVisible())
        from PySide6.QtTest import QTest
        QTest.keyClick(self.dialog, Qt.Key_Escape)
        self.assertEqual(self.question.call_count, 2)
        self.assertEqual(self.finished, [])

    def test_discard_closes_and_writes_nothing(self):
        self.dialog.hidden.setChecked(True)
        self.dialog.reject()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.files.allKeys(), [])

    def test_save_writes_the_entries_and_closes(self):
        d = self.dialog
        self.question.return_value = SAVE
        d.hidden.setChecked(True); d.mode.setCurrentIndex(d.mode.findData('plan'))
        d.workdir.setText(self.tmp.name)  # the default folder does not exist in this profile
        d.reject()
        self.assertEqual(self.finished, [0])
        self.assertTrue(self.files.value('hidden', False, type=bool))
        self.assertEqual(self.settings.value('defaultMode'), 'plan')

    def test_a_save_that_fails_keeps_the_window_on_the_page_with_the_message(self):
        d = self.dialog
        self.question.return_value = SAVE
        d.open_page(d.appearance_page)
        d.workdir.setText('/this/folder/does/not/exist')
        d.reject()
        self.assertEqual(self.finished, [])
        self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Vorgaben für Gespräche')
        self.assertEqual(d.status.text(), 'Bitte einen erreichbaren Arbeitsordner wählen.')
        self.assertEqual(self.settings.allKeys(), [])

    def test_the_pages_own_button_settles_the_entry(self):
        d = self.dialog
        d.hidden.setChecked(True); d.save_files()
        d.reject()
        self.question.assert_not_called()
        self.assertEqual(self.finished, [0])

    def test_changing_an_entry_back_needs_no_question(self):
        d = self.dialog
        d.hidden.setChecked(True); d.hidden.setChecked(False)
        d.delay.setValue(900); d.delay.setValue(250)
        d.reject()
        self.question.assert_not_called()

    def test_entries_saved_elsewhere_do_not_count_again(self):
        d = self.dialog
        d.model.addItem('provider/model', 'provider/model'); d.model.setCurrentIndex(d.model.findData('provider/model'))
        d.save(self.settings, {'model': 'provider/model'})
        d.reject()
        self.question.assert_not_called()

    def test_one_page_saved_leaves_the_other_pages_unsaved(self):
        d = self.dialog
        d.hidden.setChecked(True); d.workdir.setText('/')
        d.save_files()
        d.reject()
        text = self.asked_about()[2]
        self.assertIn('Vorgaben für Gespräche', text); self.assertNotIn('Dateien und Vorschau', text)


class EveryEditablePageTest(Asking):
    """Each page whose entries wait for an Übernehmen button is listed, and Speichern writes it."""

    @staticmethod
    def compose(d):
        """Zielsprache, Schreibstil, Startmodus of the Compose page."""
        return d.stack.widget(d.app_pages['translate']).widget().findChildren(QComboBox)[:3]

    def test_pages_with_their_own_apply_buttons(self):
        d = self.dialog
        d.show()
        cases = [
            ('Vorgaben für Gespräche', lambda: d.auto.setChecked(True)),
            ('Dateien und Vorschau', lambda: d.limit.setValue(900)),
            ('Sprache und Darstellung', lambda: d.theme_buttons['midnight'].click()),
            ('Sprache und Darstellung', lambda: d.text_size.setValue(20)),
            ('Sprache und Darstellung', lambda: d.ui_language.setCurrentIndex(d.ui_language.findData('en'))),
            ('Spracheingabe', lambda: d.recognition_form.itemAt(1, QFormLayout.FieldRole).widget().setText('Lumen, Aiden')),
            ('Stimme & Vorlesen', lambda: d.voice_form.itemAt(0, QFormLayout.FieldRole).widget().setCurrentIndex(1)),
            ('Lumen Compose', lambda: self.compose(d)[1].setCurrentIndex(1)),
            ('Lumen Notes', lambda: d.app_controls['wissen']['restoreGeometry'].setChecked(False)),
            ('Stabilität', lambda: d.crash_detection.setChecked(False)),
            ('Modelle & Ressourcen', lambda: d.resource_pages.gpu.setValue(40)),
        ]
        for title, change in cases:
            with self.subTest(title=title):
                self.question.reset_mock()
                before = self.dialog.unsaved()
                change()
                self.assertTrue(any(page == title for page in self.dialog.unsaved()), (title, before))
        titles = d.unsaved()
        self.assertEqual(sorted(set(titles)), sorted({title for title, _ in cases}))

    def test_save_writes_the_appearance_page_entries(self):
        d = self.dialog
        self.question.return_value = SAVE
        d.perform = lambda action, data, callback=None: callback and callback({'desktop': True})
        d.theme_buttons['midnight'].click(); d.text_size.setValue(20)
        d.ui_language.setCurrentIndex(d.ui_language.findData('en'))
        d.reject()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.settings.value('appearance'), 'midnight')
        self.assertEqual(self.settings.value('textSize', type=int), 20)
        self.assertEqual(self.settings.value('uiLanguage'), 'en')

    def test_save_writes_the_other_forms(self):
        d = self.dialog
        self.question.return_value = SAVE
        d.recognition_form.itemAt(1, QFormLayout.FieldRole).widget().setText('Lumen, Aiden')
        style = self.compose(d)[1]; style.setCurrentIndex(style.count() - 1)
        d.crash_detection.setChecked(False)
        d.resource_pages.gpu.setValue(40)
        d.reject()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.settings.value('speechVocabulary'), 'Lumen, Aiden')
        self.assertFalse(self.settings.value('crashDetection', True, type=bool))
        self.assertNotEqual(self.settings.value('translateStyle'), 'neutral')
        self.assertEqual(d.resource_pages.store.setting('modelPolicy', {}).get('gpu_limit'), 40)

    def test_the_leiste_editor_counts_when_it_differs_from_the_chosen_panel(self):
        d = self.dialog
        panel = dict(id=3, screen=0, location='top', height=44, floating=False, hiding='none', widgets=[])
        d.panel_list.addItem('Leiste', panel)
        self.assertEqual(d.unsaved(), [])
        d.height.setValue(60)
        self.assertIn('Leisten & Systemablage', d.unsaved())
        self.question.return_value = SAVE
        with patch.object(d, 'perform') as perform:
            d.reject()
        self.assertEqual(perform.call_args.args[0], 'panel')
        self.assertEqual(perform.call_args.args[1]['changes'], {'height': 60})

    def test_the_persona_editor_counts_while_it_holds_other_entries_than_it_saved(self):
        d = self.dialog

        class Editor:
            pending = True
            committed = 0
            def dirty(self): return self.pending
            def commit(self): self.committed += 1; self.pending = False
        editor = Editor(); d.persona_editor.editor = editor
        self.assertIn('Persönlichkeit', d.unsaved())
        self.question.return_value = SAVE
        d.reject()
        self.assertEqual(editor.committed, 1)
        self.assertEqual(self.finished, [0])

    def test_the_real_persona_editor_counts_a_changed_field_until_it_is_saved(self):
        import json
        import persona_settings
        catalogue = dict(presets=[dict(id='calm', title='Ruhig', description='ruhig')],
                         fields=[dict(id='tone', title='Ton', options=[dict(id='a', title='A'), dict(id='b', title='B')])])
        profile = dict(preset='calm', name='Lumen', user_name='', tone='a')
        def preview(raw, choice=''):
            return dict(profile=json.loads(raw) if raw else profile, preview='Beispiel')
        with patch.object(persona_settings, 'persona_preview', side_effect=preview), \
                patch('lumen_connect.read_config', side_effect=FileNotFoundError):
            editor = persona_settings.PersonaEditor(
                self.settings, lambda: None, prepared=('', False, (catalogue, dict(profile=profile, preview='Beispiel'), None, '')))
            self.addCleanup(editor.deleteLater)
            self.assertFalse(editor.dirty())
            editor.fields['name'].setText('Lumi')
            self.assertTrue(editor.dirty())
            editor.fields['name'].setText('Lumen')
            self.assertFalse(editor.dirty())
            editor.fields['tone'].setCurrentIndex(editor.fields['tone'].findData('b'))
            self.assertTrue(editor.dirty())
            editor.commit()
            self.assertFalse(editor.dirty())
            self.assertEqual(json.loads(self.settings.value('personaProfile'))['tone'], 'b')

    def test_system_pages_count_while_their_apply_button_is_enabled_and_save_by_clicking_it(self):
        d = self.dialog
        clicks = []
        d.night_light.apply.clicked.disconnect()  # the page has no system state in this test
        d.night_light.apply.clicked.connect(lambda: clicks.append('night'))
        d.night_light.apply.setEnabled(True)
        self.assertIn('Nachtlicht', d.unsaved())
        self.question.return_value = SAVE
        d.reject()
        self.assertEqual(clicks, ['night'])

    def test_a_system_page_that_is_still_writing_closes_the_window_when_it_is_done(self):
        d = self.dialog
        d.night_light.apply.setEnabled(True)
        self.question.return_value = SAVE
        d.night_light.apply.clicked.disconnect()
        d.night_light.apply.clicked.connect(lambda: (setattr(d.night_light, 'writing', True), d.night_light.apply.setEnabled(False)))
        d.reject()
        self.assertEqual(self.finished, [])
        d.night_light.writing = False
        from PySide6.QtTest import QTest
        QTest.qWait(400)
        self.assertEqual(self.finished, [0])


class FilesOnlyTest(unittest.TestCase):
    def test_the_files_window_asks_too(self):
        from PySide6.QtCore import QSettings
        import tempfile, os
        from PySide6.QtWidgets import QApplication
        from app import create_app
        from settings_dialog import SettingsDialog
        QApplication.instance() or create_app()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), \
                patch.object(QMessageBox, 'question', return_value=CANCEL) as question:
            dialog = SettingsDialog(assistant_settings=QSettings(tmp + '/a.ini', QSettings.IniFormat),
                                    files_settings=QSettings(tmp + '/f.ini', QSettings.IniFormat), files_only=True)
            dialog.show()
            dialog.hidden.setChecked(True)
            dialog.reject()
            self.assertEqual(question.call_count, 1)
            self.assertTrue(dialog.isVisible())
            question.return_value = DISCARD
            dialog.reject()
            self.assertFalse(dialog.isVisible())


if __name__ == '__main__':
    unittest.main()
