import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from settings_destinations import matching_pages
from settings_keyboard import KeyboardSettings


class KeyboardPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = KeyboardSettings(None)
        self.addCleanup(self.view.close)
        self.run = self.enterContext(patch.object(self.view.worker, 'run'))
        self.values = {'mode': 'repeat', 'delay': 600, 'rate': 25.123, 'numLock': 2}
        self.view.show()

    def reply(self, data):
        self.run.call_args.args[1](data)

    def test_changes_are_scoped_and_hidden_input_is_cleared(self):
        self.reply({'values': self.values})
        self.view.tester.setText('example')
        self.assertFalse(self.view.apply.isEnabled())
        self.view.delay.setValue(320)
        self.view.hide()
        self.assertEqual(self.view.tester.text(), '')
        self.view.show()
        self.run.assert_called_once()
        self.view.apply.click()
        self.assertEqual(self.run.call_args.kwargs['payload'], {'before': self.values, 'changes': {'delay': 320}})
        self.assertTrue(self.view.writing)
        self.reply({'error': 'changed'})
        self.assertEqual(self.run.call_args.args[0], ['--keyboard'])
        self.reply({'values': {**self.values, 'delay': 450}})
        self.assertEqual(self.view.delay.value(), 450)
        self.assertFalse(self.view.apply.isEnabled())

    def test_disabled_and_managed_fields_are_excluded(self):
        self.reply({'values': self.values, 'locked': ['rate']})
        self.assertFalse(self.view.rate.isEnabled())
        self.view.delay.setValue(900)
        self.view.mode.setCurrentIndex(self.view.mode.findData('nothing'))
        self.assertFalse(self.view.delay.isEnabled())
        self.assertEqual(self.view.changes(), {'mode': 'nothing'})
        self.view.apply.click()
        self.reply({'error': 'busy'})
        self.assertTrue(self.view.apply.isEnabled())

    def test_existing_unknown_values_survive_unrelated_edits(self):
        self.reply({'values': {**self.values, 'mode': 'accent', 'numLock': 3}})
        self.assertEqual(self.view.mode.currentData(), 'accent')
        self.assertEqual(self.view.num_lock.currentData(), 3)
        self.view.num_lock.setCurrentIndex(self.view.num_lock.findData(0))
        self.assertEqual(self.view.changes(), {'numLock': 0})
        self.assertEqual(matching_pages('num lock')[0][1], '--keyboard')

    def test_query_failure_keeps_the_typing_field_available(self):
        self.reply({})
        self.assertFalse(self.view.apply.isEnabled())
        self.assertFalse(self.view.mode.isEnabled())
        self.assertTrue(self.view.tester.isEnabled())
        self.assertTrue(self.view.reload.isEnabled())
