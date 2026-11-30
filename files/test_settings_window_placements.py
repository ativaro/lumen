import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from lumen_i18n import tr
from settings_window_placements import WindowPlacementDialog
from settings_window_rules import WindowRules


DP = dict(name='DP-1', manufacturer='Example', model='Studio 27', serial='47')
USB = dict(name='USB-C-1', manufacturer='', model='', serial='')
APP = 'org.example.Editor'


def snapshot(rows=(), outputs=(DP, USB), **kwargs):
    return dict(rows=list(rows), outputs=list(outputs), stamp='abcd', locked=False, status='ready') | kwargs


class PlacementUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.calls = []
        def submit(worker, args, callback, **options):
            self.calls.append((args[0], callback, options))
        stub = patch('settings_process.SettingsProcess.run', submit)
        stub.start()
        self.addCleanup(stub.stop)
        self.dialog = WindowPlacementDialog(None)
        self.dialog.show()
        self.addCleanup(self.dialog.close)

    def load(self, reply=None):
        self.assertEqual(self.calls[-1][0], '--window-placements')
        self.calls[-1][1](snapshot() if reply is None else reply)

    def test_picker_and_explicit_save_use_exact_class_and_native_output(self):
        d = self.dialog
        self.load()
        self.assertFalse(d.save.isEnabled())
        QTest.keyClick(d.pick, Qt.Key_Space)
        self.assertEqual(self.calls[-1][0], '--pick-window-class')
        self.calls[-1][1]({'app':APP, 'caption':'Private title'})
        self.assertEqual(d.app.currentText(), APP)
        self.assertTrue(d.output.hasFocus() or d.focusWidget() is d.output)
        d.output.setCurrentIndex(1)
        self.assertTrue(d.save.isEnabled())
        self.assertEqual(len(self.calls), 2)
        QTest.keyClick(d.save, Qt.Key_Space)
        command, done, options = self.calls[-1]
        self.assertEqual(command, '--set-window-placement')
        self.assertEqual(options['payload'], dict(stamp='abcd', app=APP, output=DP))
        QTest.keyClick(d, Qt.Key_Escape)
        self.assertTrue(d.isVisible())
        notes=[]
        d.saved.connect(notes.append)
        done(snapshot([dict(app=APP, output=DP)], notified=False, status='unavailable'))
        self.assertFalse(d.isVisible())
        self.assertEqual(len(notes),1)
        self.assertEqual(notes[0], tr('Zuordnung gespeichert. Die Fensterverwaltung hat die Aktivierung nicht bestätigt.'))

    def test_disconnected_assignment_can_be_removed_and_survives_cancel(self):
        d = self.dialog
        self.load(snapshot([dict(app=APP, output=DP)], [USB]))
        d.app.setCurrentIndex(d.app.findText(APP))
        self.assertEqual(d.output.currentData(), DP)
        self.assertFalse(d.output.model().item(d.output.currentIndex()).isEnabled())
        self.assertFalse(d.save.isEnabled())
        d.output.setCurrentIndex(0)
        self.assertTrue(d.save.isEnabled())
        d.apply()
        self.assertEqual(self.calls[-1][2]['payload'], dict(app=APP, output=None, stamp='abcd'))
        self.calls[-1][1]({'error':'changed'})
        self.assertTrue(d.isVisible())
        self.assertFalse(d.save.isEnabled())
        d.reload.click()
        self.load(snapshot([dict(app=APP,output=DP)], [USB]))
        self.assertEqual(d.output.currentData(),DP)
        QTest.keyClick(d,Qt.Key_Escape)
        self.assertEqual([c[0] for c in self.calls].count('--set-window-placement'),1)

    def test_edid_moved_unchanged_duplicate_edid_not_targetable_connector_without_serial(self):
        d=self.dialog
        moved=DP | {'name':'DP-2'}
        self.load(snapshot([dict(app=APP,output=DP)], [USB, moved]))
        d.app.setCurrentIndex(d.app.findText(APP))
        self.assertEqual(d.output.currentData(),moved)
        self.assertFalse(d.save.isEnabled())
        d.loaded(snapshot([dict(app=APP,output=DP)], [USB, moved, DP]),preserve=True)
        self.assertFalse(d.output.model().item(d.output.currentIndex()).isEnabled())
        self.assertFalse(d.save.isEnabled())
        d.output.setCurrentIndex(1)
        self.assertEqual(d.output.currentData(),USB)
        self.assertTrue(d.save.isEnabled())
        d.loaded(snapshot([dict(app=APP,output=DP)], [moved, USB]),preserve=True)
        self.assertEqual(d.output.currentData(),USB)
        self.assertTrue(d.save.isEnabled())
        d.loaded(snapshot([dict(app=APP,output=moved)], [USB],stamp='outside'),preserve=True)
        self.assertFalse(d.save.isEnabled())
        self.assertTrue(d.reload.isEnabled())

    def test_missing_or_disabled_installer_and_locked_settings_are_readable(self):
        d=self.dialog
        for extra in [dict(status='disabled'),dict(status='missing'),dict(status='unavailable'),dict(locked=True)]:
            d.loaded(snapshot([dict(app=APP,output=DP)],**extra))
            d.app.setCurrentIndex(d.app.findText(APP))
            self.assertEqual(d.output.currentData(),DP)
            self.assertTrue(d.state.text())
            self.assertFalse(d.output.isEnabled())
            self.assertFalse(d.save.isEnabled())
        self.assertEqual(len(self.calls),1)

    def test_existing_assignments_explain_a_configured_but_unloaded_extension(self):
        rows = [dict(app=APP, output=DP)]
        self.dialog.loaded(snapshot(rows, active=False))
        self.assertIn(tr('Die Zuordnungen sind in dieser Sitzung noch nicht aktiv. Beim nächsten Speichern oder Anmelden wird die Erweiterung geladen.'), self.dialog.state.text())
        for incoming in (snapshot(rows), snapshot(rows, active=True), snapshot(active=False)):
            self.dialog.loaded(incoming)
            self.assertFalse(self.dialog.state.isVisible())

    def test_real_page_entry_does_not_write_to_window_rules(self):
        panel = WindowRules(None)
        self.addCleanup(panel.close)
        panel.received(dict(rows=[],stamp='s',locked=True))
        panel.open_placements()
        editor=panel.placement_dialog
        self.assertIsNotNone(editor)
        self.assertIsNone(panel.editor)
        self.assertEqual(self.calls[-1][0],'--window-placements')
        self.calls[-1][1](snapshot([dict(app='org.example.Other',output=USB)]))
        self.assertEqual(editor.app.currentText(), '')
        editor.app.setEditText(APP)
        editor.output.setCurrentIndex(1)
        editor.reject()
        self.assertIsNone(panel.placement_dialog)
        self.assertEqual([c[0] for c in self.calls],['--window-placements','--window-placements'])

    def test_rule_selection_prefills_its_application_ahead_of_other_assignments(self):
        panel = WindowRules(None)
        self.addCleanup(panel.close)
        rule = dict(name='Editor', app=APP, enabled=True, all_types=False,
                    maximize='initially-on', above='ignore')
        rows = [dict(id='simple', name='Editor', enabled=True, locked=False, rule=rule),
                dict(id='advanced', name='Custom', enabled=True, locked=False, rule=None)]
        assignments = snapshot([dict(app='org.example.Other', output=USB)])
        for selected, initial in [('simple', APP), ('advanced', '')]:
            panel.received(dict(rows=rows, stamp='s', locked=False), selected)
            panel.open_placements()
            d = panel.placement_dialog
            self.calls[-1][1](assignments)
            self.assertEqual(d.app.currentText(), initial)
            self.assertIsNone(d.output.currentData())
            self.assertFalse(d.save.isEnabled())
            self.assertEqual(d.app.findText('org.example.Other'), 0)
            d.reject()
        self.assertTrue(all(c[0] == '--window-placements' for c in self.calls))
