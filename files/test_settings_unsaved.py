"""Preferences are written as they change; closing asks only for what could not be or waits for a button."""
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QMessageBox, QPushButton
import settings_dialog
from settings_dialog import SettingsDialog, entry
from test_settings_navigation import SettingsFixture

SAVE, DISCARD, CANCEL = (QMessageBox.StandardButton.Save, QMessageBox.StandardButton.Discard,
                         QMessageBox.StandardButton.Cancel)
MISSING = '/this/folder/does/not/exist'


def choose(combo, data):
    """Pick an entry as the person does: the signal of a choice, not only the new value."""
    index = combo.findData(data)
    combo.setCurrentIndex(index); combo.activated.emit(index)


def enter(edit, value):
    edit.setText(value); edit.editingFinished.emit()


def set_number(spin, value):
    """Change a number and leave the field, as the person does."""
    spin.setValue(value); spin.editingFinished.emit()


class Asking(SettingsFixture):
    def setUp(self):
        # Started first, so it ends after the fixture closed the window.
        patcher = patch.object(QMessageBox, 'question', return_value=DISCARD)
        self.question = patcher.start(); self.addCleanup(patcher.stop)
        super().setUp()
        self.finished = []
        self.dialog.finished.connect(self.finished.append)
        self.dialog.show(); self.app.processEvents()

    def preferences(self):
        """Every stored preference; the window's own geometry is not one."""
        return [key for key in self.settings.allKeys() + self.files.allKeys() if not key.startswith('windows/')]

    def asked_about(self):
        self.assertEqual(self.question.call_count, 1)
        return self.question.call_args.args

    def field(self, form, row):
        return form.itemAt(row, QFormLayout.FieldRole).widget()


