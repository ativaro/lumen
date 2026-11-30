import unittest

from PySide6.QtWidgets import QApplication

from settings_window_rules import RuleEditor, WindowRules


class WindowRuleControlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_draft_requires_an_app_and_one_effect(self):
        dialog = RuleEditor(None)
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.save.isEnabled())
        dialog.app.setText('org.example.Editor')
        self.assertFalse(dialog.save.isEnabled())
        dialog.combos['maximize'].setCurrentIndex(1)
        self.assertTrue(dialog.save.isEnabled())
        self.assertEqual(dialog.values()['name'], 'org.example.Editor')
        self.assertFalse(dialog.values()['all_types'])
        dialog.scope.setCurrentIndex(1)
        existing = RuleEditor(None, dialog.values())
        self.addCleanup(existing.close)
        self.assertFalse(existing.save.isEnabled())
        self.assertTrue(existing.values()['all_types'])
        existing.name.setText('Editor only')
        self.assertTrue(existing.save.isEnabled())

    def test_size_only_rule_and_optional_title(self):
        editor = RuleEditor(None)
        self.addCleanup(editor.close)
        editor.app.setText('org.example.Editor')
        editor.size_mode.setCurrentIndex(editor.size_mode.findData('initial'))
        editor.width_box.setValue(720)
        editor.height_box.setValue(480)
        self.assertTrue(editor.save.isEnabled())
        editor.title_mode.setCurrentIndex(editor.title_mode.findData('contains'))
        self.assertFalse(editor.save.isEnabled())
        editor.title_text.setText('Annual report')
        original = editor.values()
        self.assertEqual(original['dimensions'], dict(mode='initial', width=720, height=480))
        existing = RuleEditor(None, original)
        self.addCleanup(existing.close)
        self.assertFalse(existing.save.isEnabled())
        existing.title_mode.setCurrentIndex(0)
        self.assertTrue(existing.save.isEnabled())
        self.assertIsNone(existing.values()['title_filter'])
        existing.size_mode.setCurrentIndex(0)
        self.assertFalse(existing.save.isEnabled())

    def test_advanced_rules_keep_their_details_and_locked_priority(self):
        panel = WindowRules(None)
        self.addCleanup(panel.close)
        rows = [dict(id=key, name=key, rule=None, enabled=True, locked=key == 'policy') for key in
                ('policy', 'by_title', 'custom_size')]
        panel.received({'rows': rows, 'stamp': '123', 'locked': False}, 'by_title')
        self.assertFalse(panel.edit.isEnabled())
        self.assertFalse(panel.remove.isEnabled())
        self.assertFalse(panel.earlier.isEnabled())
        self.assertTrue(panel.later.isEnabled())
        panel.received({'rows': rows, 'stamp': '456', 'locked': True}, 'by_title')
        self.assertFalse(panel.add.isEnabled())
        self.assertFalse(panel.later.isEnabled())
