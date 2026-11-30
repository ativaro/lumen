import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog
from settings_keyboard_layouts import KeyboardLayouts, LayoutPicker


class KeyboardLayoutsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.page = KeyboardLayouts(None)
        self.addCleanup(self.dispose)
        self.job = self.enterContext(patch.object(self.page.worker, 'run'))
        self.enterContext(patch.object(self.page.live_worker, 'run'))
        self.state = dict(layouts=['us','ch'], variants=['','fr'], labels=['Custom'], locked=[], system=False)
        self.rows = [['us','','English (US)'], ['ch','fr','French (Switzerland)']]
        self.live = dict(owner=':1.21', rows=[['us','Custom','English (US)'], ['ch','','French (Switzerland)']], index=0)
        self.page.show()
        self.reply()

    def dispose(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def reply(self):
        self.job.call_args.args[1](dict(state=self.state, catalog=self.rows, live=self.live))

    def test_edit_preserves_identity_and_switch_targets_live_order(self):
        w=self.page
        w.list.setCurrentRow(1)
        w.actions['up'].click()
        self.assertEqual(w.order, [1, 0])
        self.assertIn('Custom', w.list.item(1).text())
        w.switch(1)
        self.assertEqual(self.job.call_args.kwargs['payload'], dict(before=self.live, index=1))
        self.job.call_args.args[1]({'live':dict(self.live, index=1)})
        self.assertEqual(w.order, [1,0])
        w.actions['save'].click()
        self.assertEqual(self.job.call_args.kwargs['payload'], dict(before=self.state,order=[1,0]))
        self.job.call_args.args[1]({'error':'changed'})
        self.reply()
        self.assertFalse(w.dirty())

    def test_first_add_retains_an_identifiable_system_layout(self):
        w=self.page
        self.state.update(layouts=[], variants=[], labels=[])
        self.live.update(rows=[['','','English (US)']])
        w.load();self.reply()
        with patch.object(LayoutPicker,'exec',return_value=QDialog.Accepted): w.add()
        self.assertEqual(w.order,[{'id':'us','variant':''},{'id':'ch','variant':'fr'}])
        w.order.clear()
        w.names['other',''] = w.translate_layout('English (US)')
        self.assertEqual(w.inherited(),[])

    def test_picker_prefers_explicit_layout_and_variant_codes(self):
        catalog = {('fr', 'bre'): 'Bretonisch (Frankreich)', ('ch', 'fr'): 'Französisch (Schweiz)',
                   ('de', ''): 'Deutsch', ('de', 'neo'): 'Deutsch (Neo)'}
        picker = LayoutPicker(self.page, catalog, set())
        for query, pair in [('ch fr', ('ch', 'fr')), ('de', ('de', '')), ('neo', ('de', 'neo'))]:
            picker.search.setText(query)
            self.assertEqual(tuple(picker.results.currentItem().data(Qt.UserRole)), pair)

    def test_central_policy_and_session_loss(self):
        w=self.page
        self.state['system']=True
        self.live=None
        w.load();self.reply()
        self.assertFalse(w.actions['add'].isEnabled())
        self.assertFalse(w.actions['save'].isEnabled())
        self.assertFalse(w.active.isEnabled())
        self.assertTrue(w.actions['reload'].isEnabled())