class ImmediateSavingTest(Asking):
    @staticmethod
    def compose(d):
        """Zielsprache, Schreibstil, Startmodus of the Compose page."""
        return d.stack.widget(d.app_pages['translate']).widget().findChildren(QComboBox)[:3]

    def test_every_preference_is_written_as_it_changes(self):
        d = self.dialog
        stored = lambda key, kind=None: self.settings.value(key, type=kind) if kind else self.settings.value(key)
        cases = [
            (lambda: d.auto.click(), lambda: stored('autoApproveTools', bool)),
            (lambda: choose(d.mode, 'plan'), lambda: stored('defaultMode') == 'plan'),
            (lambda: enter(d.workdir, self.tmp.name), lambda: stored('workdir') == self.tmp.name),
            (lambda: enter(d.language, 'Englisch'), lambda: stored('translationLanguage') == 'Englisch'),
            (lambda: set_number(d.limit, 900), lambda: self.files.value('searchLimit', type=int) == 900),
            (lambda: d.hidden.click(), lambda: self.files.value('hidden', type=bool)),
            (lambda: set_number(d.text_size, 20), lambda: stored('textSize', int) == 20),
            (lambda: choose(d.ui_language, 'en'), lambda: stored('uiLanguage') == 'en'),
            (lambda: enter(self.field(d.recognition_form, 1), 'Lumen, Aiden'),
             lambda: stored('speechVocabulary') == 'Lumen, Aiden'),
            (lambda: self.field(d.recognition_form, 2).click(), lambda: not stored('speechUseGPU', bool)),
            (lambda: choose(self.field(d.voice_form, 0), self.field(d.voice_form, 0).itemData(1)),
             lambda: stored('speechEngine') == self.field(d.voice_form, 0).itemData(1)),
            (lambda: (self.field(d.voice_form, 1).setCurrentIndex(1), self.field(d.voice_form, 1).activated.emit(1)),
             lambda: stored('speechSpeaker') == self.field(d.voice_form, 1).itemText(1)),
            (lambda: choose(self.compose(d)[1], self.compose(d)[1].itemData(1)),
             lambda: stored('translateStyle') == self.compose(d)[1].itemData(1)),
            (lambda: d.app_controls['wissen']['restoreGeometry'].click(),
             lambda: not stored('apps/wissen/restoreGeometry', bool)),
            (lambda: d.app_controls['sound']['restoreSelection'].click(),
             lambda: not stored('apps/sound/restoreSelection', bool)),
            (lambda: d.crash_detection.click(), lambda: not stored('crashDetection', bool)),
            (lambda: set_number(d.resource_pages.gpu, 40),
             lambda: d.resource_pages.store.setting('modelPolicy', {}).get('gpu_limit') == 40),
            (lambda: enter(d.hardware.apps, 'supertuxkart'),
             lambda: d.resource_pages.store.setting('modelPolicy', {}).get('activity_apps') == ['supertuxkart']),
        ]
        for number, (change, written) in enumerate(cases):
            with self.subTest(case=number):
                change()
                self.assertTrue(written(), d.status.text())
                self.assertEqual(d.unsaved(), [])
        d.reject()
        self.question.assert_not_called()
        self.assertEqual(self.finished, [0])

    def show_control(self, control):
        d = self.dialog
        page = next(number for number in range(d.stack.count()) if d.stack.widget(number).isAncestorOf(control))
        d.open_page(page)
        self.app.processEvents()
        d.stack.widget(page).ensureWidgetVisible(control)
        self.app.processEvents()

    def test_the_wheel_scrolls_past_a_choice_or_number_without_changing_it(self):
        d = self.dialog
        model = d.resource_pages
        for control in (d.mode, d.ui_language, d.text_size, model.privacy, model.timeout, model.gpu):
            with self.subTest(control=control.accessibleName() or control):
                self.show_control(control)
                value = entry(control)
                pointer = QPointF(control.mapTo(d, control.rect().center()))
                for step in (-120, 120):
                    QTest.wheelEvent(d.windowHandle(), pointer, QPoint(0, step))
                    self.app.processEvents()
                    self.assertEqual(entry(control), value)
                self.assertFalse(control.hasFocus())
        self.assertEqual(self.preferences(), [])

    def test_enter_in_an_entry_presses_no_button(self):
        d = self.dialog
        pressed = []
        for button in d.findChildren(QPushButton):
            button.clicked.connect(lambda _=False, button=button: pressed.append(button.text()))
        for edit in (d.hardware.apps, d.resource_pages.model_controls['model'].lineEdit(), d.workdir):
            self.show_control(edit)
            edit.setFocus()
            self.app.processEvents()
            QTest.keyClick(edit, Qt.Key_Return)
            self.app.processEvents()
        self.assertEqual(pressed, [])
        self.assertTrue(d.isVisible())

    def test_a_report_analysis_that_was_not_changed_shows_the_old_state_again(self):
        d = self.dialog
        d.loaded(dict(services=[dict(unit='lumen-nightly.timer', scope='user', title='Nacht')],
                      analysis={'lumen-nightly.service': False}))
        clock = d.schedules[-1][1]  # built after the window: looks and scrolls like the other fields all the same
        self.assertEqual((clock.focusPolicy(), clock.property('inset')), (Qt.StrongFocus, True))
        check = next(c for c in d.findChildren(QCheckBox) if c.text() == 'Bericht automatisch mit Lumen analysieren')
        with patch.object(settings_dialog.sys, 'executable', '/bin/false'):
            check.click()
            self.wait(lambda: d.job is None)
        self.assertFalse(check.isChecked())

    def wait(self, ready):
        deadline = time.monotonic() + 30
        while not ready():
            self.assertLess(time.monotonic(), deadline)
            self.app.processEvents()
            time.sleep(.01)

    def test_an_untouched_window_closes_without_asking_or_writing(self):
        self.dialog.reject()
        self.question.assert_not_called()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.preferences(), [])

    def test_a_typed_entry_is_written_on_closing_without_a_question(self):
        d = self.dialog
        d.workdir.setText(self.tmp.name)  # still typing: no editingFinished yet
        d.reject()
        self.question.assert_not_called()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.settings.value('workdir'), self.tmp.name)

    def test_removing_a_saved_place_is_written(self):
        self.files.setValue('favorites', ['/one', '/two'])
        d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
        self.addCleanup(d.deleteLater)
        d.places.setCurrentRow(0)
        next(b for b in d.findChildren(QPushButton) if b.text() == 'Ausgewählten Eintrag entfernen').click()
        self.assertEqual(self.files.value('favorites', type=list), ['/two'])

    def test_restoring_tabs_stays_on_until_the_start_folder_exists(self):
        d = self.dialog
        d.startdir.setText(MISSING)
        d.resume.click()
        self.assertTrue(self.files.value('restoreLastFolder', True, type=bool))
        self.assertEqual(d.status.text(), 'Bitte einen erreichbaren Startordner wählen.')
        enter(d.startdir, self.tmp.name)
        self.assertFalse(self.files.value('restoreLastFolder', True, type=bool))
        self.assertEqual(self.files.value('startFolder'), self.tmp.name)
        self.assertEqual(d.unsaved(), [])

    def test_the_persona_editor_writes_each_choice(self):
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
            editor.save_on_change()
            choose(editor.fields['tone'], 'b')
            self.assertFalse(editor.dirty())
            self.assertEqual(json.loads(self.settings.value('personaProfile'))['tone'], 'b')
            enter(editor.fields['name'], 'Lumi')
            self.assertEqual(json.loads(self.settings.value('personaProfile'))['name'], 'Lumi')

    def test_a_persona_entry_still_being_typed_is_written_on_closing(self):
        d = self.dialog

        class Editor:
            pending = True
            committed = 0
            def dirty(self): return self.pending
            def commit(self): self.committed += 1; self.pending = False
        editor = Editor(); d.persona_editor.editor = editor
        d.reject()
        self.question.assert_not_called()
        self.assertEqual(editor.committed, 1)


