"""The calculator key evaluates locally and copies only the current expression."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from calculator_window import Calculator


class CalculatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = Calculator()
        self.window.show()
        self.addCleanup(self.window.close)

    def test_enter_before_result_copies_once_ready(self):
        with patch.object(self.window.worker, 'evaluate') as evaluate:
            self.window.expression.setText('2 + 3')
            QTest.keyClick(self.window.expression, Qt.Key_Return)
            expression, reply = evaluate.call_args.args
            self.assertEqual(expression, '2 + 3')
            reply({'result': '5'})
        self.assertEqual(self.app.clipboard().text(), '5')
        self.assertTrue(self.window.isVisible())

    def test_edit_cancels_pending_copy_and_invalid_input_keeps_clipboard(self):
        self.app.clipboard().setText('original')
        with patch.object(self.window.worker, 'evaluate'):
            self.window.expression.setText('2 + 3')
            self.window.accept_input()
            self.window.expression.setText('invalid')
            self.assertFalse(self.window.copy_pending)
            self.window.accept_input()
            self.window.loaded({'result': None})
            self.assertFalse(self.window.copy.isEnabled())
            self.assertEqual(self.app.clipboard().text(), 'original')
            self.window.expression.setText('1' * 513)
            self.assertFalse(self.window.timer.isActive())
            self.assertFalse(self.window.copy.isEnabled())


if __name__ == '__main__':
    unittest.main()
