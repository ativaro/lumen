"""Real private Qt pages; synthetic data only, no personal pairing or secrets."""
import base64
import hashlib
import json
import os
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEnginePermission, QWebEngineSettings

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QStandardItem, QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox
from test_server_app_window import PrivateHostFixture
import server_audio_permissions

# Chromium's stand-in microphone and camera: no test ever opens a real device. Permissions are still asked.
os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = '--use-fake-device-for-media-stream'


class VaultInboxHostTest(PrivateHostFixture):
    def test_inbox_authorization_opens_system_browser_without_leaving_bound_page(self):
        window=self.import_window(drive=False,pilot=True,app='inbox')
        address=self.origin+'/api/inbox/oauth/launch/'+'a'*43
        kind=QWebEnginePage.NavigationType.NavigationTypeLinkClicked
        with patch.object(QDesktopServices,'openUrl',return_value=True) as opened:
            self.assertFalse(window.page.acceptNavigationRequest(QUrl(address),kind,True))
            opened.assert_called_once_with(QUrl(address))
            opened.reset_mock()
            self.assertFalse(window.page.acceptNavigationRequest(QUrl('https://accounts.google.com/'),kind,True))
            opened.assert_not_called()
        self.assertTrue(window._binding.navigation(window.page.url().toString()))

    def test_photos_selects_multiple_files_and_rejects_symlinks(self):
        window = self.import_window(drive=False, pilot=True, app='photos')
        first = self.import_root/'one.heic'; first.write_bytes(b'synthetic selection')
        second = self.import_root/'two.mov'; second.write_bytes(b'synthetic selection')
        mode = QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple
        paths = [str(first), str(second)]
        with patch('server_audio_permissions.choose_local_files',return_value=paths):
            self.assertEqual(server_audio_permissions.choose(window,mode),paths)
        link = self.import_root/'linked.heic'; link.symlink_to(first)
        with patch('server_audio_permissions.choose_local_files',return_value=[str(link)]), patch('server_audio_permissions.QMessageBox.warning'):
            self.assertEqual(server_audio_permissions.choose(window,mode),[])

    def test_inbox_selects_multiple_regular_attachments_without_vault_size_cap(self):
        window = self.import_window(drive=False, pilot=True, app='inbox')
        first=self.import_root/'synthetic-large.bin'
        with first.open('wb') as file:file.truncate(80*1024**2)
        second=self.import_root/'synthetic-note.txt';second.write_text('Attachment')
        paths=[str(first),str(second)]
        mode=QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple
        with patch('server_audio_permissions.choose_local_files',return_value=paths):
            self.assertEqual(server_audio_permissions.choose(window,mode),paths)
        link=self.import_root/'synthetic-link';link.symlink_to(second)
        with patch('server_audio_permissions.choose_local_files',return_value=[str(link)]),patch('server_audio_permissions.QMessageBox.warning'):
            self.assertEqual(server_audio_permissions.choose(window,mode),[])

    def test_inbox_displays_sandboxed_mail_text_and_blob_image(self):
        window = self.import_window(drive=False, pilot=True, app='inbox')
        self.js(window, """
            window.mailReady=false;window.mailScriptRan=false;
            const frame=document.createElement('iframe');frame.title='Nachrichteninhalt';
            frame.sandbox='allow-same-origin allow-popups allow-popups-to-escape-sandbox';
            frame.onload=()=>{
                const doc=frame.contentDocument;if(doc?.title!=='Mail')return;
                doc.body.innerHTML='<h1>Eigene Testnachricht</h1><p>Diese Nachricht ist lesbar.</p>';
                const script=doc.createElement('script');script.textContent='parent.mailScriptRan=true';doc.body.append(script);
                const image=doc.createElement('img');image.alt='Eigenes Testbild';
                image.onload=()=>window.mailReady=true;
                const pixels=Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACXBIWXMAAA9hAAAPYQGoP6dpAAAADUlEQVQImWOY/fTGfwAHzwNY8lBVJwAAAABJRU5ErkJggg=='),c=>c.charCodeAt(0));
                image.src=URL.createObjectURL(new Blob([pixels],{type:'image/png'}));doc.body.append(image);
            };
            frame.src=""" + json.dumps(self.origin+'/inbox-message.html') + ";document.body.append(frame)")
        self.wait(lambda: self.js(window, 'window.mailReady'), timeout=5000)
        self.assertIn('Diese Nachricht ist lesbar.',self.js(window,"document.querySelector('iframe').contentDocument.body.innerText"))
        self.assertFalse(self.js(window,'window.mailScriptRan'))
        calls=[row for row in self.calls[self.import_call_start:] if row['path']=='/inbox-message.html']
        self.assertEqual(len(calls),1)
        self.assertTrue(calls[0]['cookie']);self.assertFalse(calls[0]['bearer'])

    def test_chat_loads_at_its_message_and_selects_attachments(self):
        chat = '73000000-0000-4000-8000-0000000000c1'
        address = self.origin+'/?app=chat&chat='+chat+'&message=7&presentation=desktop'
        type(self).native_areas = ['chat']
        window = self.window(pilot=True, app='chat', start=address)
        window.timer.stop(); self.wait(lambda: window._worker is None)
        self.assertEqual(window.page.url().toString(), address)
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            first = Path(folder)/'synthetic-large.bin'
            with first.open('wb') as file: file.truncate(80*1024**2)
            second = Path(folder)/'synthetic-note.txt'; second.write_text('Attachment')
            paths = [str(first), str(second)]
            with patch('server_audio_permissions.choose_local_files', return_value=paths):
                self.assertEqual(server_audio_permissions.choose(window, QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple), paths)
            with patch('server_audio_permissions.choose_local_path', return_value=paths[1]):
                self.assertEqual(server_audio_permissions.choose(window, QWebEnginePage.FileSelectOpen), [paths[1]])
        # A running window is told through the page's hook, with exactly these three keys (web `app-routes.ts`).
        from interop_data import Registry
        from server_notes_handoffs import Requests
        url = Registry().register(dict(version=2, app='chat', id=chat, item_id='9', title='Lumen Chat & Meet',
            locator=dict(server=window.session.binding.origin, account=window.session.binding.account)))
        self.js(window, "window.__lumenOpenReference=value=>{window.opened=JSON.stringify(value);return true}")
        requests = Requests(window)
        requests.activate({'reference': url})
        self.wait(lambda: not requests.pending, timeout=5000)
        self.assertEqual(json.loads(self.js(window, 'window.opened')), {'app': 'chat', 'id': chat, 'item_id': '9'})
        meeting = '73000000-0000-4000-8000-0000000000e1'
        url = Registry().register(dict(version=2, app='chat', id=chat, meeting=meeting, title='Lumen Chat & Meet',
            locator=dict(server=window.session.binding.origin, account=window.session.binding.account)))
        self.js(window, "window.opened=''")
        requests.activate({'reference': url})
        self.wait(lambda: not requests.pending, timeout=5000)
        self.assertEqual(json.loads(self.js(window, 'window.opened')), {'app': 'chat', 'id': chat, 'meeting': meeting})

    def click(self, window, element):
        """A real click into the page, as a person makes it."""
        x, y = json.loads(self.js(window, "(()=>{const r=document.getElementById(%s).getBoundingClientRect();"
                                          "return JSON.stringify([r.x+r.width/2,r.y+r.height/2])})()" % json.dumps(element)))
        QTest.mouseClick(window.view.focusProxy(), Qt.LeftButton, Qt.NoModifier, QPoint(int(x), int(y)))

    def links(self, window, links):
        self.js(window, 'document.body.innerHTML=' + json.dumps(''.join(
            '<p><a id="%s" href="%s" %s>Link %s</a></p>' % (name, address, extra, name) for name, address, extra in links)))
        QTest.qWait(200)

    def test_chat_saves_its_files_and_hands_other_links_to_the_browser(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        file = self.origin+'/api/chats/73000000-0000-4000-8000-0000000000c1/messages/73000000-0000-4000-8000-0000000000d1/file'
        foreign = 'https://example.invalid/page?a=1'
        blank = 'target="_blank" rel="noreferrer"'
        # A message of this very chat, which is where a card the window may not see leads: the browser shows it with
        # the person's own rights. Chat has no other app to hand it to.
        own = self.origin+'/?app=chat&chat=73000000-0000-4000-8000-0000000000c1&message=7'
        self.links(window, [('foreign', foreign, blank), ('picture', file+'?preview=1', blank),
                            ('file', file, 'download="note.png"'), ('plain', 'http://example.invalid/', blank),
                            ('own', own, blank), ('secret', 'https://name@example.invalid/', blank),
                            ('script', 'javascript:void(0)', blank)])
        saved = self.import_root/'saved'
        saved.mkdir()
        targets = iter((saved/'picture.png', saved/'note.png'))
        address = window.page.url()
        with patch.object(QDesktopServices, 'openUrl', return_value=True) as opened, \
                patch('server_app_downloads.choose_local_path', side_effect=lambda *_, **__: str(next(targets))) as asked:
            self.click(window, 'foreign')
            self.wait(lambda: opened.called, timeout=5000)
            opened.assert_called_once_with(QUrl(foreign))
            for name, target in (('picture', saved/'picture.png'), ('file', saved/'note.png')):
                self.click(window, name)
                self.wait(target.exists, timeout=5000)
                self.assertEqual(target.read_bytes(), b'synthetic')
            self.click(window, 'own')
            self.wait(lambda: opened.call_count == 2, timeout=5000)
            opened.assert_called_with(QUrl(own))
            for name in ('plain', 'secret', 'script'):
                self.click(window, name)
            # Without a click the page opens nothing.
            self.js(window, "setTimeout(()=>{window.open(%s);window.asked=true},0)" % json.dumps(foreign))
            self.wait(lambda: self.js(window, 'window.asked'), timeout=5000)
            QTest.qWait(500)
            self.assertEqual((opened.call_count, asked.call_count), (2, 2))
        self.assertEqual(window.page.url(), address)
        # The page itself loads neither anything foreign nor what went to the browser.
        self.assertFalse([row for row in self.calls[self.import_call_start:]
                          if 'example' in row['path'] or 'message=7' in row['path']])

    def test_chat_opens_the_things_of_other_apps_in_their_own_app(self):
        """A card, a chip ("daraus entstanden") and a source in Lumen's answer are links that open a new window. The thing
        of another Lumen app opens in that app on this desktop; the browser gets what no app here takes."""
        window = self.import_window(drive=False, pilot=True, app='chat', rights=['notes', 'projects', 'inbox', 'media', 'code'])
        one = lambda number: '73000000-0000-4000-8000-0000000000%02x' % number
        chat, note, project, task, calendar, event, mail, record, entry = map(one, range(0xc1, 0xca))
        here = self.origin+'/?app='
        blank = 'target="_blank" rel="noreferrer"'
        native = [('note', 'note&note='+note), ('task', 'projects&project='+project+'&project_task='+task),
                  ('event', 'inbox&calendar='+calendar+'&event='+event), ('mail', 'inbox&mail='+mail),
                  ('record', 'media&record='+record), ('entry', 'code&entry='+entry)]
        # Where the browser stays right: a message of this chat (a locked card leads there), a thing that has no app on this
        # desktop (a Drive file, a photo, a task of the Inbox, a page of the Server) and an address with more than the thing.
        browser = [('here', 'chat&chat='+chat+'&message=3'), ('file', 'files&file='+note), ('photo', 'photos&photo='+note),
                   ('inbox', 'inbox&inbox_task='+task), ('server', 'infrastructure'), ('more', 'note&note='+note+'&secret=1')]
        self.links(window, [(name, here+query, blank) for name, query in native + browser])
        started = []
        def start(url, root=None):
            from interop_data import Registry
            started.append(Registry().resolve(url))
        with patch('interop_open.open_url', side_effect=start), patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            for count, (name, query) in enumerate(native, 1):
                self.click(window, name)
                self.wait(lambda: len(started) == count, timeout=15000)
            self.assertEqual(opened.call_count, 0)
            for name, query in browser:
                self.click(window, name)
            self.wait(lambda: opened.call_count == len(browser), timeout=5000)
            self.assertEqual([call.args[0] for call in opened.call_args_list], [QUrl(here+query) for _, query in browser])
        self.assertEqual([(ref['app'], ref['id'], ref.get('item_id')) for ref in started],
                         [('note', note, None), ('projects', project, task), ('inbox', calendar, event),
                          ('inbox', mail, None), ('media', record, None), ('code', entry, None)])
        self.assertTrue(all(ref['locator'] == dict(server=self.origin, account=window.session.binding.account) for ref in started))

    def test_chat_leaves_the_things_of_apps_this_desktop_may_not_open_to_the_browser(self):
        """The browser holds all of the person's own rights; an app here asks for its own right first and would only say it
        is missing. A thing goes to an app only where this device holds the right of that app."""
        window = self.import_window(drive=False, pilot=True, app='chat', rights=['notes'])
        one = lambda number: '73000000-0000-4000-8000-0000000000%02x' % number
        note, mail, record = one(0xc2), one(0xc3), one(0xc4)
        here = self.origin+'/?app='
        blank = 'target="_blank" rel="noreferrer"'
        self.links(window, [('note', here+'note&note='+note, blank), ('mail', here+'inbox&mail='+mail, blank),
                            ('record', here+'media&record='+record, blank)])
        started = []
        with patch('interop_open.open_url', side_effect=lambda url, root=None: started.append(url)), \
                patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            self.click(window, 'note')
            self.wait(lambda: len(started) == 1, timeout=15000)
            self.click(window, 'mail')
            self.click(window, 'record')
            self.wait(lambda: opened.call_count == 2, timeout=5000)
            self.assertEqual([call.args[0] for call in opened.call_args_list],
                             [QUrl(here+'inbox&mail='+mail), QUrl(here+'media&record='+record)])
        self.assertEqual(len(started), 1)

    def test_other_apps_keep_new_windows_closed(self):
        window = self.import_window(drive=False, pilot=True, app='photos')
        self.links(window, [('foreign', 'https://example.invalid/', 'target="_blank"')])
        with patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            self.click(window, 'foreign')
            QTest.qWait(800)
        opened.assert_not_called()

    def media(self, window, constraints, call='getUserMedia'):
        """What the page gets: the kinds of the tracks handed to it, or the refusal (QtWebEngine's AbortError)."""
        self.js(window, "window.media='';navigator.mediaDevices.%s(%s).then(found=>{window.media="
                        "found.getTracks().map(track=>track.kind).sort().join();found.getTracks().forEach(track=>track.stop())},"
                        "error=>window.media=error.name)" % (call, constraints))
        self.wait(lambda: self.js(window, 'window.media'), timeout=5000)
        return self.js(window, 'window.media')

    def record(self, window, constraints):
        self.js(window, "window.take='';navigator.mediaDevices.getUserMedia(%s).then("
                        "found=>{window.tracks=found.getTracks();window.take='on'})" % constraints)
        self.wait(lambda: self.js(window, 'window.take'), timeout=5000)
        return self.js(window, "window.tracks.map(track=>track.readyState).join()")

    def interrupt(self, window):
        window.block('offline')
        window.verify(reconnect=True)
        self.wait(lambda: window._live and window._loaded, timeout=15000)

    class Permission:
        def __init__(self, origin, kind): self.url=origin; self.kind=kind; self.granted=self.denied=0
        def origin(self): return QUrl(self.url)
        def permissionType(self): return self.kind
        def isValid(self): return True
        def grant(self): self.granted+=1
        def deny(self): self.denied+=1
        def reset(self): pass

    def answered(self, window, origin, requested):
        value = self.Permission(origin, requested)
        server_audio_permissions.permission(window, value)
        return value.granted, value.denied

    def test_chat_gets_microphone_camera_and_screen_for_its_own_page_only(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        self.assertTrue(window.page.settings().testAttribute(QWebEngineSettings.WebAttribute.ScreenCaptureEnabled))
        with patch('server_audio_permissions.ask_permission', side_effect=AssertionError('As on the iPhone')):
            # A voice message: a blocked window takes the microphone back and keeps its page.
            self.assertEqual(self.record(window, '{audio:true}'), 'live')
            self.interrupt(window)
            self.assertEqual(self.js(window, "window.tracks.map(track=>track.readyState).join()"), 'ended')
            self.assertEqual(self.record(window, '{audio:true}'), 'live')
            # A meeting: camera too. A blocked window drops the whole page, so that nothing is shown or heard on.
            self.assertEqual(self.media(window, '{video:true}'), 'video')
            self.assertEqual(self.record(window, '{audio:true,video:true}'), 'live,live')
            window.block('offline')
            self.wait(lambda: window.page.lifecycleState() == QWebEnginePage.LifecycleState.Discarded)
            window.verify(reconnect=True)
            self.wait(lambda: window._live and window._loaded, timeout=15000)
            self.assertEqual(self.js(window, 'typeof window.tracks'), 'undefined')

        kind = QWebEnginePermission.PermissionType
        wanted = (kind.MediaAudioCapture, kind.MediaVideoCapture, kind.MediaAudioVideoCapture,
                  kind.DesktopVideoCapture, kind.DesktopAudioVideoCapture)
        for requested in wanted:
            self.assertEqual(self.answered(window, self.origin+'/', requested), (1, 0), requested)
            for origin in ('https://foreign.invalid/', self.origin.replace('https:', 'http:')+'/', ''):
                self.assertEqual(self.answered(window, origin, requested), (0, 1), (origin, requested))
        for requested in (kind.Geolocation, kind.Notifications, kind.ClipboardReadWrite, kind.MouseLock):
            self.assertEqual(self.answered(window, self.origin+'/', requested), (0, 1), requested)
        self.assertTrue(hasattr(window, '_topbar_audio'))  # the panel shows that Lumen records
        # No subframe loads here, neither a foreign page nor one of the Server.
        other = QWebEnginePage.NavigationType.NavigationTypeOther
        for address in ('about:srcdoc', window.session.url, 'https://foreign.invalid/'):
            self.assertFalse(window.page.acceptNavigationRequest(QUrl(address), other, False), address)
        window.block('revoked')
        for requested in wanted:
            self.assertEqual(self.answered(window, self.origin+'/', requested), (0, 1), requested)
        self.wait(lambda: window.page.lifecycleState() == QWebEnginePage.LifecycleState.Discarded)

    def test_every_window_is_locked_only_by_the_third_failed_read(self):
        """One rule, in a meeting or not: a short drop neither locks a window nor takes a meeting's page."""
        for app in ('chat', 'compose'):
            with self.subTest(app=app):
                type(self).me_status = None
                window = self.import_window(drive=False, pilot=True, app=app)
                proven = []

                def read(status):
                    type(self).me_status = status
                    window.verify(ready=lambda: proven.append(status))
                    self.wait(lambda: window._worker is None)
                    window.timer.stop()  # every read of this test is one it asked for

                for status in (502, 502, None, 502, 502):
                    read(status)
                    self.assertTrue(window._live and window.session.usable, status)
                    self.assertIs(window.stack.currentWidget(), window.view)
                self.assertEqual(proven, [None])  # a tolerated failure proves nothing
                read(502)
                self.assertFalse(window._live)
                # Chat's page copes without the Server and stays; the others are covered.
                self.assertIs(window.stack.currentWidget(), window.view if app == 'chat' else window.status_page)
                window.timer.stop()

    def test_chat_says_that_the_device_was_disconnected(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        type(self).revoked = True;type(self).device_status = 401
        window.verify()
        self.wait(lambda: not window._live and window._worker is None)
        # What happens to the window afterwards does not turn it into something else.
        for again in (window.retry.click, lambda: window.block('offline')):
            again()
            self.wait(lambda: window._worker is None)
            self.assertIn('vom Server getrennt', window.status.text())
        self.assertEqual(window.session.state, 'revoked')

    def test_chat_asks_for_no_new_pairing_when_only_the_session_ended(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        type(self).revoked = True  # changed device rights drop the app session; the device key stays good
        window.verify()
        self.wait(lambda: not window._live and window._worker is None)
        for again in (lambda: None, window.retry.click):
            again()
            self.wait(lambda: window._worker is None)
            self.assertNotIn('getrennt', window.status.text())
        self.assertEqual(window.session.state, 'expired')

    def test_chat_meeting_is_dropped_without_waiting_for_the_page(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        window._meeting = True
        with patch.object(window, '_capture'):  # a hung page never answers
            window.block('revoked')
        self.assertEqual(window.page.lifecycleState(), QWebEnginePage.LifecycleState.Discarded)
        self.assertFalse(window._loaded)

    def test_a_page_that_hangs_does_not_keep_its_window_open(self):
        hangs = 'Die Seite antwortet nicht. Fenster trotzdem schließen? Nicht gesendete Eingaben können verloren gehen.'
        for meeting in (False, True):
            window = self.import_window(drive=False, pilot=True, app='chat')
            window._meeting = meeting
            window.page.runJavaScript('setTimeout(()=>{for(;;){}},0)');QTest.qWait(300)
            asked, answers = [], [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]

            def ask(parent, title, prompt, *rest):
                asked.append(prompt);return answers.pop(0)
            with patch.object(QMessageBox, 'question', side_effect=ask):
                # She waits: the window stays as it was. She closes it again: it goes, and asks only once.
                window.close();self.wait(lambda: asked)
                self.assertFalse(window._disposed or window._closing or window._leaving)
                window.close();self.wait(lambda: window._disposed)
            self.assertEqual(asked, [hangs]*2)
        # It goes on after all while she is asked: her answer counts, not the page's.
        window = self.import_window(drive=False, pilot=True, app='chat')
        window.page.runJavaScript('setTimeout(()=>{const end=Date.now()+5000;while(Date.now()<end){}},0)');QTest.qWait(300)
        asked = []

        def ask(parent, title, prompt, *rest):
            asked.append(prompt)
            QTest.qWait(4000 if prompt == hangs else 0)
            return QMessageBox.StandardButton.Yes if len(asked) == 2 else QMessageBox.StandardButton.Cancel
        with patch.object(QMessageBox, 'question', side_effect=ask):
            window.close();self.wait(lambda: asked and not window._closing)
            self.assertFalse(window._disposed)
            # She closes a page that hangs, then keeps the window for what she typed: it is read again the next time.
            window.session.remember_draft('Noch nicht gesendet')
            window.page.runJavaScript('setTimeout(()=>{const end=Date.now()+4500;while(Date.now()<end){}},0)');QTest.qWait(300)
            window.close();self.wait(lambda: len(asked) == 3 and not window._closing)
        self.assertEqual((asked[0], asked[1], asked[2] == hangs), (hangs, hangs, False))
        self.assertFalse(window._disposed or window._hangs)

    def test_closing_the_chat_window_asks_before_it_leaves_a_meeting(self):
        inside = '<div class="ch-page" data-meeting="on"><button class="mt-leave"></button></div>'
        asked, button = [], QMessageBox.StandardButton

        def opened(page):
            window = self.import_window(drive=False, pilot=True, app='chat')
            window._meeting = True  # as since the page first reached the meeting's service
            self.js(window, 'document.body.innerHTML=' + json.dumps(page))
            asked.clear()
            return window

        def answer(value, meanwhile=lambda: None):
            def ask(parent, title, prompt, *rest):
                asked.append(prompt);meanwhile();return value
            return patch.object(QMessageBox, 'question', side_effect=ask)

        window = opened(inside)
        with answer(button.Cancel):
            window.close();window.close()
            self.wait(lambda: asked and not window._leaving)
        self.assertEqual(asked, ['Dabei verlässt du die Besprechung. Trotzdem weiter?'])
        self.assertFalse(window._disposed or window._closing)
        self.assertTrue(window._meeting and window._live)
        # Her access ends while the question stands: the meeting is dropped, whatever she answers.
        with answer(button.Cancel, lambda: window.block('revoked')):
            window.close();self.wait(lambda: len(asked) == 2 and not window._leaving)
        self.assertEqual(window.page.lifecycleState(), QWebEnginePage.LifecycleState.Discarded)
        window.close();self.wait(lambda: window._disposed)
        self.assertEqual(len(asked), 2)
        # A yes counts once, also while a check of the session is under way.
        window = opened(inside)
        with answer(button.Yes):
            window.verify();window.close();self.wait(lambda: window._disposed)
        self.assertEqual(len(asked), 1)
        # At the entrance, and once she left, there is nothing to ask.
        for page in ('<div class="ch-page" data-meeting="on"><div class="mt-before"></div></div>',
                     '<div class="ch-page" data-meeting="on"><div class="mt-after"></div></div>'):
            window = opened(page)
            with answer(button.Cancel):
                window.close();self.wait(lambda: window._disposed)
            self.assertEqual(asked, [], page)

    def test_chat_keeps_unsent_text_once_the_meeting_was_left(self):
        window = self.import_window(drive=False, pilot=True, app='chat')

        def still_in_meeting(page):
            window._meeting = True
            self.js(window, 'document.body.innerHTML=' + json.dumps(page))
            window.verify()
            self.wait(lambda: window._worker is None)
            self.js(window, '0')  # the page's answer about the meeting arrived before this one
            return window._meeting

        for page in ('<div class="ch-page" data-meeting="on"></div>', '<main>says nothing of a meeting</main>'):
            self.assertTrue(still_in_meeting(page), page)
        for page in ('<div class="ch-page" data-meeting="talk"><div class="mt-after"></div></div>',
                     '<main><div class="ch-page"><textarea></textarea></div></main>'):
            self.assertFalse(still_in_meeting(page), page)
        # Like the chat page: it asks before unsent text is lost.
        self.js(window, "addEventListener('beforeunload',e=>e.preventDefault());"
                        "const field=document.querySelector('textarea');field.value='Noch nicht gesendet';"
                        "field.dispatchEvent(new Event('input',{bubbles:true}))")
        window.block('offline')
        # Without a connection the chat page stays as it is, with what was typed in it: only a meeting is dropped.
        self.assertIs(window.stack.currentWidget(), window.view)
        self.assertEqual(self.js(window, "document.querySelector('textarea').value"), 'Noch nicht gesendet')

    def test_chat_shares_only_the_screen_picked_here(self):
        window = self.import_window(drive=False, pilot=True, app='chat')
        dialog = server_audio_permissions.QInputDialog

        class Request:
            def __init__(self, screens, windows):
                self.screens=QStandardItemModel();self.windows=QStandardItemModel();self.chosen=[]
                for model,names in ((self.screens,screens),(self.windows,windows)):
                    for name in names:model.appendRow(QStandardItem(name))
            def screensModel(self): return self.screens
            def windowsModel(self): return self.windows
            def selectScreen(self, index): self.chosen.append(('screen', index.row()))
            def selectWindow(self, index): self.chosen.append(('window', index.row()))
            def cancel(self): self.chosen.append(('nothing', 0))

        def shared(request, pick, accept=1):
            def answer(shown):
                offered.append(shown.comboBoxItems());shown.setTextValue(shown.comboBoxItems()[pick]);return accept
            offered = []
            with patch.object(dialog, 'exec', answer):
                server_audio_permissions.share(window, request)
            return offered, request.chosen

        sources = (['Whole screen'], ['Editor', 'Editor'])
        self.assertEqual(shared(Request(*sources), 0), ([['Whole screen', 'Editor', 'Editor ·']], [('screen', 0)]))
        self.assertEqual(shared(Request(*sources), 2)[1], [('window', 1)])
        self.assertEqual(shared(Request(*sources), 1, accept=0)[1], [('nothing', 0)])
        self.assertEqual(shared(Request([], []), 0), ([], [('nothing', 0)]))
        window.block('revoked')
        self.assertEqual(shared(Request(*sources), 0), ([], [('nothing', 0)]))

    def meeting_services(self, count):
        """Stand-ins for the meeting service: they accept a WebSocket and keep it."""
        release = threading.Event();self.addCleanup(release.set)

        class Service(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args): pass
            def do_GET(self):
                key = self.headers.get('Sec-WebSocket-Key', '')+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
                self.send_response(101);self.send_header('Upgrade', 'websocket');self.send_header('Connection', 'Upgrade')
                self.send_header('Sec-WebSocket-Accept', base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
                self.end_headers();release.wait(timeout=20);self.close_connection = True

        ports = []
        for _ in range(count):
            server = ThreadingHTTPServer(('127.0.0.1', 0), Service)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(self.root/'leaf.pem', self.root/'key.pem')
            server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
            ports.append(server.server_port)
        return ports

    def connects(self, window, port):
        self.js(window, "window.socket='';{const socket=new WebSocket('wss://127.0.0.1:%d/rtc');"
                        "socket.onopen=()=>window.socket='open';socket.onerror=()=>window.socket='refused'}" % port)
        self.wait(lambda: self.js(window, 'window.socket'), timeout=5000)
        return self.js(window, 'window.socket')

    def test_chat_reaches_only_the_meeting_service_its_page_names(self):
        named, other = self.meeting_services(2)
        type(self).page_policy = "default-src 'self'; script-src 'unsafe-inline'; connect-src 'self' wss://127.0.0.1:%d" % named
        window = self.import_window(drive=False, pilot=True, app='chat')
        self.assertEqual(window._meeting_services, {('127.0.0.1', named)})
        self.assertEqual(self.connects(window, other), 'refused')
        self.assertFalse(window._meeting)
        self.assertEqual(self.connects(window, named), 'open')
        self.assertTrue(window._meeting)
        # The window's own rule, apart from the page's policy: an address it was not given is refused.
        window._meeting_services = set()
        self.assertEqual(self.connects(window, named), 'refused')
        window.block('offline')
        self.wait(lambda: window.page.lifecycleState() == QWebEnginePage.LifecycleState.Discarded)
        # Another app gets no such connection, whatever its page says.
        photos = self.import_window(drive=False, pilot=True, app='photos')
        self.assertEqual((photos._meeting_services, self.connects(photos, named)), (set(), 'refused'))

    def test_other_apps_get_no_microphone_camera_or_screen(self):
        window = self.import_window(drive=False, pilot=True, app='photos')
        self.assertFalse(window.page.settings().testAttribute(QWebEngineSettings.WebAttribute.ScreenCaptureEnabled))
        for constraints in ('{audio:true}', '{video:true}'):
            self.assertEqual(self.media(window, constraints), 'AbortError')
        self.assertNotEqual(self.media(window, '{video:true}', 'getDisplayMedia'), 'video')
        kind = QWebEnginePermission.PermissionType
        audio = self.import_window(drive=False, pilot=True, app='audio')
        for requested in (kind.MediaVideoCapture, kind.MediaAudioVideoCapture, kind.DesktopVideoCapture,
                          kind.DesktopAudioVideoCapture):
            for app in (window, audio):
                self.assertEqual(self.answered(app, self.origin+'/', requested), (0, 1), requested)
        self.assertEqual(self.answered(window, self.origin+'/', kind.MediaAudioCapture), (0, 1))

    def test_each_app_opens_only_its_private_bound_page(self):
        for app in ('vault', 'inbox', 'photos'):
            with self.subTest(app=app):
                window = self.import_window(drive=False, pilot=True, app=app)
                self.assertEqual(window.session.binding.app, app)
                self.assertTrue(window.session.usable)
                self.assertIn('?app='+app+'&presentation=desktop', window.page.url().toString())
                self.assertFalse(window._binding.navigation(self.origin+'/?app=code&presentation=desktop'))

    def test_vault_dirty_guard_never_copies_secret_fields(self):
        window = self.import_window(drive=False, pilot=True, app='vault')
        self.js(window, "document.body.innerHTML='<textarea>synthetic-private-secret</textarea>';window.addEventListener('beforeunload',e=>e.preventDefault());")
        captured=[]; window._capture(lambda:captured.append(True)); self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window._binding), 'unsaved')
        self.assertFalse(window._copy_allowed()); self.assertTrue(window.copy.isHidden())
        settings=window.page.settings()
        self.assertTrue(settings.testAttribute(QWebEngineSettings.JavascriptCanAccessClipboard))
        self.assertFalse(settings.testAttribute(QWebEngineSettings.JavascriptCanPaste))
        with patch.object(window,'_capture') as capture:
            window.block('revoked')
        capture.assert_not_called()
        self.wait(lambda:window.page.lifecycleState()==QWebEnginePage.LifecycleState.Discarded)
        self.assertEqual(window.session.draft(window._binding), '')

    def test_vault_keyfile_requires_fresh_session_and_bounded_regular_selection(self):
        window = self.import_window(drive=False, pilot=True, app='vault')
        key=self.import_root/'fixture.key'; key.write_bytes(b'synthetic-key-file')
        mode=QWebEnginePage.FileSelectOpen
        with patch('server_audio_permissions.choose_local_path',return_value=str(key)):
            self.assertEqual(server_audio_permissions.choose(window,mode),[str(key)])
        key.write_bytes(b'x'*(1024**2+1))
        with patch('server_audio_permissions.choose_local_path',return_value=str(key)),patch('server_audio_permissions.QMessageBox.warning'):
            self.assertEqual(server_audio_permissions.choose(window,mode),[])
        def revoke(*args):
            type(self).revoked=True
            return str(key)
        with patch('server_audio_permissions.choose_local_path',side_effect=revoke):
            self.assertEqual(server_audio_permissions.choose(window,mode),[])

    def test_real_blob_export_uses_review_and_private_exclusive_file(self):
        window = self.import_window(drive=False, pilot=True, app='vault')
        target=self.import_root/'export.kdbx'
        with patch('server_app_downloads.choose_local_path',return_value=str(target)) as choose:
            self.js(window,"const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['synthetic-ciphertext']));a.download='Lumen-Vault.kdbx';document.body.append(a);a.click()")
            self.wait(lambda:target.exists())
        self.assertEqual(target.read_bytes(),b'synthetic-ciphertext')
        self.assertEqual(target.stat().st_mode & 0o777,0o600)
        self.assertEqual(choose.call_count,1)
        self.assertFalse(list(Path(window._temporary.name).glob('export-*')))