class ClosingWithARefusedEntryTest(Asking):
    def refuse(self):
        enter(self.dialog.workdir, MISSING)
        self.assertEqual(self.dialog.status.text(), 'Bitte einen erreichbaren Arbeitsordner wählen.')
        self.assertEqual(self.preferences(), [])

    def test_the_question_uses_the_wording_of_the_other_dialogs_and_names_the_page(self):
        self.refuse()
        self.dialog.reject()
        _, title, text, buttons, default = self.asked_about()
        self.assertEqual(title, 'Änderungen speichern?')
        self.assertTrue(text.startswith('Änderungen vor dem Schließen speichern?'), text)
        self.assertEqual(text.count('Vorgaben für Gespräche'), 1)
        self.assertNotIn('Dateien und Vorschau', text)
        self.assertEqual(buttons, SAVE | DISCARD | CANCEL)
        self.assertEqual(default, CANCEL)

    def test_english_wording(self):
        with patch('lumen_i18n.language', return_value='en'):
            d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
            self.addCleanup(d.deleteLater)
            d.workdir.setText(MISSING)
            d.reject()
        _, title, text, *_ = self.asked_about()
        self.assertEqual(title, 'Save changes?')
        self.assertTrue(text.startswith('Save changes before closing?'), text)
        self.assertIn('Conversation defaults', text)

    def test_cancel_keeps_the_window_and_shows_the_page_with_the_entry(self):
        d = self.dialog
        self.question.return_value = CANCEL
        self.refuse()
        d.open_page(d.appearance_page)
        d.reject()
        self.assertEqual(self.finished, [])
        self.assertTrue(d.isVisible())
        self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Vorgaben für Gespräche')
        self.assertEqual(d.workdir.text(), MISSING)

    def test_the_window_close_button_and_escape_ask_as_well(self):
        self.question.return_value = CANCEL
        self.refuse()
        self.dialog.close()
        self.assertEqual(self.question.call_count, 1)
        self.assertTrue(self.dialog.isVisible())
        QTest.keyClick(self.dialog, Qt.Key_Escape)
        self.assertEqual(self.question.call_count, 2)
        self.assertEqual(self.finished, [])

    def test_discard_closes_and_writes_nothing(self):
        self.refuse()
        self.dialog.reject()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.preferences(), [])

    def test_save_that_is_refused_again_keeps_the_window_on_the_page_with_the_message(self):
        d = self.dialog
        self.question.return_value = SAVE
        self.refuse()
        d.open_page(d.appearance_page)
        d.reject()
        self.assertEqual(self.finished, [])
        self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Vorgaben für Gespräche')
        self.assertEqual(d.status.text(), 'Bitte einen erreichbaren Arbeitsordner wählen.')


