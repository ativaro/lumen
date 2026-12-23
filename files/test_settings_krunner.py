import unittest
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from lumen_i18n import tr
from settings_krunner import KRunnerModules
from test_wait import until


def plugin(key, name, description, enabled=True, locked=''):
    return dict(id=key, name=name, description=description, icon='', enabled=enabled,
                defaultEnabled=True, immutable=bool(locked), lockedReason=locked)


LUMEN = plugin('lumen-runner', 'Lumen', 'Use ai followed by your question')
FILES = plugin('files', 'Files', 'Find <local> documents')
LOCKED = plugin('pinned', 'Favorite', 'Favorite plugin', locked='favorite')


class RunnerModulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        parent = QWidget()
        self.parent = parent
        self.addCleanup(parent.close)
        self.run = self.enterContext(patch('settings_process.SettingsProcess.run'))
        self.dialog = KRunnerModules(parent)
        self.dialog.open()
        self.app.processEvents()
        self.assertEqual(self.run.call_args.args[0], ['--list'])

    def reply(self, value):
        self.run.call_args.args[1](value)
        self.app.processEvents()

    def test_load_cancel_has_no_side_effect(self):
        d = self.dialog
        self.assertFalse(d.toggle.isEnabled())
        QTest.keyClicks(d.search, 'Lumen')
        self.assertEqual(d.search.text(), 'Lumen')
        with patch.object(d.worker, 'cancel') as cancel:
            QTest.keyClick(d, Qt.Key_Escape)
            cancel.assert_called_once_with()
        self.assertFalse(d.isVisible())
        self.assertEqual(self.run.call_count, 1)

    def test_filter_keyboard_toggle_and_authoritative_readback(self):
        d = self.dialog
        self.reply({'modules': [LUMEN, FILES]})
        QTest.keyClicks(d.search, 'followed')
        self.assertEqual(d.current_id(), 'lumen-runner')
        self.assertEqual(d.detail.text(), LUMEN['description'])
        QTest.keyClick(d.search, Qt.Key_Return)
        self.assertEqual(self.run.call_count, 1)
        d.toggle.setFocus()
        QTest.keyClick(d.toggle, Qt.Key_Space)
        self.assertEqual(self.run.call_args.args[0], ['--set', 'lumen-runner', 'true', 'false'])
        self.assertFalse(d.toggle.isEnabled())
        d.reject()
        self.assertTrue(d.isVisible())
        self.reply({'modules': [dict(LUMEN, enabled=False), FILES]})
        self.assertEqual(d.current_id(), 'lumen-runner')
        self.assertEqual(d.plugins.currentItem().text(1), tr('Aus'))
        self.assertEqual(d.toggle.text(), tr('Einschalten'))
        self.assertEqual(d.status.text(), tr('„{0}“ ist ausgeschaltet.', 'Lumen'))
        d.toggle.click()
        self.assertEqual(self.run.call_args.args[0], ['--set', 'lumen-runner', 'false', 'true'])

    def test_stale_or_lost_reply_reads_once_and_cannot_replay_an_old_selection(self):
        d = self.dialog
        self.reply({'modules': [LUMEN, FILES]})
        d.search.setText('Lumen')
        d.toggle.click()
        self.reply({'error':'stale'})
        self.assertEqual(self.run.call_args.args[0], ['--list'])
        self.assertFalse(d.toggle.isEnabled())
        self.reply({'modules': [FILES]})
        self.assertIsNone(d.current_id())
        d.toggle.click()
        self.assertEqual([call.args[0][0] for call in self.run.call_args_list], ['--list', '--set', '--list'])
        self.assertIn(tr('Der Status wurde inzwischen geändert. Prüfe die aktuelle Auswahl.'), d.status.text())

    def test_mismatched_success_snapshot_and_unavailable_catalogue_need_refetch(self):
        d = self.dialog
        self.reply({'modules': [LUMEN]})
        d.toggle.click()
        self.reply({'modules': [LUMEN]})
        self.assertEqual(self.run.call_args.args[0], ['--list'])
        self.reply({})
        self.assertFalse(d.toggle.isEnabled())
        self.assertTrue(d.refresh.isEnabled())
        self.assertTrue(d.expert.isEnabled())
        d.refresh.click()
        self.reply({'modules': [dict(LUMEN, enabled=False)]})
        self.assertEqual(d.plugins.currentItem().text(1), tr('Aus'))
        self.assertTrue(d.toggle.isEnabled())
        self.assertEqual(self.run.call_count, 4)

    def test_favorite_policy_and_readonly_without_writes(self):
        d = self.dialog
        for reason, expected in (
            ('favorite', 'Um dieses Modul umzuschalten, entferne es zuerst in den KDE-Einstellungen aus den Favoriten.'),
            ('policy', 'Der Status wird vom System vorgegeben.'),
            ('read-only', 'Diese Einstellung ist schreibgeschützt.')):
            with self.subTest(reason=reason):
                self.reply({'modules':[dict(LOCKED, lockedReason=reason)]})
                self.assertEqual(d.detail.text(), LOCKED['description'] + '\n' + tr(expected))
                self.assertFalse(d.toggle.isEnabled())
                d.toggle.click()
                d.refresh.click()
        self.assertTrue(all(c.args[0]==['--list'] for c in self.run.call_args_list))

    def test_success_only_applies_to_its_own_selection(self):
        d = self.dialog
        self.reply({'modules': [LUMEN, FILES]})
        d.search.setText('Lumen')
        d.toggle.click()
        self.reply({'modules': [dict(LUMEN, enabled=False), FILES]})
        self.assertIn('Lumen', d.status.text())
        d.search.setText('Files')
        self.assertEqual(d.current_id(), 'files')
        self.assertFalse(d.status.isVisible())

    def test_duplicate_names_plaintext_and_filtered_empty_state(self):
        d = self.dialog
        self.reply({'modules':[FILES, dict(FILES,id='shared',description='<Local folder>')]})
        self.assertNotEqual(d.plugins.topLevelItem(0).text(0), d.plugins.topLevelItem(1).text(0))
        d.search.setText('shared')
        self.assertEqual(d.current_id(), 'shared')
        self.assertEqual(d.detail.text(), '<Local folder>')
        self.assertEqual(d.detail.textFormat(), Qt.PlainText)
        d.search.setText('not a plugin')
        self.assertFalse(d.toggle.isEnabled())
        self.assertEqual(d.status.text(), tr('Keine passenden Module gefunden.'))
        d.search.clear()
        d.refresh.click()
        self.reply({'modules':[]})
        self.assertFalse(d.toggle.isEnabled())
        self.assertEqual(d.status.text(), tr('Keine KRunner-Module installiert.'))

    def test_advanced_route_remains_available_without_helper(self):
        d = self.dialog
        self.reply({})
        with patch('settings_krunner.QProcess.startDetached', return_value=(False, 0)) as start:
            d.expert.click()
            start.assert_called_once_with('kcmshell6',['kcm_plasmasearch'])
        self.assertTrue(d.status.isVisible())
        self.assertFalse(d.toggle.isEnabled())
        self.assertTrue(d.close_button.isEnabled())

    def test_footer_wraps_before_a_long_button_can_widen_the_dialog(self):
        d = self.dialog
        d.expert.setText('Erweiterte KDE-Einstellungen und Favoriten …')
        self.reply({'modules': [LUMEN]})
        d.resize(338, 510)
        self.app.processEvents()
        self.assertEqual(d.width(), 338)
        self.assertLess(d.expert.geometry().bottom(), d.close_button.geometry().top())
        self.assertGreaterEqual(d.expert.width(), d.expert.sizeHint().width())

    def test_keyboard_can_pin_enabled_mod_and_remove_it_without_toggling(self):
        d = self.dialog
        rows = [FILES, LUMEN, LOCKED]
        self.reply(dict(modules=rows, favorites=['pinned'], favoritesWritable=True))
        d.search.setText('Lumen')
        menu = d.favorite.menu()
        def choose_first():
            if not menu.activeAction():
                QTest.keyClick(menu, Qt.Key_Down)
            QTest.keyClick(menu, Qt.Key_Return)
        d.favorite.setFocus()
        QTimer.singleShot(5, choose_first)
        QTest.keyClick(d.favorite, Qt.Key_Space)
        until(lambda: self.run.call_args.args[0] != ['--list'])
        self.assertEqual(self.run.call_args.args[0], ['--favorite','lumen-runner','add','["pinned"]'])
        self.assertFalse(d.favorite.isEnabled())
        self.reply(dict(modules=[FILES, dict(LUMEN, immutable=True, lockedReason='favorite'), LOCKED],
                        favorites=['pinned', 'lumen-runner'], favoritesWritable=True))
        self.assertEqual(d.current_id(), 'lumen-runner')
        self.assertEqual(d.plugins.currentItem().text(2), '2')
        self.assertEqual(d.search.text(), 'Lumen')
        self.assertTrue(d.favorite_actions['up'].isEnabled())
        self.assertFalse(d.favorite_actions['down'].isEnabled())
        self.assertFalse(d.toggle.isEnabled())
        d.favorite_actions['remove'].trigger()
        self.assertEqual(self.run.call_args.args[0], ['--favorite','lumen-runner','remove','["pinned","lumen-runner"]'])
        self.reply(dict(modules=rows, favorites=['pinned'], favoritesWritable=True))
        self.assertTrue(d.toggle.isEnabled())
        self.assertEqual(d.plugins.currentItem().text(1), tr('Ein'))
        self.assertEqual(d.status.text(), tr('Favoriten gespeichert.'))

    def test_priority_between_installed_modules_preserves_unknown_slots_under_filter(self):
        d = self.dialog
        rows = [LUMEN, FILES, LOCKED]
        order = ['orphan', 'pinned', 'unbekännt', 'lumen-runner', 'orphan']
        self.reply(dict(modules=rows, favorites=order, favoritesWritable=True))
        self.assertEqual([d.plugins.topLevelItem(i).text(2) for i in range(3)], ['1', '2', ''])
        d.search.setText('Lumen')
        self.assertTrue(d.favorite_actions['up'].isEnabled())
        d.favorite_actions['up'].trigger()
        self.assertEqual(self.run.call_args.args[0],
            ['--favorite','lumen-runner','up','["orphan","pinned","unbekännt","lumen-runner","orphan"]'])
        self.reply(dict(modules=rows, favorites=['orphan', 'lumen-runner', 'unbekännt', 'pinned', 'orphan'],
                        favoritesWritable=True))
        self.assertEqual(d.plugins.currentItem().text(2), '1')
        self.assertFalse(d.favorite_actions['up'].isEnabled())
        self.assertTrue(d.favorite_actions['down'].isEnabled())
        d.search.clear()
        self.assertEqual([d.plugins.topLevelItem(i).data(0, Qt.UserRole) for i in range(3)],
                         ['lumen-runner', 'pinned', 'files'])

    def test_narrow_priority_feedback_shares_space_and_restores_selection_details(self):
        d = self.dialog
        rows = [plugin(str(i), 'Module ' + str(i), 'Description', locked='favorite') for i in range(12)]
        order = [r['id'] for r in rows]
        self.reply(dict(modules=rows, favorites=order, favoritesWritable=True))
        d.resize(338, 500)
        self.app.processEvents()
        d.search.setText('Module 11')
        d.favorite_actions['up'].trigger()
        order[-1], order[-2] = order[-2], order[-1]
        self.reply(dict(modules=rows, favorites=order, favoritesWritable=True))
        self.assertTrue(d.status.isVisible())
        self.assertFalse(d.detail.isVisible())
        d.search.clear()
        self.app.processEvents()
        self.assertEqual(d.current_id(), '11')
        self.assertTrue(d.plugins.viewport().rect().contains(d.plugins.visualItemRect(d.plugins.currentItem()).center()))
        d.feedback_timer.start(1)
        self.assertTrue(until(lambda: not d.status.isVisible()))
        self.assertTrue(d.detail.isVisible())
        self.assertIn('Description', d.detail.text())
        self.assertEqual(d.width(), 338)

    def test_legacy_malformed_locked_disabled_and_ambiguous_favorites(self):
        d = self.dialog
        rows = [dict(LUMEN, enabled=False), FILES, LOCKED]
        for metadata in ({}, {'favorites': 'wrong', 'favoritesWritable': True},
                         {'favorites': [], 'favoritesWritable': 1}):
            self.reply(dict(modules=rows, **metadata))
            self.assertTrue(d.favorite.isHidden())
            self.assertTrue(d.plugins.isColumnHidden(2))
            d.change_favorite('add')
            d.refresh.click()
        self.reply(dict(modules=rows, favorites=['pinned','files'], favoritesWritable=False))
        self.assertFalse(d.favorite.isEnabled())
        self.assertIn(tr('Die Favoritenliste ist schreibgeschützt.'), d.detail.text())
        d.change_favorite('remove')
        d.refresh.click()
        self.reply(dict(modules=rows, favorites=['pinned','pinned','files'], favoritesWritable=True))
        self.assertFalse(d.favorite_actions['remove'].isEnabled())
        d.change_favorite('remove')
        d.search.setText('Files')
        self.assertFalse(d.favorite_actions['up'].isEnabled())
        d.change_favorite('up')
        d.search.setText('Lumen')
        self.assertFalse(d.favorite_actions['add'].isEnabled())
        d.change_favorite('add')
        self.assertTrue(all(c.args[0] == ['--list'] for c in self.run.call_args_list))

    def test_uncertain_favorites_readback_refetches_and_never_confirms_or_replays(self):
        d = self.dialog
        snapshot = dict(modules=[FILES, LUMEN], favorites=['missing','lumen-runner'], favoritesWritable=True)
        self.reply(snapshot)
        d.favorite_actions['remove'].trigger()
        self.reply(dict(snapshot, favorites=[]))
        self.assertEqual(self.run.call_args.args[0], ['--list'])
        self.reply(snapshot)
        self.assertEqual(d.status.text(), tr('Die Änderung konnte nicht bestätigt werden.'))
        d.favorite_actions['remove'].trigger()
        self.reply({'error':'stale'})
        self.reply(dict(modules=[FILES], favorites=['missing'], favoritesWritable=True))
        self.assertEqual(d.status.text(), tr('Die Favoriten wurden inzwischen geändert. Prüfe die aktuelle Reihenfolge.'))
        self.assertIsNone(d.current_id())
        self.assertEqual([c.args[0][0] for c in self.run.call_args_list],
                         ['--list', '--favorite', '--list', '--favorite', '--list'])
