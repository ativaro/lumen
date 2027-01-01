"""Settings navigation with a synthetic pairing. No service, launcher or browser actions."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QScrollArea
from appearance import DEFAULT_DESIGN, apply_design
import lumen_connect_gui as gui
from settings_destinations import matching_pages, requested_page
from settings_dialog import SettingsDialog
from settings_navigation import help_paths
from sync_overview import SyncOverview
from test_settings_navigation import SettingsFixture, clipped_texts


PANORAMA_THEMES = ('glass', 'graphite', 'atelier', 'midnight')
READ_CONFIG = gui.client.read_config


DEVICE = 'aaaaaaaa-1111-2222-3333-444444444444'
SERVER = 'https://synthetic.invalid:9443'
CONFIG = dict(server=SERVER, device_id=DEVICE)
STATUS = dict(name='Demo', capabilities=['tasks', 'system_read'], tasks=[
    dict(title='Private example', state='running', target='server'),
    dict(title='Held example', state='waiting_approval', target='server'),
    dict(title='Parts example', state='waiting_approval', target='server', waits_for_part=True),
    dict(title='Asking example', state='waiting_approval', target='server', waits_for_part=False),
    dict(title='Provider example', state='queued', target='server', waits_for_part=False,
         engine_trace=dict(provider=dict(state='waiting')))], memory=None, backup=None)


def settle(panel):
    if panel.worker:
        assert panel.worker.wait(2000)
    QApplication.processEvents()


def assert_buttons_unclipped(case, container, buttons, *, full_width=()):
    full = set(full_width)
    for btn in buttons:
        if not btn.isVisible():
            continue
        top_left = btn.mapTo(container, btn.rect().topLeft())
        bottom_right = btn.mapTo(container, btn.rect().bottomRight())
        case.assertGreaterEqual(top_left.x(), 0, btn.text() or btn.accessibleName())
        case.assertLess(bottom_right.x(), container.width(), btn.text() or btn.accessibleName())
        if btn in full:
            case.assertGreaterEqual(btn.width(), btn.sizeHint().width(), btn.text() or btn.accessibleName())
        else:
            case.assertGreaterEqual(btn.width(), btn.minimumSizeHint().width(), btn.text() or btn.accessibleName())


class WindowIdentity(unittest.TestCase):
    def test_only_the_main_launcher_claims_lumen_windows(self):
        entries = Path(__file__).resolve().parents[1] / 'data' / 'applications'
        self.assertEqual([entry.name for entry in entries.glob('*.desktop')
                          if 'startupwmclass=lumen' in entry.read_text().lower().splitlines()], ['lumen.desktop'])

    def test_settings_uses_the_installed_lumen_identity(self):
        import settings_dialog
        with patch('app.create_app') as create, patch('lumen_activation.SingleWindow'):
            settings_dialog.main()
            create.return_value.setDesktopFileName.assert_called_once_with('lumen')

    def test_connector_uses_its_status_window_launcher(self):
        with patch.object(gui, 'QApplication') as create, patch('appearance.apply_design'), \
                patch.object(gui, 'PairingDialog'), patch('sys.argv', ['lumen-server-connect']):
            gui.main()
            create.return_value.setDesktopFileName.assert_called_once_with('lumen-server-connect')


class ConnectionPaths(SettingsFixture):
    def setUp(self):
        super().setUp()
        self.read = self.enterContext(patch.object(gui.client, 'read_config', return_value=CONFIG))
        self.request = self.enterContext(patch.object(gui.client, 'request', return_value=STATUS))
        self.enterContext(patch.object(gui.client, 'system_access_allowed', return_value=True))
        self.initialize = self.enterContext(patch.object(gui.client, 'initialize_system_access'))
        self.enterContext(patch.object(SyncOverview, 'refresh'))
        self.addCleanup(settle, self.dialog.connection)
        self.dialog.show()
        self.app.processEvents()

    def test_paired_only_has_a_guarded_account_link_and_no_management_target(self):
        self.request.return_value = dict(STATUS, name='Verwalter', account_role='admin', can_create=True)
        d = self.dialog
        d.open_page(d.server_page)
        view = d.connection
        settle(view)
        self.assertTrue(view.role.isHidden() and view.role_title.isHidden())
        self.assertTrue(view.grants.isVisible())
        self.assertEqual(view.account.text(), 'Konto im Browser öffnen')
        self.assertTrue(view.account.isVisible())
        with patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
            view.account.click()
            self.assertEqual(browser.call_args.args[0].toString(), SERVER + '/?app=settings&section=general')
            self.read.return_value = dict(CONFIG, device_id='bbbbbbbb-1111-2222-3333-444444444444')
            view.account.click()
            self.assertEqual(browser.call_count, 1)
        for term in ('Personen und Rollen', 'People and roles'):
            self.assertFalse(matching_pages(term))
            d.nav_search.setText(term)
            self.assertFalse(d.navigation.hits)
        self.assertTrue(all(c.args[1:] == ('/bridge/connection',) for c in self.request.call_args_list))
        self.initialize.assert_not_called()

    def test_keyboard_and_global_search_open_local_dialogs_only_on_activation(self):
        d = self.dialog
        self.request.assert_not_called()
        self.assertEqual(help_paths()['devices_and_pairing'],
                         ['Einstellungen', 'Verbindungen und Geräte', 'Serververbindung'])
        for term, command in [('Programme', 'server-programs'), ('Befehle', 'computer')]:
            with patch.object(gui.ConnectionPanel, 'open_chooser') as choose:
                QTest.keyClick(d, Qt.Key_F, Qt.ControlModifier)
                self.assertTrue(d.nav_search.hasFocus())
                QTest.keyClicks(d.nav_search, term)
                self.assertIn('Serververbindung', d.navigation.results.item(0).text())
                choose.assert_not_called()
                QTest.keyClick(d.nav_search, Qt.Key_Return)
                settle(d.connection)
                self.assertEqual(d.stack.currentIndex(), d.server_page)
                self.assertEqual(choose.call_args.args[1], command)
                self.assertEqual(choose.call_count, 1)
                flag = matching_pages(term)[0][1]
                self.assertEqual(requested_page(d, [flag]), d.server_page)
                d.open_destination([flag])
                self.assertEqual(choose.call_count, 2)
                d.navigation.back.click()
                self.assertEqual(d.navigation.view, ('category', 2))
        self.initialize.assert_not_called()
        self.assertEqual(matching_pages('Abgleich')[0][1], '--sync')
        self.assertEqual(matching_pages('Serververbindung')[0][1], '--server-connection')
        self.assertEqual(self.settings.allKeys(), [])

    def test_one_sync_destination_including_pairing_and_standalone_window(self):
        d = self.dialog
        d.open_page(d.server_page)
        settle(d.connection)
        self.assertEqual(len(d.findChildren(SyncOverview)), 1)
        d.connection.sync_button.click()
        self.assertEqual(d.stack.currentIndex(), requested_page(d, ['--sync']))
        self.assertTrue(d.stack.currentWidget().findChild(SyncOverview).isVisible())
        with patch('PySide6.QtCore.QProcess.startDetached', return_value=(True, 1)) as start:
            other = gui.ConnectionDialog()
            settle(other.panel)
            other.panel.sync_button.click()
            self.assertEqual(start.call_args.args[1], ['--sync'])
            pairing = gui.PairingDialog('')
            pairing.connected(dict(watching=True))
            self.assertIn('Verbindungen und Geräte → Lokaler Datenabgleich', pairing.status.text())
            pairing.approve.click()
            pairing.close()
            self.assertEqual(start.call_count, 2)
            self.assertEqual(start.call_args.args[1], ["--sync"])
            other.close()

    def test_links_follow_displayed_connection_and_clear_after_disconnect(self):
        d = self.dialog
        d.open_page(d.server_page)
        view = d.connection
        settle(view)
        self.assertIn(DEVICE, view.identity.text())
        self.assertIn('Demo', view.status.text())
        self.assertIn('Private example', view.sections['tasks'].text())
        # An older server says only the state, which also stands for a wait for subtasks.
        for line in ('Held example\nWartet auf Erlaubnis oder Teilaufträge · Server', 'Parts example\nWartet, bis die Arbeit fertig ist · Server',
                     'Asking example\nWartet auf Erlaubnis · Server', 'Provider example\nWartet auf das Modell · Server'):
            self.assertIn(line, view.sections['tasks'].text())
        d.nav_search.setText('Private example')
        self.assertFalse(d.navigation.hits)
        d.nav_search.clear()
        settle(view)
        with patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
            actions = view.browser.menu().actions()
            self.assertEqual([a.text() for a in actions], ['Geräte', 'Dienstzugänge', 'Gerätesicherungen', 'Startseite'])
            for action in actions:
                action.trigger()
            self.assertEqual([c.args[0].toString() for c in browser.call_args_list], [
                SERVER + '/?app=devices&device=' + DEVICE, SERVER + '/?app=settings&section=connections',
                SERVER + '/?app=backups', SERVER])
            self.read.return_value = dict(CONFIG, server='https://other.invalid')
            actions[0].trigger()
            self.assertEqual(browser.call_count, 4)
        self.read.return_value = CONFIG
        with patch.object(gui.client, 'disconnect') as disconnect:
            for proceed in (False, True):
                def answer(box):
                    self.assertIn('„Befehle auf diesem Rechner“', box.informativeText())
                    self.assertIn('setz den Haken nach dem Wiederherstellen neu', box.informativeText())
                    self.assertNotIn('Lumen an diesem Rechner', box.informativeText())
                    self.assertEqual(box.defaultButton().text(), 'Abbrechen')
                    next(b for b in box.buttons() if (b == box.defaultButton()) != proceed).click()
                with patch.object(QMessageBox, 'exec', answer):
                    view.disconnect_button.click()
                    settle(view)
                    settle(view)
                self.assertEqual(disconnect.call_count, int(proceed))
        self.assertFalse(view.browser.isEnabled())
        self.assertFalse(view.programs.isEnabled())
        self.assertFalse(view.computer.isEnabled())
        self.assertTrue(all(not label.text() for label in view.sections.values()))

    def test_an_unreadable_connection_is_named_and_set_aside_only_on_her_click(self):
        root = Path(self.tmp.name) / 'pairing'
        root.mkdir()
        broken = root / 'connection.json'
        broken.write_bytes(b'{"server": \xff')
        answers = {'pairing.read': {'failed': 'unusable'}, 'kept.forget': {'ok': True}, 'launcher.count': {}}
        with patch.object(gui.client, 'ROOT', root), patch.object(gui.client, 'CONFIG', broken), \
                patch.object(gui.client, 'DEFAULT_CONFIG', broken), \
                patch.object(gui.client.lumen_service, 'ask', side_effect=lambda request, **_: answers[request['op']]), \
                patch.object(gui.client, 'stop_computer') as stop:
            self.read.side_effect = READ_CONFIG
            d = self.dialog
            d.open_page(d.server_page)
            view = d.connection
            settle(view)
            self.assertIn('nicht lesen', view.status.text())
            self.assertIn('Verbindung trennen', view.identity.text())
            self.assertTrue(view.disconnect_button.isEnabled())
            for proceed, moved in ((False, False), (True, True)):
                def answer(box):
                    wanted = QMessageBox.AcceptRole if proceed else QMessageBox.RejectRole
                    next(b for b in box.buttons() if box.buttonRole(b) == wanted).click()
                with patch.object(QMessageBox, 'exec', answer):
                    view.disconnect_button.click()
                settle(view)
                QApplication.processEvents()
                self.assertEqual(broken.exists(), not moved)
            self.assertEqual((root / 'unreadable-connection.json').read_bytes(), b'{"server": \xff')
            stop.assert_called_once_with()
            self.assertEqual(view.identity.text(), 'Verbindung getrennt')
            self.assertFalse(view.disconnect_button.isEnabled())

    def test_offline_local_opt_out_and_missing_dialog(self):
        with tempfile.TemporaryDirectory() as path, patch.object(gui, 'desktop_files', Path(path)):
            Path(path, 'computer_dialog.py').touch()
            self.request.side_effect = OSError('offline')
            with patch.object(gui.client, 'set_system_access') as system:
                window = gui.ConnectionDialog()
                view = window.panel
                settle(view)
                self.assertIsNone(view.programs)
                self.assertTrue(view.computer.isEnabled())
                self.assertIn('nicht erreichbar', view.status.text())
                view.system_access_button.click()
                settle(view)
                settle(view)
                system.assert_called_once_with(False)
                self.read.side_effect = FileNotFoundError()
                view.refresh()
                self.assertFalse(view.computer.isEnabled())
                self.assertFalse(view.browser.isEnabled())
                self.assertIn('Noch nicht verbunden', view.identity.text())
                window.close()

    def test_compact_connection_and_search(self):
        d = self.dialog
        d.resize(390, 760)
        d.open_page(d.server_page)
        settle(d.connection)
        self.assertEqual(d.width(), 390)
        self.assertTrue(d.navigation.groups.isVisible())
        self.assertEqual(d.stack.currentWidget().horizontalScrollBar().maximum(), 0)
        d.nav_search.setText('Server')
        d.navigation.results.setFocus()
        QTest.keyClick(d.navigation.results, Qt.Key_Down)
        self.assertEqual(d.navigation.results.currentRow(), 1)
        QTest.keyClick(d.navigation.results, Qt.Key_Escape)
        self.assertEqual(d.nav_search.text(), '')
        self.assertTrue(d.connection.isVisible())
        settle(d.connection)

    def test_escape_after_opening_result_keeps_dialog_close_shortcut(self):
        d = self.dialog
        d.nav_search.setText('Serververbindung')
        QTest.keyClick(d.nav_search, Qt.Key_Return)
        settle(d.connection)
        self.assertTrue(d.connection.isVisible())
        QTest.keyClick(d.navigation.back, Qt.Key_Escape)
        self.assertFalse(d.isVisible())

    def test_browser_shortcuts_are_not_activated_by_typing_or_back(self):
        d = self.dialog
        with patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
            for term, path in [('Dienstzugänge', '/?app=settings&section=connections'),
                               ('Gerätesicherungen', '/?app=backups')]:
                d.nav_search.setText(term)
                browser.assert_not_called()
                QTest.keyClick(d.nav_search, Qt.Key_Return)
                browser.assert_called_once()
                self.assertEqual(browser.call_args.args[0].toString(), SERVER + path)
                browser.reset_mock()

    def test_extensions_link_uses_guarded_server_page(self):
        d = self.dialog
        with patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
            d.open_page(d.mcp_page)
            d.server_extensions_button.click()
            self.assertEqual(browser.call_count, 1)
            self.assertEqual(browser.call_args.args[0].toString(), SERVER + '/?app=settings&section=extensions')

            self.read.side_effect = FileNotFoundError()
            d.server_extensions_button.click()
            self.assertEqual(browser.call_count, 1)
            self.assertIn('Browserziel nicht geöffnet', d.status.text())

            self.read.side_effect = None
            self.read.return_value = CONFIG
            d.open_page(d.server_page)
            settle(d.connection)
            d.open_page(d.mcp_page)
            d.server_extensions_button.click()
            self.assertEqual(browser.call_count, 2)
            self.assertEqual(browser.call_args.args[0].toString(), SERVER + '/?app=settings&section=extensions')

            for change in (
                dict(server='https://other.invalid'),
                dict(device_id='bbbbbbbb-1111-2222-3333-444444444444'),
                dict(token='changed-token'),
            ):
                with self.subTest(change=change):
                    self.read.return_value = dict(CONFIG, **change)
                    d.server_extensions_button.click()
                    self.assertEqual(browser.call_count, 2)
                    self.assertIn('Browserziel nicht geöffnet', d.status.text())

    def test_connection_shows_every_text_at_390px_in_every_theme_and_language(self):
        previous = self.app.property('lumenDesign') or DEFAULT_DESIGN
        self.addCleanup(apply_design, self.app, previous)
        for language in ('de', 'en'):
            with patch('lumen_i18n.language', return_value=language):
                d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
                self.addCleanup(d.deleteLater)
                self.addCleanup(d.close)
                self.addCleanup(settle, d.connection)
                d.resize(390, 760); d.show(); d.open_page(d.server_page)
                settle(d.connection)
                standalone = gui.ConnectionDialog()
                self.addCleanup(standalone.close)
                standalone.resize(390, 760); standalone.show()
                settle(standalone.panel)
                for theme in PANORAMA_THEMES:
                    apply_design(self.app, theme)
                    for _ in range(3):
                        QTest.qWait(30); self.app.processEvents()
                    with self.subTest(language=language, theme=theme, window='page'):
                        self.assertEqual(d.stack.currentWidget().horizontalScrollBar().maximum(), 0)
                        self.assertEqual(clipped_texts(d.connection), [])
                    with self.subTest(language=language, theme=theme, window='dialog'):
                        self.assertEqual(clipped_texts(standalone.panel), [])

    def test_english_connection_and_extensions_page(self):
        with patch('lumen_i18n.language', return_value='en'):
            d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
            self.addCleanup(d.deleteLater)
            self.addCleanup(d.close)
            self.addCleanup(settle, d.connection)
            d.resize(390, 760)
            d.show()
            d.open_page(d.server_page)
            view = d.connection
            settle(view)
            QTest.qWait(30)
            self.app.processEvents()
            self.assertEqual(d.width(), 390)
            self.assertEqual(d.stack.currentWidget().horizontalScrollBar().maximum(), 0)
            assert_buttons_unclipped(
                self, d.stack.currentWidget().viewport(), view.findChildren(QPushButton),
                full_width=(view.account, view.refresh_button, view.browser, view.disconnect_button),
            )
            self.assertEqual(d.nav.currentItem().text(), 'Connections and devices')
            self.assertEqual(d.page_info[d.server_page]['title'], 'Server connection')
            self.assertTrue(view.role.isHidden() and view.role_title.isHidden())
            self.assertIn('device permissions', view.grants.text())
            self.assertEqual(view.account.text(), 'Open account in browser')
            self.assertIn('Programs for Lumen', view.programs.accessibleName())
            self.assertIn('Commands on this computer', view.computer.accessibleName())
            self.assertEqual(view.system_access_button.text(), 'Automatic system queries')
            self.assertIn('Local data sync', view.sync_button.accessibleName())
            self.assertEqual(view.refresh_button.text(), 'Refresh')
            self.assertEqual(view.browser.text(), 'Manage in browser')
            self.assertEqual([a.text() for a in view.browser.menu().actions()],
                             ['Devices', 'Service access', 'Device backups', 'Home page'])
            self.assertEqual(view.disconnect_button.text(), 'Disconnect')
            def cancel_disconnect(box):
                self.assertEqual(box.windowTitle(), 'Lumen · Disconnect')
                self.assertEqual(box.defaultButton().text(), 'Cancel')
                self.assertIn('“Commands on this computer” is turned off and running commands end.', box.informativeText())
                self.assertIn('tick its box again after restoring the connection', box.informativeText())
                self.assertNotIn('Lumen on this computer', box.informativeText())
                self.assertNotIn('Lumen an diesem Rechner', box.informativeText())
                box.defaultButton().click()
            with patch.object(QMessageBox, 'exec', cancel_disconnect), patch.object(gui.client, 'disconnect') as disconnect:
                view.disconnect_button.click()
                settle(view)
                disconnect.assert_not_called()
            d.open_page(d.mcp_page)
            self.assertEqual(d.server_extensions_button.text(), 'Open server capabilities in browser')
            with patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
                self.read.return_value = dict(CONFIG, server='https://other.invalid')
                d.server_extensions_button.click()
                browser.assert_not_called()
                self.assertIn('Could not open the browser page', d.status.text())

    def test_narrow_connection_in_all_four_panorama_themes_without_clipped_buttons(self):
        previous = self.app.property('lumenDesign') or DEFAULT_DESIGN
        self.addCleanup(apply_design, self.app, previous)
        d = self.dialog
        d.resize(390, 760)
        d.open_page(d.server_page)
        settle(d.connection)
        for theme in PANORAMA_THEMES:
            with self.subTest(theme=theme):
                apply_design(self.app, theme)
                self.assertEqual(self.app.property('lumenDesign'), theme)
                d.resize(390, 760)
                QTest.qWait(30)
                self.app.processEvents()
                self.assertEqual(d.width(), 390)
                page_area = d.stack.currentWidget()
                self.assertEqual(page_area.horizontalScrollBar().maximum(), 0)
                viewport = page_area.viewport()
                panel_buttons = d.connection.findChildren(QPushButton)
                assert_buttons_unclipped(
                    self, viewport, panel_buttons,
                    full_width=(d.connection.account, d.connection.refresh_button,
                                d.connection.browser, d.connection.disconnect_button),
                )
                footer_buttons = [b for b in d.findChildren(QPushButton) if b.parent() is d]
                assert_buttons_unclipped(self, d, footer_buttons, full_width=footer_buttons)
                standalone = gui.ConnectionDialog()
                try:
                    standalone.resize(390, 760)
                    standalone.show()
                    settle(standalone.panel)
                    QTest.qWait(30)
                    self.app.processEvents()
                    self.assertEqual(standalone.width(), 390)
                    standalone_buttons = standalone.panel.findChildren(QPushButton)
                    assert_buttons_unclipped(
                        self, standalone, standalone_buttons,
                        full_width=(standalone.panel.account, standalone.panel.refresh_button,
                                    standalone.panel.browser, standalone.panel.disconnect_button),
                    )
                    close_buttons = [b for b in standalone.findChildren(QPushButton) if b.parent() is standalone]
                    assert_buttons_unclipped(self, standalone, close_buttons, full_width=close_buttons)
                finally:
                    settle(standalone.panel)
                    standalone.close()


class LocalChoosers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_replacement_requires_confirmation_and_web_reconnection(self):
        import program_dialog as programs
        item = dict(id='one', name='Example', command='example', args=[], env={})
        for proceed in (False, True):
            dialog = programs.Programs(dict(programs=[item]))
            dialog.entry.setPlainText('sample')
            def answer(box):
                self.assertIn('im Web verbindest du ihn neu', box.informativeText())
                self.assertEqual(box.defaultButton().text(), 'Abbrechen')
                next(b for b in box.buttons() if (b == box.defaultButton()) != proceed).click()
            with patch.object(QMessageBox, 'exec', answer), patch.object(programs, 'exchange', side_effect=[
                    dict(program=item, replaces=True), dict(programs=[item])]) as exchange:
                dialog.add()
                self.assertEqual([c.args[0] for c in exchange.call_args_list],
                                 ['preview', 'confirm'] if proceed else ['preview'])
                self.assertEqual(dialog.entry.toPlainText(), '' if proceed else 'sample')
            self.assertTrue(any('Verbindungen und Geräte → Dienstzugänge' in l.text()
                                for l in dialog.findChildren(QLabel)))
            dialog.close()

    def test_stop_only_selected_command_and_keep_switch(self):
        import computer_dialog as computer
        dialog = computer.Computer(dict(enabled=True, commands=[
            dict(id=i, command='example', started=1000) for i in ('one', 'two')]))
        dialog.timer.stop()
        dialog.list.setCurrentRow(1)
        with patch.object(computer, 'exchange', return_value=dict(enabled=True, commands=[])) as exchange:
            dialog.stop_button.click()
            exchange.assert_called_once_with('stop', id='two')
        self.assertTrue(dialog.switch.isChecked())
        self.assertFalse(dialog.stop_button.isEnabled())
        self.assertEqual(dialog.windowTitle(), 'Befehle auf diesem Rechner')
        dialog.close()

    def test_the_computer_window_names_the_button_that_allows(self):
        import computer_dialog as computer
        from desktop_backend import tool_card
        for language, quoted in (('de', '„{}“'), ('en', '“{}”')):
            with self.subTest(language), patch('lumen_i18n.language', return_value=language):
                window = computer.Computer(dict(enabled=True, commands=[]))
                window.timer.stop()
                self.addCleanup(window.close)
                words = ' '.join(label.text() for label in window.findChildren(QLabel))
                # What the card of such a command offers is what the window calls it.
                self.assertIn(quoted.format(tool_card(dict(id='card'))['allow']), words)
                self.assertNotIn('Für diesen Auftrag erlauben', words)
                self.assertNotIn('Allow for this task', words)

    def test_english_programs_and_computer_dialogs(self):
        import computer_dialog as computer
        import program_dialog as programs

        item = dict(id='one', name='Example', command='example', args=[], env={})
        with patch('lumen_i18n.language', return_value='en'):
            empty_programs = programs.Programs(dict(programs=[]))
            self.addCleanup(empty_programs.close)
            self.assertEqual(empty_programs.windowTitle(), 'Programs for Lumen')
            self.assertEqual(empty_programs.description.text(), 'You have not added a program yet.')
            self.assertEqual(empty_programs.add_button.text(), 'Add…')
            self.assertEqual(empty_programs.remove_button.text(), 'Remove')

            filled_programs = programs.Programs(dict(programs=[item]))
            self.addCleanup(filled_programs.close)
            self.assertEqual(filled_programs.description.text(), 'Programs registered on this computer')
            self.assertTrue(any('Settings → Connections and devices → Service access' in l.text()
                                for l in filled_programs.findChildren(QLabel)))
            filled_programs.entry.setPlainText('sample')
            def answer(box):
                self.assertEqual(box.windowTitle(), 'Add program')
                self.assertEqual(box.defaultButton().text(), 'Cancel')
                self.assertIn('connect it again on the web', box.informativeText())
                box.defaultButton().click()
            with patch.object(QMessageBox, 'exec', answer), patch.object(
                    programs, 'exchange', return_value=dict(program=item, replaces=True)):
                filled_programs.add()

            comp = computer.Computer(dict(enabled=True, commands=[
                dict(id='one', command='example', started=1000)]))
            comp.timer.stop()
            self.addCleanup(comp.close)
            self.assertEqual(comp.windowTitle(), 'Commands on this computer')
            self.assertEqual(comp.switch.text(), 'Lumen may use this computer')
            self.assertEqual(comp.stop_button.text(), 'Stop command')
            self.assertEqual(comp.heading.text(), 'Running commands')
            labels = ' '.join(l.text() for l in comp.findChildren(QLabel))
            self.assertIn('When on, Lumen runs commands and transfers files here', labels)
            self.assertIn('Turning it off takes effect at once and ends running commands.', labels)
            comp.list.setCurrentRow(0)
            with patch.object(computer, 'exchange', return_value=dict(enabled=True, commands=[])):
                comp.stop_button.click()
            self.assertEqual(comp.heading.text(), 'No command is running.')

    def test_local_choosers_show_every_text_at_390px_in_every_theme_and_language(self):
        import computer_dialog as computer
        import program_dialog as programs

        previous = self.app.property('lumenDesign') or DEFAULT_DESIGN
        self.addCleanup(apply_design, self.app, previous)
        item = dict(id='one', name='Example', command='example', args=[], env={})
        model = dict(enabled=True, address='http://127.0.0.1:11434', state='unreachable')
        for language in ('de', 'en'):
            with patch('lumen_i18n.language', return_value=language):
                prog = programs.Programs(dict(programs=[item]))
                comp = computer.Computer(dict(enabled=True, commands=[dict(id='one', command='example', started=1000)],
                                              model=model))
                comp.timer.stop()
                self.addCleanup(prog.close); self.addCleanup(comp.close)
                for dialog in (prog, comp):
                    dialog.resize(390, 560); dialog.show()
                for theme in PANORAMA_THEMES:
                    apply_design(self.app, theme)
                    for _ in range(3):
                        QTest.qWait(30); self.app.processEvents()
                    for name, dialog in (('programs', prog), ('computer', comp)):
                        with self.subTest(language=language, theme=theme, window=name):
                            self.assertEqual(dialog.width(), 390)
                            self.assertEqual(clipped_texts(dialog), [])
                            for area in dialog.findChildren(QScrollArea):  # nothing wider than what scrolls it
                                self.assertLessEqual(area.widget().width(), area.viewport().width())

    def test_local_choosers_at_390px_in_all_four_panorama_themes(self):
        import computer_dialog as computer
        import program_dialog as programs

        previous = self.app.property('lumenDesign') or DEFAULT_DESIGN
        self.addCleanup(apply_design, self.app, previous)
        for theme in PANORAMA_THEMES:
            with self.subTest(theme=theme):
                apply_design(self.app, theme)
                self.assertEqual(self.app.property('lumenDesign'), theme)
                prog = programs.Programs(dict(programs=[]))
                comp = computer.Computer(dict(enabled=True, commands=[]))
                comp.timer.stop()
                try:
                    for dialog in (prog, comp):
                        dialog.resize(390, 560)
                        dialog.show()
                        QTest.qWait(20)
                        self.app.processEvents()
                        self.assertEqual(dialog.width(), 390)
                        buttons = dialog.findChildren(QPushButton)
                        assert_buttons_unclipped(self, dialog, buttons, full_width=buttons)
                finally:
                    prog.close()
                    comp.close()