class WaitingForAButtonTest(Asking):
    """Changes to the running desktop wait for their Übernehmen button and are asked about."""

    def test_the_design_waits_for_its_button_and_save_applies_it(self):
        d = self.dialog
        self.question.return_value = SAVE
        d.perform = lambda action, data, callback=None: callback and callback({'desktop': True})
        d.theme_buttons['midnight'].click()
        self.assertEqual(d.unsaved(), ['Sprache und Darstellung'])
        self.assertIsNone(self.settings.value('appearance'))
        d.reject()
        self.assertEqual(self.finished, [0])
        self.assertEqual(self.settings.value('appearance'), 'midnight')

    def test_going_back_to_the_applied_design_needs_no_question(self):
        d = self.dialog
        applied = next(name for name, choice in d.theme_buttons.items() if choice.isChecked())
        d.theme_buttons['midnight'].click(); d.theme_buttons[applied].click()
        d.reject()
        self.question.assert_not_called()

    def test_a_design_saved_elsewhere_does_not_count_again(self):
        d = self.dialog
        d.theme_buttons['midnight'].click()
        d.save(self.settings, {'appearance': 'midnight'})
        d.reject()
        self.question.assert_not_called()

    def test_a_report_time_waits_for_its_button_and_save_writes_it(self):
        from PySide6.QtCore import QTime
        from PySide6.QtWidgets import QTimeEdit
        d = self.dialog
        self.question.return_value = SAVE
        clock = QTimeEdit(QTime(7, 0))
        self.addCleanup(clock.deleteLater)
        d.schedules = [('lumen-report.timer', clock, clock.time())]
        self.assertEqual(d.unsaved(), [])
        clock.setTime(QTime(9, 30))
        self.assertEqual(len(d.unsaved()), 1)
        with patch.object(d, 'perform') as perform:
            d.reject()
        self.assertEqual(perform.call_args.args[:2], ('schedule', {'unit': 'lumen-report.timer', 'time': '09:30'}))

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

    def test_a_typed_hotspot_counts_while_it_can_be_saved(self):
        d = self.dialog
        self.question.return_value = CANCEL
        d.hotspot.save.setEnabled(True)
        d.reject()
        self.assertIn('WLAN-Hotspot', self.asked_about()[2])
        self.assertEqual(self.finished, [])
        d.hotspot.save.setEnabled(False)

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
        deadline = time.monotonic() + 15
        while not self.finished and time.monotonic() < deadline:
            QTest.qWait(15)
        self.assertEqual(self.finished, [0])


class FilesOnlyTest(unittest.TestCase):
    def test_the_files_window_saves_at_once_and_asks_only_for_a_refused_entry(self):
        from PySide6.QtCore import QSettings
        import tempfile, os
        from PySide6.QtWidgets import QApplication
        from app import create_app
        QApplication.instance() or create_app()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), \
                patch.object(QMessageBox, 'question', return_value=CANCEL) as question:
            files = QSettings(tmp + '/f.ini', QSettings.IniFormat)
            dialog = SettingsDialog(assistant_settings=QSettings(tmp + '/a.ini', QSettings.IniFormat),
                                    files_settings=files, files_only=True)
            dialog.show()
            dialog.hidden.click()
            self.assertTrue(files.value('hidden', type=bool))
            dialog.startdir.setText(MISSING); dialog.resume.click()
            dialog.reject()
            self.assertEqual(question.call_count, 1)
            self.assertTrue(dialog.isVisible())
            question.return_value = DISCARD
            dialog.reject()
            self.assertFalse(dialog.isVisible())


if __name__ == '__main__':
    unittest.main()
