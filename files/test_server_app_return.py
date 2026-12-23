"""A window that lost its connection comes back by itself: real Qt pages and HTTPS against the fixture of
test_server_app_window, with the built Lumen service."""
import time
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWidgets import QMessageBox

import lumen_connect
from test_server_app_window import PrivateHostFixture, FILE, FOLDER

QUICK = 300  # the attempts of a locked window in the tests that do not measure them


class ReturnTest(PrivateHostFixture):
    def opened(self, app):
        window = self.import_window(drive=False, pilot=True, app=app)  # a real window holds its pairing
        window.timer.start()
        # The view is shown a few event rounds after the page has loaded; until then the window counts as away.
        self.wait(lambda: self.here(window))
        return window

    def shut(self, window):
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Discard):
            window.close()
            self.wait(lambda: window._disposed)

    def quick(self):
        return patch('server_app_window.RETRY_MS', QUICK, create=True)

    def here(self, window):
        return bool(window._live and window._loaded and window.session.usable
                    and window.stack.currentWidget() is window.view)

    def away(self, window):
        return window.stack.currentWidget() is window.status_page

    def tickets(self):
        return sum(call['path'] == '/bridge/apps/session-ticket' for call in self.calls)

    def unsent(self, window):
        self.js(window, "document.querySelector('textarea,input').value='Ungesendet';"
                        "window.chosen=new File(['x'],'bild.png')")
        return window.page, window.session._cookie, self.tickets()

    def assert_kept(self, window, before):
        """The same page with what was typed and chosen in it, the same session, no new ticket."""
        self.assertIs(window.page, before[0])
        self.assertEqual(self.js(window, "document.querySelector('textarea,input').value+'|'+window.chosen?.name"),
                         'Ungesendet|bild.png')
        self.assertEqual((window.session._cookie, self.tickets()), before[1:])

    def test_a_short_outage_locks_the_window_and_it_comes_back_without_a_click(self):
        window = self.opened('chat')
        before = self.unsent(window)
        for how in ('gone', '503'):
            with self.subTest(how=how):
                if how == 'gone':
                    type(self).gone = True
                else:
                    type(self).me_status = 503
                self.wait(lambda: self.away(window))
                self.assertIn('versucht es selbst weiter', window.status.text())
                QTest.qWait(2500)
                self.assertTrue(self.away(window))
                type(self).gone = False
                type(self).me_status = None
                self.wait(lambda: self.here(window))
                self.assert_kept(window, before)

    def test_every_app_window_comes_back_by_itself(self):
        for app in ('compose', 'projects', 'code', 'notes', 'inbox', 'photos', 'audio', 'vault'):
            with self.subTest(app=app), self.quick():
                window = self.opened(app)
                stays = app not in ('audio', 'vault')  # a lock drops these pages: they come back loaded anew
                before = self.unsent(window) if stays else (window.page, window.session._cookie, self.tickets())
                window.block('offline')
                self.wait(lambda: self.here(window))
                if stays:
                    self.assert_kept(window, before)
                else:
                    self.assertEqual((window.session._cookie, self.tickets()), before[1:])
                self.shut(window)

    def test_after_a_standby_longer_than_the_session_it_is_renewed_before_the_window_asks(self):
        window = self.opened('chat')
        before = self.unsent(window)
        shown = []
        window.stack.currentChanged.connect(shown.append)
        real, asleep = time.clock_gettime, [0]
        with patch('server_app_session.time.clock_gettime', lambda kind: real(kind) + asleep[0]):
            window.timer.stop()
            self.wait(lambda: window._worker is None)
            asked = len(self.calls)
            type(self).lapsed = True  # the Server's session ran out while the computer slept
            asleep[0] = 16 * 60
            window.timer.start()
            self.wait(lambda: any(call['path'] == '/api/me' for call in self.calls[asked:]) and window._worker is None)
            first = next(call['path'] for call in self.calls[asked:]
                         if call['path'] in ('/api/me', '/bridge/apps/session-renew'))
            self.assertEqual(first, '/bridge/apps/session-renew')
            self.assertTrue(self.here(window))
            self.assert_kept(window, before)
        self.assertEqual(shown, [])  # never locked

    def test_an_outage_longer_than_the_session_ends_without_a_click_too(self):
        real, asleep = time.clock_gettime, [0]
        with self.quick(), patch('server_app_session.time.clock_gettime', lambda kind: real(kind) + asleep[0]):
            window = self.opened('chat')
            before = self.unsent(window)
            type(self).gone = True
            self.wait(lambda: self.away(window))
            asleep[0] = 16 * 60
            type(self).lapsed = True
            QTest.qWait(1000)
            self.assertTrue(self.away(window) and window.session.can_renew)
            type(self).gone = False
            self.wait(lambda: self.here(window))
            self.assert_kept(window, before)

    def test_withdrawn_access_ends_the_attempts_for_good(self):
        def refused(status):
            return lambda: setattr(type(self), 'me_status', status)

        def device():
            type(self).me_status = type(self).device_status = 401

        def account():
            type(self).profile_fields = dict(id=FOLDER)

        cases = (('chat', '403', refused(403)), ('vault', '401', refused(401)), ('audio', '410', refused(410)),
                 ('chat', 'device', device), ('chat', 'account', account),
                 ('chat', 'pairing', lambda: lumen_connect.CONFIG.unlink()))
        for app, case, withdraw in cases:
            with self.subTest(app=app, case=case), self.quick():
                type(self).me_status = type(self).device_status = None
                type(self).profile_fields, type(self).gone = {}, False
                self.pair()
                window = self.opened(app)
                type(self).gone = True  # first merely away, so that the window is already trying
                window.block('offline')
                asked = len(self.calls)
                self.wait(lambda: any(call['path'] == '/api/me' for call in self.calls[asked:]))
                withdraw()
                type(self).gone = False
                self.wait(lambda: not window.timer.isActive() and window._worker is None)
                asked, tickets = len(self.calls), self.tickets()
                QTest.qWait(QUICK * 5)
                self.assertEqual((len(self.calls), self.tickets()), (asked, tickets))
                self.assertTrue(self.away(window) and not window.session.usable)
                self.assertNotIn('selbst weiter', window.status.text())
                if case == 'device':
                    self.assertIn('vom Server getrennt', window.status.text())
                self.shut(window)

    def test_a_crashed_renderer_still_locks_the_window_and_is_not_retried(self):
        window = self.opened('chat')
        window.page.renderProcessTerminated.emit(
            QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus, 1)
        self.assertEqual((window.session.state, self.away(window), window.timer.isActive()), ('renderer', True, False))
        self.shut(window)

    def posts(self, path, since):
        return sum(call['path'] == path and call['method'] == 'POST' for call in self.calls[since:])

    def test_windows_that_wrote_come_back_by_themselves_and_nothing_is_sent_again(self):
        """What a page saved, and what was on its way when the connection broke, reached the Server once."""
        save = "fetch('%s',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})"
        for app, path in (('notes', '/api/documents'), ('projects', '/api/project-collections'),
                          ('chat', '/api/chats/73000000-0000-4000-8000-0000000000c1/messages')):
            with self.subTest(app=app), self.quick(), patch('server_app_window.POLL_MS', QUICK):
                type(self).hold_write = type(self).gone = False
                self.write_started.clear(); self.release_write.clear()
                window = self.opened(app)
                since = len(self.calls)
                self.js(window, save % path + '.then(()=>window.saved=true)')
                self.wait(lambda: self.js(window, 'window.saved') is True)
                before = self.unsent(window)
                type(self).hold_write = True  # this one is still on its way when the connection breaks
                self.js(window, save % '/api/translate' + '.catch(()=>{})')
                self.wait(self.write_started.is_set)
                type(self).gone = True
                self.wait(lambda: self.away(window))
                type(self).gone = False
                self.release_write.set()
                self.wait(lambda: self.here(window))
                self.assert_kept(window, before)
                QTest.qWait(QUICK * 5)
                self.assertEqual((self.posts(path, since), self.posts('/api/translate', since)), (1, 1))
                self.shut(window)

    def test_an_unconfirmed_write_of_the_program_keeps_the_window_locked_without_attempts(self):
        with self.quick():
            window = self.opened('notes')
            window.session.uncertain = True  # what AppSession.request leaves after an unclear answer
            window.block('offline')
            self.wait(lambda: window._worker is None)
            asked = len(self.calls)
            QTest.qWait(QUICK * 5)
            self.assertEqual(len(self.calls), asked)
            self.assertTrue(self.away(window) and not window.timer.isActive())
            self.assertIn('Schreibbestätigung unklar', window.status.text())
            self.shut(window)

    def test_a_refused_navigation_claims_no_lost_connection_and_keeps_the_page(self):
        with self.quick():
            window = self.opened('chat')
            before = self.unsent(window)
            self.js(window, "location.href='/nothing'")
            self.wait(lambda: self.away(window))
            self.assertNotIn('Verbindung', window.status.text())
            self.wait(lambda: self.here(window))
            self.assert_kept(window, before)

    def test_the_page_may_load_itself_anew_as_after_an_update(self):
        """The window never reloads a page on its own; the page's own "Neu laden" reaches the app document again."""
        window = self.opened('chat')
        self.js(window, 'window.before=true;location.reload()')
        self.wait(lambda: self.js(window, "window.before===undefined && !!document.querySelector('textarea')"))
        self.wait(lambda: self.here(window))

    def test_a_reload_that_fails_while_the_server_is_away_is_followed_by_a_fresh_load(self):
        with self.quick():
            window = self.opened('chat')
            type(self).page_gone = True
            self.js(window, 'location.reload()')
            self.wait(lambda: self.away(window))
            type(self).page_gone = False
            self.wait(lambda: self.here(window))
            self.assertTrue(self.js(window, "!!document.querySelector('textarea')"))  # the app, not an error page

    def test_a_tolerated_failed_read_releases_the_file_import_that_asked(self):
        window = self.import_window(app='compose')
        type(self).me_status = 502
        with patch('server_file_import_ui.start_import') as started:
            window._lumen_file_import()
            self.wait(lambda: window._worker is None)
        self.assertTrue(window._live)
        self.assertIsNone(window._import_lease)
        self.assertFalse(started.called)
