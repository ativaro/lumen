import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget
from app import create_app
from settings_vpn_links import VpnLinksEditor


class VpnLinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or create_app()

    def setUp(self):
        parent = QWidget()
        self.addCleanup(parent.close)
        with patch('settings_process.SettingsProcess.run'):
            self.editor = VpnLinksEditor({'id': 'base', 'name': 'Test'}, parent)

    def test_duplicate_names_and_unavailable_reference_are_distinguishable(self):
        self.editor.loaded({'revision': {'version': '1'}, 'linked': ['missing', 'b'],
                            'profiles': [{'id': 'a', 'name': 'Office'}, {'id': 'b', 'name': 'Office'}]})
        choices = self.editor.choices
        self.assertIn('missing', choices.item(0).text())
        self.assertNotEqual(choices.item(1).text(), choices.item(2).text())
        self.assertFalse(self.editor.save_button.isEnabled())
        choices.item(2).setCheckState(Qt.Checked)
        self.assertTrue(self.editor.save_button.isEnabled())
        self.assertEqual(self.editor.payload(), {'revision': {'version': '1'}, 'linked': ['missing', 'b', 'a']})

    def test_empty_inventory_explains_how_to_add_a_vpn(self):
        self.editor.loaded({'revision': {'version': '2'}, 'linked': [], 'profiles': []})
        self.assertTrue(self.editor.choices.isHidden())
        self.assertFalse(self.editor.save_button.isEnabled())
        self.assertIn('VPN', self.editor.status.text())
