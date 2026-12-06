import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from lumen_i18n import tr
from settings_network_profiles import NetworkProfiles


def profile(id_, **changes):
    row = dict(id=id_, type='wifi', name='Studio <Gäste>', active=False, auto=False, readonly=False)
    return dict(row, **changes)


TARGET = profile('bf74ba16-36e2-48f1-b22f-fce8bc982ba2')
OTHER = profile('ffa5f111-4d51-4d3f-86a3-bf12ca222837')
REVISION = dict(profile=TARGET['id'], path='/synthetic/connection', owner='test', version=31)


class ProfileRemovalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.run = self.enterContext(patch('settings_process.SettingsProcess.run'))
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.page = NetworkProfiles(self.parent)
        self.page.resize(338, 500)
        self.parent.show()
        self.app.processEvents()
        self.assertEqual(self.run.call_args.args[0], ['--list'])

    def reply(self, data):
        self.run.call_args.args[1](data)
        self.app.processEvents()

    def show_target(self, row=TARGET):
        self.reply({'profiles':[row, OTHER]})
        self.assertTrue(self.page.remove_button.isEnabled())
        self.page.remove_button.click()
        self.app.processEvents()
        self.assertEqual(self.run.call_args.args[0], ['--prepare-removal', row['id']])
        return self.page.editor

    def ready(self, row=TARGET):
        self.reply({'profile':{k:row[k] for k in ('id', 'name', 'type')}, 'revision': REVISION})
        self.assertTrue(self.page.editor.remove_button.isEnabled())
        self.assertEqual(self.page.editor.status.text(), tr(
            'Lumen entfernt dieses gespeicherte Netzwerkprofil. Um es später zu nutzen, musst du es erneut einrichten.'))

    def test_cancel_default_only_reads_even_for_identical_names(self):
        for ready in (False, True):
            d = self.show_target()
            self.assertTrue(d.cancel_button.isDefault())
            self.assertFalse(d.remove_button.isDefault())
            self.assertFalse(d.remove_button.isEnabled())
            self.assertIn(TARGET['name'], d.summary.text())
            self.assertIn(tr('WLAN'), d.summary.text())
            self.assertEqual(d.summary.textFormat(), Qt.PlainText)
            self.assertTrue(any(TARGET['id'] in label.text() for label in d.findChildren(QLabel)))
            if ready:
                self.ready()
            self.assertIs(d.focusWidget(), d.cancel_button)
            QTest.keyClick(d, Qt.Key_Return)
            self.assertIsNone(self.page.editor)
            self.page.load()
        self.assertTrue(all(call.args[0][0] in ('--list', '--prepare-removal') for call in self.run.call_args_list))

    def test_explicit_delete_once_bound_revision_and_empty_selection_after_readback(self):
        d = self.show_target()
        self.ready()
        d.remove_button.click()
        d.submit()
        d.reject()
        self.assertIs(self.page.editor, d)
        self.assertFalse(d.cancel_button.isEnabled())
        self.assertEqual(self.run.call_args.args[0], ['--remove', TARGET['id']])
        self.assertEqual(self.run.call_args.kwargs['payload'], {'revision': REVISION})
        self.reply({'removed':True,'id':TARGET['id']})
        self.assertIsNone(self.page.editor)
        self.assertEqual(self.run.call_args.args[0], ['--list'])
        self.reply({'profiles':[OTHER]})
        self.assertEqual(self.page.status.text(), tr('Profil entfernt.'))
        self.assertEqual(self.page.current(), {})
        self.page.remove_profile()
        self.assertEqual(self.run.call_count, 4)

    def test_prepare_rejects_protected_mismatch_or_incomplete_metadata(self):
        for value in ({'error':'protected'}, {'error':'active'}, {'error':'in-use'},
                      {'profile':dict(TARGET, name='Changed'), 'revision': REVISION},
                      {'profile':OTHER, 'revision': REVISION}, {'profile':TARGET}, {}):
            d = self.show_target()
            self.reply(value)
            self.assertFalse(d.remove_button.isEnabled())
            self.assertTrue(d.cancel_button.isEnabled())
            self.assertTrue(d.status.text())
            d.submit()
            d.reject()
            self.assertEqual(self.run.call_args.args[0], ['--list'])
        self.assertTrue(all(c.args[0][0]!='--remove' for c in self.run.call_args_list))

    def test_ineligible_rows_never_launch_helper(self):
        for changes in (dict(active=True), dict(readonly=True), dict(type='bridge'), dict(type='loopback')):
            self.reply({'profiles':[dict(TARGET, **changes)]})
            self.assertFalse(self.page.remove_button.isEnabled())
            self.page.remove_profile()
            self.assertIsNone(self.page.editor)
            self.page.load()
        self.assertTrue(all(c.args[0]==['--list'] for c in self.run.call_args_list))

    def test_failed_uncertain_and_recreated_profile_never_claim_removal(self):
        for result, inventory in [
            ({'error':'denied'}, {'profiles':[TARGET]}), ({'error':'active'}, {'profiles':[dict(TARGET, active=True)]}),
            ({'error':'timeout'}, {'profiles':[OTHER]}), ({'removed':True,'id':OTHER['id']}, {'profiles':[]}),
            ({'removed':True,'id':TARGET['id']}, {'profiles':[TARGET, OTHER]}),
            ({'error':'unknown'}, {'error':'unavailable'}), ({'pending':True, 'id':TARGET['id']}, {'profiles':[TARGET]})
        ]:
            d = self.show_target()
            self.ready()
            d.remove_button.click()
            self.reply(result)
            self.assertEqual(self.run.call_args.args[0], ['--list'])
            self.reply(inventory)
            self.assertNotEqual(self.page.status.text(), tr('Profil entfernt.'))
            self.assertTrue(self.page.status.text())
            self.assertIsNone(self.page.editor)
            self.page.load()
        self.assertEqual(sum(c.args[0][0]=='--remove' for c in self.run.call_args_list), 7)

    def test_complete_action_labels_and_confirmation_at_338_pixels(self):
        d = self.show_target(dict(TARGET, name='Langer Netzwerkprofilname mit mehreren Abschnitten ' * 3))
        self.ready(dict(TARGET, name='Langer Netzwerkprofilname mit mehreren Abschnitten ' * 3))
        d.resize(440, d.sizeHint().height())
        self.app.processEvents()
        d.resize(338, d.height())
        self.app.processEvents()
        self.assertEqual(d.width(), 338)
        self.assertEqual(self.page.width(), 338)
        item = self.page.list.currentItem()
        self.assertIn(item.text(1), item.text(0))
        self.assertIn(item.text(2), item.text(0))
        self.assertFalse(self.page.list.isColumnHidden(3))
        self.assertEqual([a.text() for a in self.page.protocols_button.menu().actions()],
                         [b.text() for b in self.page.protocol_buttons])
        for button in (self.page.connect_button, self.page.edit_button, self.page.remove_button,
                       self.page.protocols_button, d.remove_button, d.cancel_button):
            self.assertTrue(button.isVisible(), button.text())
            self.assertGreaterEqual(button.width(), button.sizeHint().width(), button.text())
            self.assertLessEqual(button.geometry().right(), button.parentWidget().width(), button.text())
        for label in d.findChildren(QLabel):
            if label.wordWrap():
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
