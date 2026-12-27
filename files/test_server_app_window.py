"""Real Qt/HTTPS against a local synthetic endpoint, not the Server auth/DB."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from html import escape
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch, PropertyMock
from urllib.parse import urlsplit
from uuid import uuid4

from PySide6.QtCore import QEvent, Qt, QUrl, QPoint, QDateTime, QTimer, QThread, QFileSystemWatcher, QSettings
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog, QDialog, QLineEdit, QComboBox
import shiboken6

from server_app_session import AppSession, Binding, SessionError
from server_app_window import ServerAppWindow, QWebEnginePage, QWebEngineScript, QWebEngineLoadingInfo
import lumen_connect
import lumen_service
from lumen_i18n import language

USER='73000000-0000-4000-8000-000000000001'
DEVICE='73000000-0000-4000-8000-000000000002'
FOLDER='73000000-0000-4000-8000-000000000003'
FILE='73000000-0000-4000-8000-000000000004'
SEAT_KEY='synthetic-seat-key-0123456789-abcdefghijklmnop'


class PrivateHostFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=Path(os.environ['LUMEN_HOST_TEST_ROOT']);root.mkdir(parents=True,exist_ok=True,mode=0o700)
        # A runtime folder of its own: the test never reaches or replaces the user's running service, and the
        # service it starts ends itself once the folder is removed.
        runtime = cls.enterClassContext(tempfile.TemporaryDirectory(prefix='lumen-run-'))
        cls.enterClassContext(patch.dict(os.environ, XDG_RUNTIME_DIR=runtime))
        cls.enterClassContext(patch.object(lumen_service, '_checked', None))
        # The pairing and the person's key sit where the service reads them, in its own configuration folder, as they
        # do in the product: the service is started below with this folder, and the Python side reads the same one.
        config_home = cls.enterClassContext(tempfile.TemporaryDirectory(prefix='lumen-cfg-'))
        cls.enterClassContext(patch.dict(os.environ, XDG_CONFIG_HOME=config_home))
        cls.enterClassContext(patch.object(lumen_connect, 'ROOT', Path(config_home) / 'lumen-server'))
        cls.enterClassContext(patch.object(lumen_connect, 'CONFIG', Path(config_home) / 'lumen-server' / 'connection.json'))
        cls.temp=tempfile.TemporaryDirectory(dir=root);cls.root=Path(cls.temp.name)
        settings=patch('server_app_window.QSettings',side_effect=lambda *args:QSettings(str(cls.root/'window-settings.ini'),QSettings.Format.IniFormat))
        settings.start();cls.addClassCleanup(settings.stop)
        cls.app=QApplication.instance() or QApplication([])
        # Two throwaway CAs; the server presents a certificate the first one signed. rustls, browsers and
        # Python's strict verification refuse a CA certificate as the server's own.
        cls.cert=cls.root/'ca.pem';cls.wrong_cert=cls.root/'unrelated-ca.pem';key=cls.root/'key.pem';leaf=cls.root/'leaf.pem'
        (cls.root/'leaf.ext').write_text('basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n'
                                         'extendedKeyUsage=serverAuth\nauthorityKeyIdentifier=keyid\n')
        commands=[['req','-x509','-newkey','rsa:2048','-nodes','-subj','/CN=Fixture '+name,'-days','1',
                   '-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign',
                   '-out',str(cert),'-keyout',str(cert.with_suffix('.key'))]
                  for name,cert in (('CA',cls.cert),('unrelated CA',cls.wrong_cert))]
        commands+=[['req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=localhost','-out',str(cls.root/'leaf.csr'),'-keyout',str(key)],
                   ['x509','-req','-days','1','-in',str(cls.root/'leaf.csr'),'-CA',str(cls.cert),'-CAkey',str(cls.cert.with_suffix('.key')),
                    '-set_serial','2','-extfile',str(cls.root/'leaf.ext'),'-out',str(leaf)]]
        for command in commands:
            subprocess.run(['openssl',*command],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.calls=[];cls.ticket_bearers=[];cls.revoked=False;cls.challenge='';cls.hold_write=False
        cls.write_started=threading.Event();cls.release_write=threading.Event()
        cls.upload_started=threading.Event();cls.release_upload=threading.Event()
        cls.inventory_started=threading.Event();cls.release_inventory=threading.Event()
        cls.check_started=threading.Event();cls.release_check=threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):self.handle_request()
            def do_POST(self):self.handle_request()
            def do_PUT(self):self.handle_request()
            def handle_request(self):
                # Chromium asks for the page's icon by itself, at its own time: nobody's call, neither the window's nor the page's.
                if self.path!='/favicon.ico':
                    cls.calls.append(dict(path=self.path,method=self.command,bearer=bool(self.headers.get('Authorization')),
                                          cookie=bool(self.headers.get('Cookie')),web='QtWebEngine' in self.headers.get('User-Agent','')))
                raw_body=self.rfile.read(int(self.headers.get('Content-Length','0')))
                body=raw_body if self.command=='PUT' else json.loads(raw_body or b'{}')
                status=200;cookie=False
                # An outage ends the connection without an answer, as while the Server restarts.
                if cls.gone or cls.page_gone and self.path.startswith('/?app='):self.close_connection=True;return
                if self.path=='/bridge/me':
                    status=cls.device_status or 200
                    data=dict(id=cls.native_user,device_id=cls.native_device,capabilities=cls.native_areas,
                              permissions_revision=cls.native_revision)
                elif self.path.startswith('/bridge/drive/'):
                    # Mock paired auth only; these routes are not proof of Server RLS.
                    if self.headers.get('Authorization')!='Bearer native-only-fixture' or self.headers.get('Cookie'):
                        status=403;data={}
                    elif self.path=='/bridge/drive/inventory':
                        if cls.hold_inventory:
                            cls.inventory_started.set();cls.release_inventory.wait(timeout=10)
                        data=dict(items=cls.drive_files,folders=[cls.folder],cursor='1',next=None)
                    elif self.path.startswith('/bridge/drive/changes?'):
                        data=dict(items=[],folders=[],cursor='1',more=False)
                    elif self.path.startswith('/bridge/drive/uploads/'):
                        parts=urlsplit(self.path).path.split('/');key=parts[4]
                        if self.command=='POST' and len(parts)==5:
                            cls.upload_requests.append(key);cls.upload_metadata.append(body)
                            if key not in cls.uploads:
                                cls.uploads[key]=dict(id=str(uuid4()),offset=0,size=body['size'],body=body,data=b'')
                            state=cls.uploads[key];data={k:state[k] for k in ('id','offset','size')}
                        else:
                            state=next(value for value in cls.uploads.values() if value['id']==key)
                            if self.command=='PUT':
                                if cls.hold_upload:
                                    cls.upload_started.set();cls.release_upload.wait(timeout=10)
                                state['data']+=body;state['offset']+=len(body);data=dict(offset=state['offset'])
                            elif parts[-1]=='finish':
                                meta=state['body']
                                data=dict(id=state['id'],family=FILE,version=1,revision=1,name=meta['name'],
                                    folder_id=meta['folder'],size=len(state['data']),sha256=hashlib.sha256(state['data']).hexdigest(),
                                    current=True,trashed=False,purpose='user')
                                if not cls.drive_files:cls.drive_files.append(data)
                            else:status=404;data={}
                    else:status=404;data={}
                elif self.path=='/bridge/apps/session-ticket':
                    cls.ticket_bearers.append(self.headers.get('Authorization'))
                    cls.challenge=body['challenge'];data=dict(ticket='t'*43,expires=(datetime.now(timezone.utc)+timedelta(seconds=29)).isoformat())
                elif self.path=='/bridge/apps/session-renew':
                    status=503 if cls.renewal_unavailable else 403 if cls.revoked or not self.headers.get('Authorization') or body!={'app':cls.app_kind,'session_hash':hashlib.sha256(('c'*43).encode()).hexdigest()} else 200
                    data=dict(user_id=USER,device_id=DEVICE,app=cls.app_kind,expires=(datetime.now(timezone.utc)+timedelta(seconds=899)).isoformat())
                    if status==200:cls.lapsed=False
                elif self.path=='/api/auth/desktop/exchange':
                    if (body['app']!=cls.app_kind or body['user_id']!=USER or body['device_id']!=DEVICE
                            or hashlib.sha256(body['verifier'].encode()).hexdigest()!=cls.challenge
                            or self.headers.get('Origin')!=cls.origin or self.headers.get('Authorization')):status=403
                    cookie=True;data=dict(user_id=USER,device_id=DEVICE,app=cls.app_kind,access='read',csrf='fixture',
                                          expires=(datetime.now(timezone.utc)+timedelta(seconds=899)).isoformat())
                elif self.path=='/bridge/connection':
                    data=dict(name='Demo', capabilities=['notes'], tasks=[], backup=None, memory=None)
                elif self.path=='/api/me':
                    profile = cls.profile_fields.copy()
                    if cls.hold_check:
                        cls.check_started.set();cls.release_check.wait(timeout=10)
                    status=403 if cls.revoked or 'lumen_session='+'c'*43 not in self.headers.get('Cookie','') else 200
                    status=401 if cls.lapsed else cls.me_status or status  # the Server refuses a session past its time
                    data=dict(user=dict(id=USER,device_id=DEVICE,desktop_app=cls.app_kind,device_kind='desktop',
                                        capabilities=[{'notes':'notes','compose':'translate','projects':'projects','code':'code','audio':'media','vault':'vault_sync','inbox':'inbox','photos':'photos','chat':'chat'}[cls.app_kind]],admin=False,csrf='fixture'))
                    data['user'].update(profile)
                elif self.path=='/api/translate':
                    if cls.hold_write:
                        cls.write_started.set();cls.release_write.wait(timeout=10)
                    status=403;data={'detail':'App jobs remain gated.'}
                elif self.path=='/api/ping':data={'cookie':'lumen_session='+'c'*43 in self.headers.get('Cookie','')}
                elif self.path=='/api/desktop/events/stream':
                    # One event and the end: the page's own stream then asks again by itself, as after a lost connection.
                    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                    self.wfile.write(b'retry: 200\nevent: ready\ndata: {}\n\n');return
                elif self.path.startswith('/api/chats/'):
                    self.send_response(200);self.send_header('Content-Type','image/png')
                    self.send_header('Content-Disposition','attachment; filename="picture.png"')
                    self.send_header('Content-Length','9');self.end_headers();self.wfile.write(b'synthetic');return
                elif self.path=='/bridge/events/stream?after=0' and cls.events is not None:
                    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                    for event,value in (('ready',dict(cursor=0,areas=['chat'])),('invalidate',dict(id=1,kind='chat.changed',area='chat'))):
                        self.wfile.write(('event: '+event+'\ndata: '+json.dumps(value)+'\nid: 1\n\n').encode())
                    self.wfile.flush();cls.events.wait(timeout=15);return
                elif self.path=='/bridge/events/stream?after=0':status=404;data={}
                elif self.path=='/inbox-message.html':
                    data='<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src blob:; base-uri \'none\'; form-action \'none\'"><title>Mail</title><body></body>'
                elif cls.preview_document is not None and urlsplit(self.path).path=='/api/code-library/'+FILE+'/code-document':
                    data=cls.preview_document
                else:
                    data=('''<!doctype html><html><title>Notes fixture</title><section class="knowledge-editor">
                        <input class="title-input" value="Own fixture note"><div class="note-rich-text" contenteditable="true">Own fixture text</div>
                        </section><script>window.fixtureDirty=false;document.addEventListener('input',()=>window.fixtureDirty=true);
                        window.addEventListener('beforeunload',e=>{if(window.fixtureDirty)e.preventDefault()});</script></html>'''
                        if cls.app_kind=='notes' else '<!doctype html><html><title>Compose fixture</title><textarea id="translation-text"></textarea>'
                        # What the page of the Server does when its scripts start: it reads its language from here.
                        '<script>window.languageAtStart=localStorage.getItem("lumen-language")</script></html>')
                raw=data.encode() if isinstance(data,str) else json.dumps(data).encode()
                self.send_response(status);self.send_header('Content-Type','text/html' if isinstance(data,str) else 'application/json')
                self.send_header('Content-Length',str(len(raw)))
                if cls.page_policy and self.path.startswith('/?app='):
                    self.send_header('Content-Security-Policy',cls.page_policy)
                if cls.preview_document is not None and urlsplit(self.path).path=='/api/code-library/'+FILE+'/code-document':
                    self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; frame-src about:; sandbox allow-scripts allow-forms; frame-ancestors 'self'")
                    self.send_header('X-Frame-Options','SAMEORIGIN')
                if cookie:self.send_header('Set-Cookie','lumen_session='+'c'*43+'; Path=/; Max-Age=900; Secure; HttpOnly; SameSite=Strict')
                self.end_headers();self.wfile.write(raw)
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(leaf,key)
        cls.server.socket=context.wrap_socket(cls.server.socket,server_side=True)
        cls.origin='https://127.0.0.1:'+str(cls.server.server_port)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=5)
        cls.app.processEvents();cls.temp.cleanup()

    def setUp(self):
        type(self).profile_fields={}
        type(self).app_kind='compose';type(self).hold_check=False
        type(self).preview_document=None;type(self).ticket_bearers=[]
        type(self).events=None;type(self).page_policy=None
        self.pair();self.addCleanup(shutil.rmtree,lumen_connect.CONFIG.parent,True)
        type(self).renewal_unavailable=False
        type(self).revoked=False;type(self).hold_write=False;type(self).me_status=None;type(self).device_status=None
        type(self).gone=False;type(self).page_gone=False;type(self).lapsed=False
        type(self).native_user=USER;type(self).native_areas=['translate'];type(self).native_revision=7
        type(self).native_device=DEVICE;type(self).hold_upload=False
        type(self).drive_files=[];type(self).uploads={};type(self).upload_requests=[];type(self).upload_metadata=[]
        type(self).folder=dict(id=FOLDER,name='Eigene Testkopien',parent_id=None,revision=1,trashed=False,can_write=True)
        self.upload_started.clear();self.release_upload.clear()
        type(self).hold_inventory=False;self.inventory_started.clear();self.release_inventory.clear()
        self.import_call_start=len(self.calls)
        self.write_started.clear();self.release_write.clear();self.windows=[]
        self.check_started.clear();self.release_check.clear()

    def tearDown(self):
        self.release_write.set();self.release_upload.set();self.release_inventory.set();self.release_check.set()
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
            for window in self.windows:window.close()
            self.wait(lambda:all(w._disposed for w in self.windows))
            for w in self.windows:w.deleteLater()
            self.app.processEvents();QTest.qWait(100)

    def wait(self,predicate,timeout=15000):
        end=time.monotonic()+timeout/1000
        while not predicate():
            if time.monotonic()>end:
                self.fail('Own Qt fixture timed out: '+repr([(w.session.state,w._live,w._loaded,
                    w._worker is not None) for w in self.windows])+' calls='+repr(self.calls[-8:]))
            self.app.processEvents();QTest.qWait(20)

    def pair(self,seat=True):
        """The paired Server as the product keeps it: `connection.json` and, once the person has connected the desktop in her
        browser, her own key beside it (`seat.json`), in the folder the service reads. `seat=False`: a pairing from before the key."""
        self.config=dict(server=self.origin,device_id=DEVICE,token='native-only-fixture',ca_file=str(self.cert))
        shutil.rmtree(lumen_connect.CONFIG.parent,ignore_errors=True)
        lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
        lumen_connect.save_seat(self.config,SEAT_KEY if seat else None)

    def js(self,window,source,world=0):
        result=[];window.page.runJavaScript(source,world,lambda value:result.append(value))
        self.wait(lambda:bool(result));return result[0]

    def window(self,*,pilot=False,app='compose',start=None):
        type(self).app_kind=app
        binding=Binding(self.origin,USER,DEVICE,app)
        session=AppSession(dict(server=self.origin,device_id=DEVICE,token='native-only-fixture',ca_file=str(self.cert)),binding)
        from server_app_window import _connection
        window=ServerAppWindow(session,self.root,pilot_connection=_connection()[1] if pilot else None)
        window.start_url=start;self.windows.append(window);window.show()
        self.wait(lambda:window._loaded or window.session.state not in ('disconnected','ready'))
        self.wait(lambda:window._loaded)
        return window

    def import_window(self,drive=True,*,pilot=False,app='compose',rights=()):
        type(self).native_areas=[{'notes':'notes','compose':'translate','projects':'projects','code':'code','audio':'media','vault':'vault_sync','inbox':'inbox','photos':'photos','chat':'chat'}[app]]+(['drive'] if drive else [])+list(rights)
        temp=tempfile.TemporaryDirectory(dir=self.root);self.addCleanup(temp.cleanup)
        self.import_root=Path(temp.name)
        env=patch.dict(os.environ,{'LUMEN_TOOLS_DATA':str(self.import_root/'tools')})
        env.start();self.addCleanup(env.stop)
        window=self.window(pilot=pilot,app=app);window.timer.stop();self.wait(lambda:window._worker is None)
        return window

    def note_input(self,window):
        self.js(window,"const field=document.querySelector('.note-rich-text');field.textContent='Own unsaved Notes text';"
                       "field.dispatchEvent(new Event('input',{bubbles:true}))")
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertIn('Own unsaved Notes text',window.session.draft(window._binding))


class EventChannelTest(PrivateHostFixture):
    """`bridge.events` of the built service as the server connection follows it."""
    def follow(self):
        seen=[]
        sync=SimpleNamespace(changed=lambda config,request,announce:seen.append(config))
        thread=threading.Thread(target=lumen_connect.follow_events,args=(sync,),daemon=True);thread.start()
        return thread,seen

    def test_a_change_arrives_at_once_and_a_changed_pairing_ends_the_channel(self):
        type(self).events=release=threading.Event();self.addCleanup(release.set)
        thread,seen=self.follow()
        end=time.monotonic()+10
        while not seen and time.monotonic()<end:time.sleep(.02)
        self.assertEqual(seen,[lumen_connect.read_config()])
        self.assertTrue(thread.is_alive())
        self.pair(seat=False);thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

    def test_a_server_without_the_channel_ends_it_at_once(self):
        thread,seen=self.follow();thread.join(timeout=10)
        self.assertEqual((thread.is_alive(),seen),(False,[]))


class AccountRoleTest(PrivateHostFixture):
    def open_connection(self, window):
        from lumen_connect_gui import ConnectionDialog
        action = next((a for a in window.actions() if a.text() == 'Serververbindung'), None)
        self.assertIsNotNone(action)
        action.trigger()
        dialog = window.findChild(ConnectionDialog)
        self.assertTrue(dialog.isVisible())
        return dialog

    def test_personal_notes_and_separate_dialog_keep_one_ticket_and_separate_roles(self):
        from lumen_connect_gui import ConnectionDialog
        from PySide6.QtWidgets import QCheckBox, QPushButton
        self.profile_fields.update(account_role='admin')
        window = self.import_window(drive=False, pilot=True, app='notes')
        self.assertEqual(window.session.seat, 'used')
        cookie = window.session.web_cookie()
        def pairing():
            return {p.name:p.read_bytes() for p in lumen_connect.CONFIG.parent.iterdir() if p.is_file()}
        before = pairing()
        with patch.object(lumen_connect, 'initialize_system_access') as initialize:
            other = ConnectionDialog()
            other.show()
            self.addCleanup(other.close)
            self.wait(lambda: other.panel.refresh_button.isEnabled())
            dialog = self.open_connection(window)
            panel = dialog.panel
            self.wait(lambda: panel.role.text().startswith('Verwalter'))
            self.assertEqual(panel.role.text(), 'Verwalter · Personen und Rollen verwaltest du im Web.')
            self.assertIn(self.origin, panel.identity.text())
            self.assertFalse(dialog.findChildren(QCheckBox))
            self.assertEqual([b.text() for b in dialog.findChildren(QPushButton) if b.isVisible()], ['Schließen'])
            self.assertEqual(other.panel.role.text(), 'Rolle unbekannt')
            self.assertTrue(other.panel.account.isVisible())
            self.assertTrue(window.session.usable and window._live)
            self.assertEqual(window.session.web_cookie(), cookie)
            self.assertEqual(len(self.ticket_bearers), 1)
            self.assertEqual([c['path'] for c in self.calls[self.import_call_start:] if c['method'] != 'GET'],
                             ['/bridge/apps/session-ticket', '/api/auth/desktop/exchange'])
            initialize.assert_not_called()
            self.assertTrue(before == pairing())

    def test_open_reads_once_and_unknown_profile_fits_the_dialog(self):
        from PySide6.QtWidgets import QScrollArea
        window = self.import_window(drive=False, pilot=True, app='notes')
        start = len(self.calls)
        dialog = self.open_connection(window)
        self.wait(lambda: dialog.panel.role.text() == 'Rolle unbekannt')
        self.app.processEvents()
        reads = [c for c in self.calls[start:] if c['path'] == '/api/me']
        with self.subTest('opening the window and its first activation are one read'):
            self.assertEqual(len(reads), 1)
        with self.subTest('browser account hint fits at default size'):
            self.assertEqual(dialog.findChild(QScrollArea).verticalScrollBar().maximum(), 0)
        for invalid in [None, False, 1, ['admin'], {}, 'owner']:
            self.profile_fields.update(account_role=invalid)
            window.verify()
            self.wait(lambda: window._worker is None)
            self.assertEqual(dialog.panel.role.text(), 'Rolle unbekannt')
            self.assertTrue(window.session.usable)

    def test_foreground_supersedes_pending_answer_and_refresh_does_not_flicker(self):
        window = self.import_window(drive=False, pilot=True, app='notes')
        type(self).hold_check = True
        self.profile_fields.update(account_role='admin')
        dialog = self.open_connection(window)
        self.wait(self.check_started.is_set)
        role = dialog.panel.role
        self.assertEqual(role.text(), 'Wird geladen …')
        seen = []
        original = role.setText
        with patch.object(role, 'setText', side_effect=lambda text: (seen.append(text), original(text))[-1]):
            self.profile_fields.update(account_role='member')
            QApplication.sendEvent(dialog, QEvent(QEvent.WindowActivate))
            self.release_check.set()
            self.wait(lambda: role.text().startswith('Mitglied'))
        self.assertFalse(any('Verwalter' in text for text in seen))
        member = 'Mitglied · Du kannst eigene und für dich freigegebene Inhalte nutzen.'
        self.assertEqual(role.text(), member)
        self.wait(lambda: window._worker is None)
        self.check_started.clear()
        self.release_check.clear()
        self.profile_fields.update(account_role='admin')
        window.timer.timeout.emit()
        self.wait(self.check_started.is_set)
        self.assertEqual(role.text(), member)
        self.release_check.set()
        self.wait(lambda: role.text().startswith('Verwalter'))
        # Personal confirmation expired. The same profile as on an old server.
        self.profile_fields.clear()
        QApplication.sendEvent(dialog, QEvent(QEvent.WindowActivate))
        self.wait(lambda: role.text() == 'Rolle unbekannt')
        self.assertTrue(window.session.usable)
        self.assertTrue(dialog.panel.account.isVisible())
        self.assertEqual(len(self.ticket_bearers), 1)

    def test_device_only_cannot_claim_admin_and_admin_session_is_still_rejected(self):
        self.pair(seat=False)
        self.profile_fields.update(account_role='admin')
        window = self.import_window(drive=False, pilot=True, app='notes')
        dialog = self.open_connection(window)
        self.wait(lambda: dialog.panel.role.text() == 'Rolle unbekannt')
        self.assertTrue(window.session.usable)
        self.profile_fields.update(admin=True)
        window.verify()
        self.wait(lambda: not window._live)
        self.assertEqual(window.session.state, 'identity')
        self.assertEqual(dialog.panel.role.text(), 'Rolle unbekannt')

    def test_replaced_pairing_clears_visible_role_before_pending_response(self):
        self.profile_fields.update(account_role='admin')
        window = self.import_window(drive=False, pilot=True, app='notes')
        dialog = self.open_connection(window)
        self.wait(lambda: dialog.panel.role.text().startswith('Verwalter'))
        type(self).hold_check = True
        window.verify()
        self.wait(self.check_started.is_set)
        self.pair()
        self.wait(lambda: window._pilot_invalid)
        self.assertEqual(dialog.panel.role.text(), 'Rolle unbekannt')
        self.release_check.set()
        self.wait(lambda: window._worker is None)
        self.assertEqual(dialog.panel.role.text(), 'Rolle unbekannt')
        self.assertFalse(window.session.usable)

    def test_revocation_clears_role_without_reconnecting(self):
        self.profile_fields.update(account_role='admin')
        window = self.import_window(drive=False, pilot=True, app='compose')
        dialog = self.open_connection(window)
        self.wait(lambda: dialog.panel.role.text().startswith('Verwalter'))
        type(self).revoked = True
        window.verify()
        self.wait(lambda: not window._live)
        self.assertEqual(dialog.panel.role.text(), 'Rolle unbekannt')
        self.assertFalse(window.session.usable)
        self.assertEqual(len(self.ticket_bearers), 1)


class WindowTest(PrivateHostFixture):
    def test_code_preview_runs_nested_sandbox_without_parent_or_native_access(self):
        window=self.import_window(drive=False,pilot=True,app='code')
        child="""<h1>Own nested preview</h1><script>
        let blocked=false;try{parent.document.body}catch(e){blocked=e.name==='SecurityError'};
        parent.postMessage({fixturePreview:true,text:document.querySelector('h1').textContent,
            parentBlocked:blocked,nativeMarker:typeof window.__lumenNativeAppLinks},'*');</script>"""
        type(self).preview_document=('<iframe sandbox="allow-scripts allow-forms" srcdoc="'+escape(child,quote=True)+'"></iframe>'
            "<script>addEventListener('message',e=>{if(e.source===document.querySelector('iframe').contentWindow&&e.data?.fixturePreview)parent.postMessage(e.data,'*')})</script>")
        url=self.origin+'/api/code-library/'+FILE+'/code-document?entry_revision=1&repo_revision=1&sha256='+('a'*64)+'&channel='+('b'*32)
        self.js(window,"const f=document.createElement('iframe');f.sandbox='allow-scripts allow-forms';"
            "addEventListener('message',e=>{if(e.source===f.contentWindow&&e.data?.fixturePreview)window.previewResult=e.data});"
            "f.src="+json.dumps(url)+";document.body.append(f)")
        self.wait(lambda:self.js(window,'window.previewResult?.fixturePreview') is True,timeout=4000)
        result=json.loads(self.js(window,'JSON.stringify(window.previewResult)'))
        self.assertEqual(result,dict(fixturePreview=True,text='Own nested preview',parentBlocked=True,nativeMarker='undefined'))
        self.assertTrue(window._live)
        self.assertTrue(window.session.binding.navigation(window.view.url().toString()))
        self.assertTrue(any(c['web'] and c['path']==url.removeprefix(self.origin) and c['cookie'] and not c['bearer'] for c in self.calls))

    def test_clicked_app_link_uses_fresh_source_and_a_separate_target_launcher(self):
        window=self.import_window(drive=False,pilot=True,app='code')
        url=self.origin+'/?app=notes&note='+FILE
        self.assertEqual(self.js(window,'window.__lumenNativeAppLinks'),1)
        self.js(window,"document.body.innerHTML="+json.dumps(
            '<a style="display:block;height:50px" href="'+url+'">Open saved note</a>'
            '<textarea>Own unsubmitted code request</textarea>'))
        before=window.view.url().toString()
        loads=[]
        window.page.loadingChanged.connect(lambda info:loads.append((info.url().toString(),info.status().name,info.errorCode())))
        with patch('interop_open.subprocess.Popen') as started:
            for main,kind in ((False,0),(True,QWebEnginePage.NavigationType.NavigationTypeOther)):
                self.assertFalse(window.page.acceptNavigationRequest(QUrl(url),kind,main))
            started.assert_not_called()
            self.wait(lambda:window.view.isVisible())
            window.view.setFocus()
            point=json.loads(self.js(window,'JSON.stringify((()=>{const r=document.querySelector("a").getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})())'))
            QTest.mouseClick(window.view.focusProxy() or window.view,Qt.LeftButton,pos=QPoint(int(point[0]),int(point[1])))
            self.wait(lambda:started.called or not window._live)
            self.assertTrue(started.called,repr(loads))
        command=started.call_args.args[0]
        self.assertEqual(command[2:4],['wissen','--ref'])
        from interop_data import Registry
        ref=Registry().resolve(command[4])
        self.assertEqual((ref['app'],ref['id']),('note',FILE))
        self.assertEqual(ref['locator'],dict(server=self.origin,account=USER))
        self.assertNotIn('native-only-fixture',json.dumps(command))
        self.assertNotIn('c'*43,json.dumps(command))
        self.assertEqual(window.view.url().toString(),before)
        self.assertEqual(self.js(window,'document.querySelector("textarea").value'),'Own unsubmitted code request')

    def test_app_link_denies_changed_connection_and_revoked_source(self):
        window=self.import_window(drive=False,pilot=True,app='code')
        url=self.origin+'/?app=note&note='+FILE
        with patch('interop_open.subprocess.Popen') as started:
            with patch.object(window,'_pilot_current',return_value=False):
                self.assertFalse(window.page.acceptNavigationRequest(QUrl(url),0,True))
                QTest.qWait(50)
            started.assert_not_called()
            type(self).revoked=True
            self.assertFalse(window.page.acceptNavigationRequest(QUrl(url),0,True))
            self.wait(lambda:not window._live)
            started.assert_not_called()

    def test_project_task_reference_reaches_the_existing_draft_aware_hook(self):
        window=self.import_window(drive=False,pilot=True,app='projects')
        reference=dict(version=2,app='projects',id=FOLDER,item_id=FILE,title='Own task',
                       locator=dict(server=self.origin,account=USER))
        self.js(window,'window.__lumenOpenReference=value=>{window.selectedReference=value;return true}')
        result=[];window.open_reference(reference,result.append);self.wait(lambda:bool(result))
        self.assertEqual(result,[True])
        self.assertEqual(self.js(window,'window.selectedReference.item_id'),FILE)

    def test_expected_link_cancel_does_not_hide_a_document_load_failure(self):
        from types import SimpleNamespace
        window=self.import_window(drive=False,pilot=True,app='code')
        url=self.origin+'/?app=note&note='+FILE
        window._cancelled_link=(url,window._generation,window.session._generation,window.page,window.view.url().toString())
        failure=SimpleNamespace(status=lambda:QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus,
                                errorCode=lambda:-3,url=lambda:QUrl(url))
        window._load_status(failure)
        self.assertFalse(window._live)

    def test_reference_selection_uses_current_app_hook_without_reloading_or_discarding(self):
        window=self.import_window(drive=False,pilot=True,app='notes');self.note_input(window)
        reference=dict(version=2,app='note',id=FILE,title='Own selected note',
                       locator=dict(server=self.origin,account=USER))
        self.js(window,"window.__lumenOpenReference=value=>{window.selectedReference=value;return false}")
        result=[];window.open_reference(reference,result.append);self.wait(lambda:bool(result))
        self.assertEqual(result,[False])
        self.assertEqual(self.js(window,'window.selectedReference.id'),FILE)
        self.assertEqual(self.js(window,"document.querySelector('.note-rich-text').textContent"),'Own unsaved Notes text')
        self.js(window,'window.__lumenOpenReference=()=>true')
        result=[];window.open_reference(reference,result.append);self.wait(lambda:bool(result))
        self.assertEqual(result,[True])
        with self.assertRaises(SessionError):
            window.open_reference(dict(reference,locator=dict(server=self.origin,account=FOLDER)),result.append)
        self.js(window,'delete window.__lumenOpenReference')
        result=[];window.open_reference(reference,result.append);self.wait(lambda:bool(result))
        self.assertEqual(result,[None])

    def test_reference_callback_is_rejected_after_native_connection_changes(self):
        window=self.import_window(drive=False,pilot=True,app='notes')
        reference=dict(version=2,app='note',id=FILE,title='Own selected note',
                       locator=dict(server=self.origin,account=USER))
        self.js(window,'window.__lumenOpenReference=()=>true')
        pending=[];result=[]
        with patch.object(window,'verify',side_effect=lambda **args:pending.append(args['ready'])):
            window.open_reference(reference,result.append)
        lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
        pending.pop()()
        self.assertEqual(result,[None])

    def test_reference_verification_failure_completes_once_without_selecting(self):
        window=self.import_window(drive=False,pilot=True,app='notes')
        reference=dict(version=2,app='note',id=FILE,title='Own selected note',
                       locator=dict(server=self.origin,account=USER))
        self.js(window,'window.__lumenOpenReference=()=>{window.selectedReference=true;return true}')
        result=[]
        with patch.object(window.session,'check',side_effect=OSError('Own synthetic disconnect')):
            window.open_reference(reference,result.append)
            self.wait(lambda:bool(result))
        self.assertEqual(result,[None]);self.assertFalse(self.js(window,'window.selectedReference === true'))

    def test_notes_failed_renewal_keeps_copy_only_for_same_binding_and_connection(self):
        window=self.import_window(drive=False,pilot=True,app='notes');self.note_input(window)
        type(self).renewal_unavailable=True
        window.session._deadline=window.session._clock()-1
        window.verify();self.wait(lambda:window.stack.currentWidget() is window.status_page and window._worker is None)
        self.wait(lambda:window.page.lifecycleState()==QWebEnginePage.LifecycleState.Frozen)
        self.assertTrue(window.copy.isVisible())
        self.assertTrue(window.copy.isEnabled())
        QApplication.clipboard().setText('Own recovery sentinel');window.copy.click()
        self.assertIn('Own unsaved Notes text',QApplication.clipboard().text())
        binding=window.session.binding
        window.session.binding=Binding(self.origin,FOLDER,DEVICE,'notes')
        QApplication.clipboard().setText('Own binding sentinel');window.copy_draft()
        self.assertEqual(QApplication.clipboard().text(),'Own binding sentinel')
        window.session.binding=binding
        lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
        QApplication.clipboard().setText('Own generation sentinel');window.copy_draft()
        self.assertEqual(QApplication.clipboard().text(),'Own generation sentinel')

    def test_notes_close_during_identity_worker_cancel_preserves_live_session_and_dom(self):
        window=self.import_window(drive=False,pilot=True,app='notes');self.note_input(window)
        window.timer.start();cookie=window.session._cookie;session_generation=window.session._generation
        type(self).hold_check=True;window.verify();self.wait(self.check_started.is_set)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Cancel) as question:
            window.close()
            self.assertEqual(window.session._cookie,cookie)
            self.assertEqual(window.session._generation,session_generation)
            self.assertTrue(window._live);self.assertTrue(window.timer.isActive())
            self.release_check.set();self.wait(lambda:question.called and not window._closing)
        self.assertTrue(window.session.usable);self.assertTrue(window._live)
        self.wait(lambda:window.stack.currentWidget() is window.view)
        self.assertEqual(self.js(window,"document.querySelector('.note-rich-text').textContent"),'Own unsaved Notes text')

    def theme_property(self, value):
        previous=self.app.property('lumenDesign')
        self.addCleanup(lambda:self.app.setProperty('lumenDesign',previous))
        if not hasattr(self,'_test_theme_watcher'):
            previous_watcher=getattr(self.app,'theme_watcher',None)
            self._test_theme_watcher=QFileSystemWatcher(self.app)
            self.app.theme_watcher=self._test_theme_watcher
            self.addCleanup(lambda:setattr(self.app,'theme_watcher',previous_watcher))
            self.addCleanup(self._test_theme_watcher.deleteLater)
        self.app.setProperty('lumenDesign',value)
        # Unit sender trigger only; separate A/B acceptance uses real persisted changes.
        self.app.theme_watcher.fileChanged.emit(str(self.root/'unit-theme-source'))

    def test_theme_start_script_never_targets_foreign_or_closing_page(self):
        self.theme_property('glass');window=self.window();other=self.window()
        window.timer.stop();other.timer.stop()
        for field in ('page','profile','view','_closing'):
            with self.subTest(field=field):
                original=getattr(window,field)
                setattr(window,field,True if field=='_closing' else getattr(other,field))
                try:
                    with patch.object(window.page,'scripts',side_effect=AssertionError('No script registration on an unbound or closing page')):
                        window._theme_changed(str(self.root/'unit-theme-source'))
                finally:setattr(window,field,original)

    def test_theme_initial_public_ids_are_mainframe_document_creation_data(self):
        for theme in ('glass','graphite','atelier','midnight'):
            with self.subTest(theme=theme):
                self.theme_property(theme);window=self.window()
                self.assertEqual(self.js(window,'window.__lumenDesktopTheme'),theme)
                scripts=window.page.scripts().find('Lumen desktop theme')
                self.assertEqual(len(scripts),1);script=scripts[0]
                self.assertEqual(script.name(),'Lumen desktop theme')
                self.assertEqual(script.worldId(),QWebEngineScript.ScriptWorldId.MainWorld)
                self.assertEqual(script.injectionPoint(),QWebEngineScript.InjectionPoint.DocumentCreation)
                self.assertFalse(script.runsOnSubFrames())
                self.assertNotIn('document.',script.sourceCode())

    def test_theme_live_clear_and_invalid_values_never_persist_or_write(self):
        self.theme_property('glass');window=self.window();window.timer.stop()
        self.js(window,"window.themeEvents=0;addEventListener('lumen-desktop-theme',()=>window.themeEvents++)")
        before=len(self.calls)
        for value,expected in [('atelier','atelier'),('clear',None),('frosted','atelier'),('frosted-dark','graphite'),('midnight','midnight'),
                               ('system',None),('graphite','graphite'),(['glass'],None),('<style>',None)]:
            with self.subTest(value=value):
                events=self.js(window,'window.themeEvents')
                self.theme_property(value)
                self.wait(lambda:self.js(window,'window.themeEvents')>events)
                self.assertEqual(self.js(window,'window.__lumenDesktopTheme ?? null'),expected or '')
                self.assertTrue(self.js(window,"localStorage.getItem('lumen-appearance')===null"))
        self.assertFalse(any(c['method']!='GET' for c in self.calls[before:]))
        self.assertFalse(any(c['path']=='/bridge/apps/session-ticket' for c in self.calls[before:]))

    @contextmanager
    def desktop_language(self,chosen,system='de'):
        """What `lumen_i18n.language()` resolves in this process: the saved `de`/`en`, or for `system` that of the system."""
        with patch.dict(os.environ),patch('lumen_i18n.saved_language',return_value=chosen),\
                patch('lumen_i18n.system_language',return_value=system):
            os.environ.pop('LUMEN_LANGUAGE',None)
            language.cache_clear()
            try:yield
            finally:language.cache_clear()

    def test_the_page_starts_in_the_language_of_the_window_in_every_app(self):
        """The page of the Server reads `lumen-language` when its scripts start, so the window gives it the language
        of the desktop (`de`/`en`) at the creation of the document, for every app and not only for Chat & Meet."""
        for app,chosen in (('compose','de'),('chat','en'),('audio','en'),('projects','en')):
            with self.subTest(app=app,language=chosen),self.desktop_language(chosen):
                window=self.import_window(drive=False,pilot=True,app=app)
                self.assertEqual(self.js(window,'window.languageAtStart'),chosen)
                self.assertEqual(self.js(window,"localStorage.getItem('lumen-language')"),chosen)
                scripts=window.page.scripts().find('Lumen desktop language')
                self.assertEqual(len(scripts),1);script=scripts[0]
                self.assertEqual(script.worldId(),QWebEngineScript.ScriptWorldId.MainWorld)
                self.assertEqual(script.injectionPoint(),QWebEngineScript.InjectionPoint.DocumentCreation)
                self.assertFalse(script.runsOnSubFrames())

    def test_a_window_on_the_system_language_gives_the_page_the_language_of_the_system(self):
        for system in ('en','de'):
            with self.subTest(system=system),self.desktop_language('system',system):
                self.assertEqual(self.js(self.import_window(drive=False,pilot=True,app='chat'),'window.languageAtStart'),system)

    def test_a_changed_language_reaches_the_next_window_and_only_the_language_key_is_written(self):
        for chosen in ('de','en','de'):
            with self.desktop_language(chosen):
                window=self.import_window(drive=False,pilot=True,app='chat')
            self.assertEqual(self.js(window,'window.languageAtStart'),chosen)
            # The theme has its own way in (`__lumenDesktopTheme`) and the cookie is the Server's own for the pages it writes.
            self.assertEqual(self.js(window,'Object.keys(localStorage).join()'),'lumen-language')
            self.assertNotIn('lumen-language',self.js(window,'document.cookie'))

    def test_the_status_page_buttons_and_title_of_a_window_speak_the_language_of_the_desktop(self):
        for chosen,status,retry,copy,note_copy,title in (
                ('de','App-Sitzung wird geprüft.','Erneut prüfen','Entwurf kopieren','Textkopie der ungespeicherten Notiz','Lumen Projekte'),
                ('en','Checking the app session.','Check again','Copy draft','Text copy of the unsaved note','Lumen Projects')):
            with self.subTest(language=chosen),self.desktop_language(chosen):
                window=self.import_window(drive=False,pilot=True,app='compose')
                self.assertEqual((window.status.text(),window.retry.text(),window.copy.text()),(status,retry,copy))
                self.assertEqual(self.import_window(drive=False,pilot=True,app='notes').copy.text(),note_copy)
                self.assertEqual(self.import_window(drive=False,pilot=True,app='projects').windowTitle(),title)

    def test_the_texts_of_a_blocked_window_speak_the_language_of_the_desktop(self):
        for chosen,trying,unavailable,unclear,ended in (
                ('de','Keine Verbindung zum Server. Lumen versucht es selbst weiter.',
                 'App-Sitzung nicht verfügbar. Eingaben werden nicht erneut gesendet.',
                 'Schreibbestätigung unklar. Kein erneutes Senden; Auftrag zuerst auf dem Server prüfen.',
                 'Sitzung beendet. Entwurf kopieren und die App erneut öffnen.'),
                ('en','No connection to the server. Lumen keeps trying on its own.',
                 'App session unavailable. Entries are not sent again.',
                 'Write confirmation unclear. Nothing is sent again; check the task on the server first.',
                 'Session ended. Copy the draft and reopen the app.')):
            with self.subTest(language=chosen),self.desktop_language(chosen):
                window=self.import_window(drive=False,pilot=True,app='compose')
                window.block('offline');self.assertEqual(window.status.text(),trying)
                window.block('cookie');self.assertEqual(window.status.text(),unavailable)
                window.session.uncertain=True;window.block('offline');self.assertEqual(window.status.text(),unclear)
                window.session.uncertain=False
                self.assertEqual(self.ended_text(window),ended)

    def ended_text(self,window):
        """The line a window shows when its session ended and cannot be renewed (verify, reconnecting)."""
        window._loaded=True
        with patch.object(type(window.session),'has_cookie',new_callable=PropertyMock,return_value=False),\
                patch.object(type(window.session),'can_renew',new_callable=PropertyMock,return_value=False):
            window.verify(reconnect=True)
        return window.status.text()

    def test_the_question_before_closing_with_unsent_input_speaks_the_language_of_the_desktop(self):
        for chosen,notes,other in (
                ('de','Ungespeicherte Notizänderungen verwerfen und schließen? Bereits gespeicherte Inhalte bleiben auf dem Server.',
                 'Ungesendete Eingaben verwerfen und schließen? Ein Serverauftrag kann weiterlaufen.'),
                ('en','Discard unsaved note changes and close? Content that is already saved stays on the server.',
                 'Discard unsent entries and close? A server task may keep running.')):
            for app,expected in (('notes',notes),('compose',other)):
                with self.subTest(language=chosen,app=app),self.desktop_language(chosen):
                    window=self.import_window(drive=False,pilot=True,app=app)
                    if app=='notes':self.note_input(window)
                    else:self.js(window,"const t=document.querySelector('#translation-text');t.value='Own unsent text';"
                                        "t.dispatchEvent(new Event('input',{bubbles:true}))")
                    asked=[]
                    def ask(parent,title,prompt,*rest):
                        asked.append(prompt);return QMessageBox.StandardButton.Discard
                    with patch.object(QMessageBox,'question',side_effect=ask):
                        window.close();self.wait(lambda:window._disposed)
                    self.assertEqual(asked,[expected])

    def test_a_window_without_web_engine_says_so_in_the_language_of_the_desktop(self):
        for chosen,text in (('de','Qt WebEngine fehlt. Diese Serveransicht ist nicht verfügbar.'),
                            ('en','Qt WebEngine is missing. This server view is unavailable.')):
            with self.subTest(language=chosen),self.desktop_language(chosen),patch('server_app_window.WEBENGINE',False):
                binding=Binding(self.origin,USER,DEVICE,'compose')
                window=ServerAppWindow(AppSession(self.config,binding),self.root);self.addCleanup(window.deleteLater)
                self.assertEqual(window.status.text(),text)

    def test_the_progress_titles_of_a_file_import_speak_the_language_of_the_desktop(self):
        for chosen,app_title,result_title in (('de','Lumen Drive · App-Freigabe wird geprüft …','Lumen Drive · Ergebnisfreigabe wird geprüft …'),
                                              ('en','Lumen Drive · Checking app permission …','Lumen Drive · Checking result permission …')):
            with self.subTest(language=chosen),self.desktop_language(chosen):
                window=self.import_window(drive=False,pilot=True,app='compose');titles=[]
                lease=SimpleNamespace(native_revision=lambda job:1,cancelled=threading.Event())
                with patch('interop_dialogs.run_job',side_effect=lambda parent,title,work:titles.append(title)):
                    window._run_import(lease,'token');window._publish_import(lease,{})
                self.assertEqual(titles,[app_title,result_title])

    def test_the_text_pilot_names_its_check_and_its_failure_in_the_language_of_the_desktop(self):
        import server_app_window
        name,desktop,display,quits=(self.app.applicationName(),self.app.desktopFileName(),
                                    self.app.applicationDisplayName(),self.app.quitOnLastWindowClosed())
        def restore():
            self.app.setApplicationName(name);self.app.setDesktopFileName(desktop)
            self.app.setApplicationDisplayName(display);self.app.setQuitOnLastWindowClosed(quits)
        self.addCleanup(restore)
        for chosen,check,failure in (('de','Lumen Compose · Private App-Sitzung wird geprüft …',
                                      'Die private App-Sitzung ist nicht verfügbar. Kein lokaler Ersatz wurde geöffnet.'),
                                     ('en','Lumen Compose · Checking private app session …',
                                      'The private app session is unavailable. No local substitute was opened.')):
            with self.subTest(language=chosen),self.desktop_language(chosen):
                titles=[];warned=[]
                def check_job(parent,title,work):
                    titles.append(title);return None
                with patch('interop_dialogs.run_job',side_effect=check_job):
                    self.assertEqual(server_app_window.run_text_pilot(self.app,self.root),1)
                def failing_job(parent,title,work):raise OSError('synthetic')
                with patch('interop_dialogs.run_job',side_effect=failing_job),\
                        patch.object(QMessageBox,'warning',side_effect=lambda parent,title,text:warned.append((title,text))):
                    self.assertEqual(server_app_window.run_text_pilot(self.app,self.root),1)
                self.assertEqual(titles,[check]);self.assertEqual(warned,[('Lumen Compose',failure)])

    def test_the_error_of_a_session_speaks_the_language_of_the_desktop(self):
        """`SessionError` carries the one line the windows show when a link of the Server cannot be opened."""
        for chosen,text in (('de','Die Lumen-App-Sitzung ist nicht verfügbar.'),('en','The Lumen app session is unavailable.')):
            with self.subTest(language=chosen),self.desktop_language(chosen):
                self.assertEqual(str(SessionError('identity')),text)

    def test_no_text_the_window_shows_is_left_out_of_tr(self):
        """A text of the window or of its Code host that reaches a label, button, title, question, progress dialog or
        error goes through `tr()` (the product name `Lumen Compose` is the same in every language; a text has a letter,
        so a `?` or a `/` joining an address is none)."""
        import server_app_window,server_code_host
        sinks=('QLabel','QPushButton','setText','setWindowTitle','setAccessibleName','QAction','AppHeader','warning','question',
            'run_job','choose_local_path','progress.emit','ValueError')
        for module in (server_app_window,server_code_host):
            source=Path(module.__file__).read_text(encoding='utf-8');tree=ast.parse(source)
            bare=[]
            def visit(node,translated=False):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='tr':translated=True
                if (isinstance(node,ast.Constant) and isinstance(node.value,str) and not translated
                        and node.value!='Lumen Compose' and re.search(r'[^\W\d_]',node.value)):
                    bare.append(node)
                # The condition of `a if app=='notes' else b` is no text of the window.
                for child in ([node.body,node.orelse] if isinstance(node,ast.IfExp) else ast.iter_child_nodes(node)):
                    visit(child,translated)
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and any(ast.get_source_segment(source,node.func).endswith(sink) for sink in sinks):
                    for argument in node.args:visit(argument)
                if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('text','prompt') for t in node.targets):
                    visit(node.value)
            with self.subTest(module=module.__name__):
                self.assertEqual([(n.lineno,n.value[:50]) for n in bare],[])

    def held_theme(self, window, pending):
        original=window.page.runJavaScript
        def run(source,*args):
            if '__lumenDesktopTheme' in source:pending.append(args[-1])
            else:original(source,*args)
        return patch.object(window.page,'runJavaScript',side_effect=run)

    def test_theme_all_three_reveal_callers_wait_for_latest_cosmetic_completion(self):
        from types import SimpleNamespace
        self.theme_property('glass')
        for caller in ('load','verify','cookie'):
            with self.subTest(caller=caller):
                window=self.window();window.timer.stop();pending=[]
                self.wait(lambda:window.stack.currentWidget() is window.view)
                window.stack.setCurrentWidget(window.status_page)
                with self.held_theme(window,pending):
                    if caller=='load':window._loaded_page(True)
                    elif caller=='verify':window._verified(SimpleNamespace(ok=True,deleteLater=lambda:None),window._generation)
                    else:window._cookie_added(window.profile,window._profile_cookie)
                    window.timer.stop();self.wait(lambda:len(pending)==1)
                    self.assertIs(window.stack.currentWidget(),window.status_page)
                    self.theme_property('atelier');self.wait(lambda:len(pending)==2)
                    pending[0](True);self.assertIs(window.stack.currentWidget(),window.status_page)
                    pending[1](True);self.assertIs(window.stack.currentWidget(),window.view)
                self.theme_property('glass');self.app.processEvents()

    def test_theme_late_completion_never_reveals_changed_context(self):
        self.theme_property('glass')
        for field in ('page','profile','view','binding','window_generation','session_generation','expired','blocked'):
            with self.subTest(field=field):
                window=self.window();window.timer.stop();pending=[]
                self.wait(lambda:window.stack.currentWidget() is window.view)
                window.stack.setCurrentWidget(window.status_page)
                with self.held_theme(window,pending):
                    window._loaded_page(True);self.wait(lambda:bool(pending))
                    original={}
                    if field in ('page','profile','view'):
                        original[field]=getattr(window,field);setattr(window,field,None)
                    elif field=='binding':original['_binding']=window._binding;window._binding=Binding(self.origin,USER,str(uuid4()),'compose')
                    elif field=='window_generation':window._generation+=1
                    elif field=='session_generation':window.session._generation+=1
                    elif field=='expired':window.session._deadline=0
                    else:window.block('offline')
                    try:pending[0](True);self.assertIs(window.stack.currentWidget(),window.status_page)
                    finally:
                        for key,value in original.items():setattr(window,key,value)

    def test_theme_close_cancel_applies_latest_without_reconnect_then_discard_cancels(self):
        self.theme_property('glass');window=self.window();window.timer.stop()
        self.js(window,"document.querySelector('textarea').value='Eigener Entwurf';document.querySelector('textarea').dispatchEvent(new Event('input',{bubbles:true}))")
        self.assertEqual(self.js(window,'window.__lumenComposeDraft',QWebEngineScript.ScriptWorldId.ApplicationWorld),'Eigener Entwurf')
        before=len(self.calls)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Cancel) as asked:
            window.close();self.wait(lambda:asked.called and not window._closing)
        self.assertFalse(window._disposed)
        self.theme_property('midnight')
        self.wait(lambda:self.js(window,'window.__lumenDesktopTheme')=='midnight')
        self.assertEqual(window.session.draft(window.session.binding),'Eigener Entwurf')
        self.assertFalse(any(c['method']=='POST' for c in self.calls[before:]))
        pending=[]
        with self.held_theme(window,pending):
            window._loaded_page(True);self.wait(lambda:bool(pending))
            with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
                window.close();self.wait(lambda:window._disposed)
            pending[0](True);self.theme_property('atelier');self.app.processEvents()
            self.assertTrue(window._disposed)

    def test_text_pilot_atomic_aba_without_import_lease_blocks_old_reconnect(self):
        window=self.import_window(drive=False,pilot=True);self.assertIsNone(window._import_lease)
        before=len(self.calls)
        lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(dict(self.config,token='changed-fixture')))
        lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
        window.verify();self.wait(lambda:window._pilot_invalid)
        self.assertFalse(window._live);self.assertEqual(window.session.state,'identity')
        self.assertFalse(window.retry.isEnabled());self.assertFalse(window.session.has_cookie)
        window.verify(reconnect=True);QTest.qWait(40)
        self.assertFalse(any(c['path'] in ('/bridge/apps/session-ticket','/api/auth/desktop/exchange') for c in self.calls[before:]))
        self.assertTrue(window.copy.isHidden())
        with patch.object(QApplication,'clipboard',side_effect=AssertionError('No clipboard in pilot')):window.copy_draft()

    def test_text_pilot_config_change_during_close_finishes_profile_cleanup(self):
        window=self.import_window(drive=False,pilot=True);path=window.profile.persistentStoragePath()
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
            window.close()
            lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(dict(self.config,token='changed-fixture')))
            self.wait(lambda:window._disposed)
        self.assertFalse(Path(path).exists())

    def test_text_bootstrap_worker_has_no_qt_and_only_translate_grant(self):
        from server_app_window import text_pilot_context
        from types import SimpleNamespace
        self.import_window(drive=False)
        profile=self.import_root/'bootstrap';(profile/'config/lumen-server').mkdir(parents=True,mode=0o700)
        config=profile/'config/lumen-server/connection.json'
        lumen_connect.save_private(config,json.dumps(self.config));results=[];errors=[]
        def boot():
            try:results.append(text_pilot_context(profile,SimpleNamespace(check=lambda:None)))
            except Exception as error:errors.append(type(error).__name__)
        with patch.object(lumen_connect,'CONFIG',config),patch('server_app_window.QUrl',side_effect=AssertionError('No Qt in worker')):
            thread=threading.Thread(target=boot);thread.start();thread.join(timeout=3)
            self.assertFalse(thread.is_alive());self.assertEqual(errors,[])
            self.assertEqual(results[0][1],Binding(self.origin,USER,DEVICE,'compose'))
            type(self).native_areas=['translate','drive']
            with self.assertRaises(SessionError):text_pilot_context(profile,SimpleNamespace(check=lambda:None))

    def test_import_lease_worker_uses_no_gui_and_is_invalid_after_block(self):
        window=self.import_window();observed=[];errors=[]
        def coordinator(parent,lease,token):
            def check():
                try:
                    with patch.object(parent,'_cookie_valid',side_effect=AssertionError('Worker touched Qt proof')):
                        lease.check();observed.append('worker-ready')
                except Exception as error:errors.append(type(error).__name__)
            worker=threading.Thread(target=check);worker.start();worker.join(timeout=2)
            parent.block('offline')
            try:lease.check()
            except SessionError:observed.append('blocked')
        with patch('server_file_import_ui.start_import',side_effect=coordinator):
            window._lumen_file_import();self.wait(lambda:len(observed)>=2 or bool(errors) or window._import_error)
        self.assertEqual(observed,['worker-ready','blocked']);self.assertEqual(errors,[])

    def test_import_without_native_drive_grant_never_calls_coordinator(self):
        window=self.import_window(drive=False);called=[]
        with patch('server_file_import_ui.start_import',side_effect=lambda *a:called.append(a)):
            window._lumen_file_import();self.wait(lambda:window._import_error is not None)
        self.assertEqual(called,[]);self.assertIsNone(window._import_reference)

    def test_import_atomic_config_aba_invalidates_even_equal_end_scope(self):
        window=self.import_window();observed=[]
        def coordinator(parent,lease,token):
            original=lumen_connect.connection_scope(self.config)
            lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(dict(self.config,token='different-fixture')))
            lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
            observed.append(lumen_connect.connection_scope(lumen_connect.read_config())==original)
            try:lease.check()
            except SessionError:observed.append('denied')
            self.app.processEvents()
        with patch('server_file_import_ui.start_import',side_effect=coordinator):
            window._lumen_file_import();self.wait(lambda:bool(observed))
        self.assertEqual(observed,[True,'denied']);self.assertIsNone(window._import_reference)

    def import_dialogs(self,path,*,cancel_picker=False,before_review=lambda:None):
        errors=[];timer=QTimer();timer.setInterval(5);self.addCleanup(timer.stop)
        def answer():
            dialog=QApplication.activeModalWidget()
            if dialog is None or dialog.property('hostFixtureAnswered'):return
            try:
                if isinstance(dialog,QFileDialog):
                    dialog.setProperty('hostFixtureAnswered',True)
                    if cancel_picker:dialog.reject();return
                    dialog.setDirectory(str(path.parent))
                    def choose():
                        if not shiboken6.isValid(dialog):return
                        dialog.findChild(QLineEdit,'fileNameEdit').setText(str(path));dialog.accept()
                    QTimer.singleShot(50,choose)
                elif isinstance(dialog,QDialog) and dialog.windowTitle()=='Lumen Drive · Datei übernehmen':
                    dialog.setProperty('hostFixtureAnswered',True);before_review()
                    combo=dialog.findChild(QComboBox);combo.setCurrentIndex(combo.findData(FOLDER));dialog.accept()
                elif isinstance(dialog,QMessageBox) and dialog.windowTitle()=='Lumen Drive · Übernahme prüfen':
                    dialog.setProperty('hostFixtureAnswered',True);dialog.done(QMessageBox.StandardButton.Yes)
            except Exception as error:
                errors.append(type(error).__name__);dialog.reject()
        timer.timeout.connect(answer);timer.start();return errors

    def reference(self):
        return dict(app='files',kind='drive_file',id=FILE,title='Eigene Testkopie.txt',
                    locator=dict(server=self.origin,account=USER)),dict(id=FILE,version=1,revision=1)

    def test_import_real_coordinator_https_same_window_and_done_has_no_upload(self):
        from interop_data import Registry
        window=self.import_window();other=self.window();other.timer.stop();delivered=[];foreign=[]
        window.import_reference_ready.connect(lambda ref,resolved:delivered.append((ref,resolved,threading.get_ident())))
        other.import_reference_ready.connect(lambda *args:foreign.append(args))
        path=self.import_root/'Synthetisches Original.txt';content=b'Own native HTTPS import fixture\n';path.write_bytes(content)
        errors=self.import_dialogs(path);start=len(self.calls)
        window._lumen_file_import();self.wait(lambda:bool(delivered) or window._import_error)
        self.assertEqual(errors,[]);self.assertEqual(len(delivered),1);self.assertEqual(foreign,[])
        ref,resolved,thread_id=delivered[0]
        self.assertEqual(thread_id,threading.get_ident());self.assertEqual(ref['id'],FILE)
        self.assertEqual(set(ref),{'app','kind','id','title','locator'})
        self.assertEqual(set(resolved),{'id','version','revision'});self.assertEqual(resolved['version'],1)
        self.assertEqual(window._import_reference,dict(reference=ref,resolved=resolved))
        self.assertIsNone(other._import_reference);self.assertEqual(path.read_bytes(),content)
        self.assertEqual(next(iter(self.uploads.values()))['data'],content)
        self.assertEqual(set(self.upload_metadata[0]),{'name','size','sha256','folder','replaces','revision','mime'})
        calls=self.calls[start:]
        self.assertTrue(any(c['path']=='/api/me' and not c['bearer'] for c in calls))
        self.assertTrue(all(c['bearer'] and not c['cookie'] and not c['web'] for c in calls if '/bridge/drive/' in c['path']))
        html=self.js(window,'document.documentElement.outerHTML')
        self.assertNotIn('native-only-fixture',html);self.assertNotIn(str(path),html)
        self.assertEqual(self.js(window,'typeof qt'),'undefined')
        rows=Registry(self.import_root/'tools').history();self.assertEqual(len(rows),1);self.assertEqual(rows[0]['state'],'done')
        uploads=list(self.upload_requests)
        window._lumen_file_import(rows[0]['id']);self.wait(lambda:len(delivered)==2 or window._import_error)
        self.assertEqual(len(delivered),2);self.assertEqual(self.upload_requests,uploads)
        self.assertFalse(any(c['path']=='/api/translate' and c['method']=='POST' for c in self.calls[start:]))

    def test_import_native_picker_cancel_leaves_no_request_or_reference(self):
        from interop_data import Registry
        window=self.import_window();errors=self.import_dialogs(self.import_root/'unused',cancel_picker=True)
        window._lumen_file_import();self.wait(lambda:window._import_error is not None)
        self.assertEqual(errors,[]);self.assertEqual(Registry(self.import_root/'tools').history(),[])
        self.assertIsNone(window._import_reference);self.assertEqual(self.upload_requests,[])

    def test_import_close_waits_for_real_chunk_job_then_explicit_same_request_resume(self):
        from interop_data import Registry
        window=self.import_window();type(self).hold_upload=True;order=[];close_seen=[]
        page,profile=window.page,window.profile
        page.destroyed.connect(lambda *_:order.append('page'));profile.destroyed.connect(lambda *_:order.append('profile'))
        path=self.import_root/'Close fixture.txt';path.write_bytes(b'Own cancel chunk fixture')
        errors=self.import_dialogs(path);watch=QTimer();watch.setInterval(5);self.addCleanup(watch.stop)
        def close_during_chunk():
            if not self.upload_started.is_set() or close_seen:return
            jobs=[j for j in window.findChildren(QThread) if j.isRunning()]
            # Noted in the job's own thread: a queued note is lost when the window frees the finished job first.
            for job in jobs:job.finished.connect(lambda:order.append('job'),Qt.ConnectionType.DirectConnection)
            window.close()
            close_seen.append((len(jobs),window._disposed,shiboken6.isValid(page),shiboken6.isValid(profile)))
            self.release_upload.set()
        watch.timeout.connect(close_during_chunk);watch.start()
        window._lumen_file_import();self.wait(lambda:window._disposed);watch.stop()
        self.assertEqual(errors,[]);self.assertEqual(len(close_seen),1)
        count,disposed,page_alive,profile_alive=close_seen[0]
        self.assertGreaterEqual(count,1);self.assertEqual((disposed,page_alive,profile_alive),(False,True,True))
        self.assertLess(order.index('job'),order.index('page'));self.assertLess(order.index('page'),order.index('profile'))
        registry=Registry(self.import_root/'tools');rows=registry.history();self.assertEqual(len(rows),1)
        token=rows[0]['id'];self.assertEqual(rows[0]['state'],'pending');self.assertEqual(len(self.upload_requests),1)
        self.assertFalse(any(c['path'].endswith('/finish') for c in self.calls[self.import_call_start:]));self.assertIsNone(window._import_reference)
        resumed=self.window();resumed.timer.stop();delivered=[]
        resumed.import_reference_ready.connect(lambda *args:delivered.append(args))
        QTest.qWait(50);self.assertEqual(len(self.upload_requests),1)
        type(self).hold_upload=False;resumed._lumen_file_import(token)
        self.wait(lambda:bool(delivered) or resumed._import_error)
        self.assertEqual(len(delivered),1);self.assertEqual(registry.request(token)['state'],'done')
        self.assertEqual(len(set(self.upload_requests)),1);self.assertEqual(len(self.upload_requests),2)
        self.assertEqual(len(self.drive_files),1);self.assertFalse(any(c['method']=='DELETE' for c in self.calls[self.import_call_start:]))

    def test_import_progress_cancel_keeps_profile_and_same_pending_request(self):
        from interop_data import Registry
        window=self.import_window();type(self).hold_upload=True;cancelled=[];leases=[];signals=[];after=[]
        window.import_reference_ready.connect(lambda *args:signals.append(args))
        path=self.import_root/'Cancel fixture.txt';path.write_bytes(b'Own progress cancel fixture')
        errors=self.import_dialogs(path);watch=QTimer();watch.setInterval(5);self.addCleanup(watch.stop)
        def cancel():
            if not self.upload_started.is_set() or cancelled:return
            dialog=QApplication.activeModalWidget()
            if dialog is None:return
            leases.append(window._import_lease);dialog.reject();after.append(len(self.calls))
            # Root: Job cancellation gates in-flight work; lease expires in finally.
            cancelled.extend(j.cancelled.is_set() for j in window.findChildren(QThread)
                             if j.isRunning() and hasattr(j,'cancelled'))
            self.release_upload.set()
        watch.timeout.connect(cancel);watch.start()
        window._lumen_file_import();self.wait(lambda:window._import_error is not None);watch.stop()
        self.assertEqual(errors,[]);self.assertEqual(cancelled,[True]);self.assertFalse(window._disposed)
        self.assertEqual(signals,[])
        with self.assertRaises(SessionError):leases[0].check()
        QTest.qWait(50)
        self.assertEqual([c for c in self.calls[after[0]:] if c['path'].startswith('/bridge/')],[])
        self.assertTrue(shiboken6.isValid(window.profile));self.assertTrue(window._live)
        rows=Registry(self.import_root/'tools').history();self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['state'],'pending');self.assertEqual(len(set(self.upload_requests)),1)
        self.assertIsNone(window._import_reference);self.assertFalse(any(c['path'].endswith('/finish') for c in self.calls[self.import_call_start:]))

    def test_import_late_accept_requires_fresh_native_and_app_grants(self):
        cases=('account','device','revision','drive','compose','app_revoked','expired')
        for case in cases:
            with self.subTest(case=case):
                type(self).native_user=USER;type(self).native_device=DEVICE;type(self).native_revision=7;type(self).revoked=False
                window=self.import_window();signals=[];leases=[]
                window.import_reference_ready.connect(lambda *args:signals.append(args))
                def coordinator(parent,lease,token):
                    leases.append(lease);lease.accept_import(*self.reference())
                    if case=='account':type(self).native_user=str(uuid4())
                    elif case=='device':type(self).native_device=str(uuid4())
                    elif case=='revision':type(self).native_revision+=1
                    elif case=='drive':type(self).native_areas=['translate']
                    elif case=='compose':type(self).native_areas=['drive']
                    elif case=='app_revoked':type(self).revoked=True
                    elif case=='expired':parent.session._deadline=0
                with patch('server_file_import_ui.start_import',side_effect=coordinator):
                    window._lumen_file_import();self.wait(lambda:window._import_error is not None)
                self.assertEqual(len(leases),1);self.assertEqual(signals,[]);self.assertIsNone(window._import_reference)
                with self.assertRaises(SessionError):leases[0].check()

    def test_import_cancel_during_inventory_performs_no_later_io(self):
        window=self.import_window();type(self).hold_inventory=True;cancelled=[];after=[];signals=[];leases=[]
        window.import_reference_ready.connect(lambda *args:signals.append(args))
        watch=QTimer();watch.setInterval(5);self.addCleanup(watch.stop)
        def cancel():
            if not self.inventory_started.is_set() or cancelled:return
            dialog=QApplication.activeModalWidget()
            if dialog is None:return
            leases.append(window._import_lease);dialog.reject();cancelled.append(True);after.append(len(self.calls))
            self.release_inventory.set()
        watch.timeout.connect(cancel);watch.start()
        window._lumen_file_import();self.wait(lambda:window._import_error is not None);watch.stop()
        self.assertEqual(cancelled,[True]);self.assertEqual(signals,[]);self.assertEqual(self.upload_requests,[])
        with self.assertRaises(SessionError):leases[0].check()
        self.assertEqual([c['path'] for c in self.calls[after[0]:] if c['path'].startswith('/bridge/')],[])

    def test_import_actual_page_or_profile_change_and_worker_accept_are_denied(self):
        window=self.import_window();other=self.window();other.timer.stop();observed=[]
        def coordinator(parent,lease,token):
            foreign=QWebEnginePage(parent.profile,parent);page=parent.page;profile=parent.profile
            parent.view.setPage(foreign)
            try:
                try:lease.accept_import(*self.reference())
                except SessionError:observed.append('page')
            finally:parent.view.setPage(page);foreign.deleteLater()
            parent.profile=other.profile
            try:
                try:lease.accept_import(*self.reference())
                except SessionError:observed.append('profile')
            finally:parent.profile=profile
            def accept():
                try:lease.accept_import(*self.reference())
                except SessionError:observed.append('thread')
            thread=threading.Thread(target=accept);thread.start();thread.join(timeout=2)
        with patch('server_file_import_ui.start_import',side_effect=coordinator):
            window._lumen_file_import();self.wait(lambda:len(observed)==3 or window._import_error)
        self.assertEqual(observed,['page','profile','thread']);self.assertIsNone(window._import_reference)

    def test_import_watch_rearms_after_atomic_aba_and_old_callback_cannot_cancel_new_lease(self):
        window=self.import_window();leases=[];observed=[]
        def coordinator(parent,lease,token):
            leases.append(lease)
            if len(leases)==1:
                lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(dict(self.config,token='changed-fixture')))
                self.wait(lambda:parent._import_lease is None)
                lumen_connect.save_private(lumen_connect.CONFIG,json.dumps(self.config))
                QTest.qWait(40)
            else:
                sibling=lumen_connect.CONFIG.parent/'unrelated';sibling.write_text('Own fixture')
                QTest.qWait(30);lease.check()
                parent._fresh_import(leases[0],lambda:observed.append('old callback ran'))
                lease.check();observed.append('new lease valid')
        with patch('server_file_import_ui.start_import',side_effect=coordinator):
            window._lumen_file_import();self.wait(lambda:bool(leases) and not window._import_running)
            window._lumen_file_import();self.wait(lambda:len(leases)==2 and not window._import_running)
        self.assertEqual(observed,['new lease valid'])
        self.assertIn(str(lumen_connect.CONFIG),window._connection_watcher.files())
        self.assertIsNone(window._import_reference)
        for lease in leases:
            with self.assertRaises(SessionError):lease.check()

    def test_import_cookie_removal_and_reconnect_never_revive_old_lease(self):
        window=self.import_window();old=[];signals=[]
        window.import_reference_ready.connect(lambda *args:signals.append(args))
        def coordinator(parent,lease,token):
            old.append(lease);parent.profile.cookieStore().deleteAllCookies()
            self.wait(lambda:parent._import_lease is None)
        with patch('server_file_import_ui.start_import',side_effect=coordinator):
            window._lumen_file_import();self.wait(lambda:bool(old) and not window._import_running)
        window.verify();self.wait(lambda:window._worker is None)
        with self.assertRaises(SessionError):old[0].accept_import(*self.reference())
        self.assertEqual(signals,[]);self.assertIsNone(window._import_reference)

    def test_native_https_cookie_boundary_and_no_global_bridge(self):
        window=self.window()
        self.assertEqual(self.js(window,'document.cookie'),'')
        self.assertEqual(self.js(window,'typeof qt'),'undefined')
        self.assertNotIn('native-only-fixture',self.js(window,'document.documentElement.outerHTML'))
        self.js(window,"fetch('/api/me').then(r=>r.json()).then(v=>window.fixtureMe=v.user.desktop_app)")
        self.wait(lambda:self.js(window,'window.fixtureMe')=='compose')
        self.assertTrue(any(c['web'] and c['path']=='/api/me' and c['cookie'] and not c['bearer'] for c in self.calls))
        self.assertTrue(all(not c['bearer'] for c in self.calls if c['path'].startswith('/api/')))

    def test_profile_isolation_navigation_and_permissions(self):
        first=self.window();second=self.window()
        self.assertIsNot(first.profile,second.profile)
        self.assertNotEqual(first.profile.persistentStoragePath(),second.profile.persistentStoragePath())
        self.assertEqual(first.profile.persistentCookiesPolicy().name,'NoPersistentCookies')
        first.profile.cookieStore().deleteAllCookies();QTest.qWait(100)
        self.js(second,"fetch('/api/ping').then(r=>r.json()).then(v=>window.fixtureCookie=v.cookie)")
        self.wait(lambda:self.js(second,'window.fixtureCookie') is True)
        for url in ['https://other.test/','file:///etc/passwd',self.origin+'/?app=vault&presentation=desktop',
                    self.origin+'/?app=translate&presentation=desktop&ticket=fixture','javascript:alert(1)']:
            self.assertFalse(first.page.acceptNavigationRequest(QUrl(url),0,True))
        self.assertFalse(first.page.acceptNavigationRequest(QUrl(first.session.url),0,False))
        self.assertIsNone(first.page.createWindow(0));self.assertEqual(first.page.chooseFiles(0,[],[]),[])
        other_origin=self.origin.replace('127.0.0.1','localhost')
        self.js(second,"fetch("+json.dumps(other_origin+'/api/foreign-resource')+
                ").then(()=>window.foreignRequest='allowed').catch(()=>window.foreignRequest='blocked')")
        self.wait(lambda:self.js(second,'window.foreignRequest')=='blocked')
        self.assertFalse(any(c['path']=='/api/foreign-resource' for c in self.calls))

    def test_projects_code_and_audio_use_the_existing_private_host(self):
        for kind,title in (('projects','Lumen Projekte'),('code','Lumen Code'),('audio','Lumen Audio Studio')):
            with self.subTest(kind=kind):
                window=self.import_window(drive=False,pilot=True,app=kind)
                self.assertEqual(window.windowTitle(),title)
                self.assertTrue(window.session.usable)
                self.assertTrue(window.profile.isOffTheRecord())
                self.assertEqual(window.session.binding.app,kind)
                self.js(window,"document.body.innerHTML='<main><textarea>Own unsent draft</textarea></main>';window.addEventListener('beforeunload',e=>e.preventDefault())")
                self.js(window,"document.querySelector('textarea').dispatchEvent(new Event('input',{bubbles:true}))")
                QTest.qWait(20);self.app.processEvents()
                captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
                self.assertEqual(window.session.draft(window._binding),'Own unsent draft')
                self.assertTrue(window._copy_allowed())
                if kind=='audio':
                    window.block('offline')
                    self.wait(lambda:window.page.lifecycleState()==QWebEnginePage.LifecycleState.Discarded)
                    self.assertFalse(window._loaded)
                    window.verify(reconnect=True);self.wait(lambda:window._live and window._loaded)
                with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
                    window.close();self.wait(lambda:window._disposed)

    def test_audio_input_requires_explicit_same_origin_permission_and_current_generation(self):
        from server_audio_permissions import permission,choose
        from PySide6.QtWebEngineCore import QWebEnginePermission
        window=self.import_window(drive=False,pilot=True,app='audio')
        class Permission:
            def __init__(self,origin,kind):self.url=origin;self.kind=kind;self.granted=self.denied=0
            def origin(self):return QUrl(self.url)
            def permissionType(self):return self.kind
            def isValid(self):return True
            def grant(self):self.granted+=1
            def deny(self):self.denied+=1
        kind=QWebEnginePermission.PermissionType.MediaAudioCapture
        for origin,requested in ((self.origin+'/',QWebEnginePermission.PermissionType.MediaVideoCapture),('https://foreign.invalid/',kind)):
            value=Permission(origin,requested)
            with patch.object(QMessageBox,'exec',side_effect=AssertionError('No foreign or video prompt')):permission(window,value)
            self.assertEqual((value.granted,value.denied),(0,1))
        value=Permission(self.origin+'/',kind)
        with patch.object(QMessageBox,'exec',return_value=QMessageBox.No):permission(window,value)
        self.assertEqual((value.granted,value.denied),(0,1))
        value=Permission(self.origin+'/',kind)
        with patch.object(QMessageBox,'exec',return_value=QMessageBox.Yes):permission(window,value)
        self.assertEqual((value.granted,value.denied),(1,0))
        path=self.import_root/'explicit.wav';path.write_bytes(b'RIFFown-fixture')
        with patch('server_audio_permissions.choose_local_path',return_value=str(path)):
            self.assertEqual(choose(window,QWebEnginePage.FileSelectionMode.FileSelectOpen),[str(path)])
        def changed(*args):window._generation+=1;return str(path)
        with patch('server_audio_permissions.choose_local_path',side_effect=changed):
            self.assertEqual(choose(window,QWebEnginePage.FileSelectionMode.FileSelectOpen),[])
        with patch('server_audio_permissions.choose_local_path',side_effect=AssertionError('No directory or multiple file chooser')):
            self.assertEqual(choose(window,QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple),[])

    def test_profile_is_offrecord_with_memory_only_storage_policies(self):
        window=self.window();profile=window.profile
        self.assertTrue(profile.isOffTheRecord(),'A named temporary directory is not an off-the-record profile')
        self.assertEqual(profile.storageName(),'')
        self.assertEqual(profile.persistentCookiesPolicy().name,'NoPersistentCookies')
        self.assertEqual(profile.httpCacheType().name,'MemoryHttpCache')
        self.assertEqual(profile.persistentPermissionsPolicy().name,'StoreInMemory')
        self.assertEqual(len(profile.additionalTrustedCertificates()),1)

    def test_local_storage_and_probe_cookie_stay_in_their_own_profile(self):
        first=self.window();second=self.window();marker='synthetic-otr-storage-probe'
        self.js(first,"localStorage.setItem('lumen-storage-probe',"+json.dumps(marker)+
                ");document.cookie='lumen_probe="+marker+"; Max-Age=3600; Path=/; Secure; SameSite=Strict'")
        self.assertEqual(self.js(first,"localStorage.getItem('lumen-storage-probe')"),marker)
        self.assertIn('lumen_probe='+marker,self.js(first,'document.cookie'))
        self.assertTrue(self.js(second,"localStorage.getItem('lumen-storage-probe')===null"))
        self.assertNotIn('lumen_probe=',self.js(second,'document.cookie'))

    def test_isolated_draft_survives_react_unmount_revoke_and_never_auto_replays(self):
        window=self.window()
        self.js(window,"document.querySelector('textarea').value='Nicht gesendet';document.querySelector('textarea').dispatchEvent(new Event('input',{bubbles:true}))")
        self.assertEqual(self.js(window,'typeof window.__lumenComposeDraft'),'undefined')
        self.js(window,"document.querySelector('textarea').remove()")
        type(self).revoked=True;window.verify()
        self.wait(lambda:window.stack.currentWidget() is window.status_page)
        self.wait(lambda:window.session.draft(window.session.binding)=='Nicht gesendet')
        self.assertFalse(window.session.usable)
        self.assertFalse(any(c['path']=='/api/translate' for c in self.calls))
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Cancel):
            window.close();self.app.processEvents();self.assertFalse(window._disposed)

    def test_empty_remount_preserves_draft_and_user_can_clear(self):
        self.app.setQuitOnLastWindowClosed(False)
        window=self.window();draft='Nicht gesendeter Entwurf'
        window.timer.stop();window.activateWindow();QTest.qWait(500)
        window.view.setFocus()
        self.js(window,"document.querySelector('textarea').focus()")
        QTest.mouseClick(window.view.focusProxy(),Qt.LeftButton,Qt.NoModifier,QPoint(25,20))
        QTest.qWait(100)
        QTest.keyClicks(window.view.focusProxy(),draft)
        QTest.qWait(100)
        self.assertEqual(self.js(window,"document.querySelector('textarea').value"),draft)
        self.wait(lambda:self.js(window,"document.querySelector('textarea').value")==draft)
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window.session.binding),draft)
        self.js(window,"document.querySelector('textarea').remove();const field=document.createElement('textarea');"
                       "field.id='translation-text';document.body.append(field)")
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window.session.binding),draft,
                         'An empty DOM remount must not erase the bound unsent draft')
        self.js(window,"const other=document.createElement('input');document.body.append(other);"
                       "other.value='Anderes Feld';other.dispatchEvent(new Event('input',{bubbles:true}))")
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window.session.binding),draft)
        window.view.setFocus()
        self.js(window,"document.querySelector('textarea').focus();document.addEventListener('input',e=>{"
                       "if(e.target.id==='translation-text' && e.target.value==='')window.fixtureUserClear=e.isTrusted})")
        QTest.mouseClick(window.view.focusProxy(),Qt.LeftButton,Qt.NoModifier,QPoint(25,20))
        QTest.qWait(100)
        QTest.keyClicks(window.view.focusProxy(),'Bewusst leeren')
        self.wait(lambda:self.js(window,"document.querySelector('textarea').value")=='Bewusst leeren')
        QTest.keyClick(window.view.focusProxy(),Qt.Key_A,Qt.ControlModifier)
        QTest.keyClick(window.view.focusProxy(),Qt.Key_Backspace)
        self.wait(lambda:self.js(window,"document.querySelector('textarea').value")=='')
        self.assertTrue(self.js(window,'window.fixtureUserClear'))
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window.session.binding),'')

    def pause(self,window):
        window.block('offline');window.timer.stop()  # resumed by hand here; the window's own attempts are tested apart
        self.wait(lambda:window.page.lifecycleState()==QWebEnginePage.LifecycleState.Frozen)

    def test_same_cookie_resumes_after_fresh_identity_check_without_new_ticket(self):
        window=self.window()
        self.js(window,"document.querySelector('textarea').value='Reconnect-Entwurf';"
                       "document.querySelector('textarea').dispatchEvent(new Event('input',{bubbles:true}))")
        self.js(window,"fetch('/api/ping').then(r=>r.json()).then(v=>window.cookieBefore=v.cookie)")
        self.wait(lambda:self.js(window,'window.cookieBefore') is True)
        tickets=sum(c['path']=='/bridge/apps/session-ticket' for c in self.calls)
        self.pause(window);window.verify()
        self.wait(lambda:window._worker is None and window._live
                  and window.stack.currentWidget() is window.view,timeout=3000)
        self.js(window,"fetch('/api/ping').then(r=>r.json()).then(v=>window.cookieAfter=v.cookie)")
        self.wait(lambda:self.js(window,'window.cookieAfter') is True)
        self.js(window,"document.querySelector('textarea').remove();const field=document.createElement('textarea');"
                       "field.id='translation-text';document.body.append(field)")
        captured=[];window._capture(lambda:captured.append(True));self.wait(lambda:bool(captured))
        self.assertEqual(window.session.draft(window.session.binding),'Reconnect-Entwurf')
        self.assertEqual(sum(c['path']=='/bridge/apps/session-ticket' for c in self.calls),tickets)

    def test_removed_or_expired_profile_cookie_is_not_reinserted_on_resume(self):
        for expired in (False,True):
            with self.subTest(expired=expired):
                window=self.window();removed=[]
                cookie=QNetworkCookie.parseCookies(window.session.web_cookie())[0]
                window.profile.cookieStore().cookieRemoved.connect(lambda c:removed.append(bytes(c.name())))
                self.pause(window)
                if expired:
                    cookie.setExpirationDate(QDateTime.currentDateTimeUtc().addSecs(-30))
                    window.profile.cookieStore().setCookie(cookie,QUrl(self.origin))
                else:window.profile.cookieStore().deleteAllCookies()
                self.wait(lambda:b'lumen_session' in removed)
                window.verify();self.wait(lambda:window._worker is None)
                self.assertFalse(window._live)
                self.assertIs(window.stack.currentWidget(),window.status_page)

    def test_changed_profile_cookie_while_paused_cannot_resume(self):
        window=self.window();cookie=QNetworkCookie.parseCookies(window.session.web_cookie())[0]
        changed=[];window.profile.cookieStore().cookieAdded.connect(lambda c:changed.append(bytes(c.value())))
        self.pause(window);cookie.setValue(b'd'*43)
        window.profile.cookieStore().setCookie(cookie,QUrl(self.origin))
        self.wait(lambda:b'd'*43 in changed)
        window.verify();self.wait(lambda:window._worker is None)
        self.assertFalse(window._live)
        self.assertEqual(window.session.state,'identity');self.assertFalse(window.retry.isEnabled())
        self.assertIs(window.stack.currentWidget(),window.status_page)

    def test_revoked_session_cannot_resume_with_its_old_profile_cookie(self):
        window=self.window();self.pause(window);type(self).revoked=True
        window.verify();self.wait(lambda:window._worker is None)
        self.assertFalse(window._live);self.assertEqual(window.session.state,'expired')

    def test_different_profile_cannot_supply_resume_cookie_proof(self):
        window=self.window();other=self.window();original=window.profile
        self.pause(window);window.profile=other.profile
        try:
            window.verify();self.wait(lambda:window._worker is None)
            self.assertFalse(window._live)
        finally:window.profile=original

    def test_tls_callback_rejects_and_uncertain_write_keeps_host_locked(self):
        window=self.window()
        class Error:
            rejected=False
            def rejectCertificate(self):self.rejected=True
        error=Error();window._certificate(error)
        self.assertTrue(error.rejected);self.assertFalse(window._live)
        self.assertIs(window.stack.currentWidget(),window.status_page)
        window.session.uncertain=True;window.block('offline')
        self.assertTrue(window.session.uncertain)
        window.verify();self.wait(lambda:window._worker is None)
        self.assertFalse(window._live)

    def test_real_web_tls_error_keeps_content_blocked(self):
        session=AppSession(dict(server=self.origin,device_id=DEVICE,token='native-only-fixture',
                               ca_file=str(self.wrong_cert)),Binding(self.origin,USER,DEVICE,'compose'))
        window=ServerAppWindow(session,self.root);self.windows.append(window)
        # Separate fixture trust: native HTTPS valid, WebEngine trusts an unrelated CA.
        session._config['ca_file']=str(self.cert);window.show()
        self.wait(lambda:session.state=='tls')
        self.assertFalse(window._live);self.assertFalse(window._loaded)
        self.assertIs(window.stack.currentWidget(),window.status_page)

    def test_all_apps_renew_expired_session_without_reloading_or_replaying_writes(self):
        for app in ('notes','projects','code','compose','audio','vault','inbox'):
            with self.subTest(app=app):
                type(self).native_areas=[{'notes':'notes','projects':'projects','code':'code','compose':'translate','audio':'media','vault':'vault_sync','inbox':'inbox','photos':'photos'}[app]]
                window=self.window(app=app);window.timer.stop()
                self.js(window,"window.ownUnsavedFixture='Eigener ungesendeter Entwurf';document.querySelector('textarea,input').value=window.ownUnsavedFixture")
                page=window.page;cookie=window.session._cookie
                tickets=sum(c['path']=='/bridge/apps/session-ticket' for c in self.calls)
                writes=sum(c['path'].startswith('/api/') and c['method']!='GET' for c in self.calls)
                window.session._deadline=0;window.verify(reconnect=True)
                self.wait(lambda:window._worker is None and window._live)
                self.assertIs(window.page,page);self.assertEqual(window.session._cookie,cookie)
                self.assertEqual(self.js(window,'window.ownUnsavedFixture'),'Eigener ungesendeter Entwurf')
                self.assertEqual(self.js(window,"document.querySelector('textarea,input').value"),'Eigener ungesendeter Entwurf')
                self.assertEqual(sum(c['path']=='/bridge/apps/session-ticket' for c in self.calls),tickets)
                self.assertEqual(sum(c['path'].startswith('/api/') and c['method']!='GET' for c in self.calls),writes)
                with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
                    window.close();self.wait(lambda:window._disposed)

    def test_close_destroys_page_before_profile_and_removes_temporary_storage(self):
        window=self.window();storage=Path(window.profile.persistentStoragePath())
        destroyed=[]
        window.page.destroyed.connect(lambda:destroyed.append('page'))
        window.profile.destroyed.connect(lambda:destroyed.append('profile'))
        window.close();self.wait(lambda:not storage.exists())
        self.assertTrue(window._disposed);self.assertEqual(destroyed,['page','profile'])

    def test_the_ticket_goes_with_the_persons_key_and_the_window_stays_quiet(self):
        window=self.window()
        self.assertEqual(self.ticket_bearers,['Bearer '+SEAT_KEY]);self.assertEqual(window.session.seat,'used')
        self.assertTrue(window.seat_hint.isHidden())

    def test_a_desktop_not_connected_once_more_since_the_update_keeps_its_windows_working(self):
        """The update comes before the person connects the desktop once more: her pairing has no key. The service finds the
        pairing, sends the ticket with the device token as before, and the window works and says in one calm line what to do."""
        import seat_notice
        self.pair(seat=False)
        window=self.window()
        self.assertEqual(self.ticket_bearers,['Bearer native-only-fixture'])
        self.assertTrue(window.session.usable and window._loaded)
        self.assertEqual((window.session.seat,window.seat_hint.text()),('missing',seat_notice.text('missing',window=True)))
        self.assertFalse(window.seat_hint.isHidden())

    def test_a_window_whose_pairing_the_service_does_not_hold_still_gets_its_session(self):
        """The pairing is not in the service's own folder (a profile of its own): nothing to lend, so the ticket goes as any
        other request, with the caller's token, and the window works."""
        shutil.rmtree(lumen_connect.CONFIG.parent)
        window=self.window()
        self.assertEqual(self.ticket_bearers,['Bearer native-only-fixture'])
        self.assertTrue(window.session.usable and window._loaded);self.assertEqual(window.session.seat,'missing')

    def test_a_service_started_after_the_proof_was_read_still_lends_the_key_to_the_next_request(self):
        """`ask` starts or replaces the service, whose proof is new at every start; a proof read before that is refused by a
        service that holds the key. The real service and the real client: the request is not lost, and it goes with the key."""
        lumen_service.ask(dict(op='hello'));lumen_service.ask(dict(op='quit'))
        self.assertEqual(lumen_service.seat_proof(),'')
        ticket,state=lumen_connect.request_seated(self.config,'/bridge/apps/session-ticket',dict(app='compose',challenge='c'*64),timeout=10)
        self.assertEqual((state,len(ticket['ticket'])),('used',43))
        self.assertEqual(self.ticket_bearers,['Bearer '+SEAT_KEY])


    # What `useDesktopShare` of the Server's page does (web/src/app-routes.ts), with what arrived kept for the test.
    SHARE_HOOK="""window.__lumenOpenReference=()=>false;window.got=[];let armed;
        window.__lumenShare=(text,files)=>{
          if(armed)removeEventListener('keydown',armed,true);
          if(!files){got.push({text,files:[]});return true}
          const input=document.createElement('input');input.type='file';input.multiple=true;
          input.onchange=async()=>got.push({text,files:await Promise.all([...input.files].map(async f=>[f.name,f.size,(await f.text()).slice(0,12)]))});
          armed=e=>{if(e.key!=='F24')return;e.preventDefault();removeEventListener('keydown',armed,true);input.click()};
          addEventListener('keydown',armed,true);return true};true"""

    def share_window(self):
        window=self.import_window(drive=False,pilot=True,app='chat')
        self.wait(lambda:window.view.isVisible())
        return window

    def test_share_into_chat_hands_the_picked_files_to_the_open_window_and_sends_nothing(self):
        from server_notes_handoffs import Requests
        window=self.share_window();requests=Requests(window)
        # A window that just opened: the page's hook is not there yet, what was handed over waits for it.
        requests.activate({'share':json.dumps(dict(text='früh',paths=[]))});QTest.qWait(700)
        self.assertEqual(len(requests.pending),1)
        self.js(window,self.SHARE_HOOK)
        self.wait(lambda:not requests.pending)
        self.assertEqual(self.js(window,'got.splice(0).map(value=>value.text).join()'),'früh')
        plan=self.import_root/'Plan.pdf';plan.write_bytes(b'%PDF one')
        photo=self.import_root/'Dach Foto.jpg';photo.write_bytes(b'j'*3000)
        # A draft with the cursor in it: the key that opens the chooser writes nothing there.
        self.js(window,"const d=document.querySelector('#translation-text');d.value='Mein Entwurf';d.focus();true")
        loads=[];window.page.loadingChanged.connect(lambda info:loads.append(info.status().name))
        before=window.view.url().toString();calls=len(self.calls)
        answer='Die Antwort\nmit „Zeilen“, \'Anführung\' und </script> \u2028'
        for text,paths in (('',[plan]),('',[plan,photo]),(answer,[])):
            requests.activate({'share':json.dumps(dict(text=text,paths=[str(path) for path in paths]))})
        self.wait(lambda:self.js(window,'got.length')==3 and not requests.pending)
        got=sorted(json.loads(self.js(window,'JSON.stringify(got)')),key=lambda value:len(value['files']))
        one=['Plan.pdf',8,'%PDF one']
        self.assertEqual(got,[dict(text=answer,files=[]),dict(text='',files=[one]),
                              dict(text='',files=[one,['Dach Foto.jpg',3000,'j'*12]])])
        self.assertEqual((loads,window.view.url().toString(),window._offered),([],before,None))
        self.assertEqual(self.js(window,"document.querySelector('#translation-text').value"),'Mein Entwurf')
        self.assertEqual([call for call in self.calls[calls:] if call['method']!='GET'],[])
        # „+“ afterwards asks her again, as before.
        with patch('server_audio_permissions.choose',return_value=[]) as dialog:
            window.page.chooseFiles(QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple,[],[])
        dialog.assert_called_once()

    def test_share_into_chat_with_an_older_server_says_so_and_waits_for_a_page_that_still_starts(self):
        from server_notes_handoffs import Requests
        window=self.share_window();answers=[]
        window.share_in('x',[],answers.append);self.wait(lambda:len(answers)==1)  # neither hook: the page still starts
        self.js(window,'window.__lumenOpenReference=()=>false;true')  # an older Server: the first hook only
        window.share_in('x',[],answers.append);self.wait(lambda:len(answers)==2)
        self.assertEqual(answers,[None,False])
        requests=Requests(window)
        with patch.object(QMessageBox,'warning') as warned:
            requests.activate({'share':json.dumps(dict(text='x',paths=[]))})
            self.wait(lambda:warned.called and not requests.pending)
            QTest.qWait(500)
        warned.assert_called_once()
        self.assertIn('Lumen Server',warned.call_args.args[2])

    def test_share_into_chat_keeps_nothing_for_a_later_chooser_and_a_locked_window_says_so(self):
        from server_notes_handoffs import Requests
        window=self.share_window();plan=self.import_root/'Plan.pdf';plan.write_bytes(b'%PDF one');answers=[]
        self.js(window,'window.__lumenShare=()=>true;true')  # takes it and opens no chooser
        window.share_in('',[str(plan)],answers.append);self.wait(lambda:bool(answers))
        self.assertEqual((answers,window._offered),([None],None))
        window.share_in('',[str(plan)],answers.append);self.wait(lambda:window._offered is not None)
        window.block('offline')
        self.assertIsNone(window._offered)
        window.share_in('',[str(plan)],answers.append)
        self.wait(lambda:len(answers)==3)
        self.assertEqual(answers,[None,None,None])
        requests=Requests(window)
        requests.activate({'share':json.dumps(dict(text='',paths=[str(plan)]))})
        requests.pending[0]=(requests.pending[0][0],0)  # its time is over
        with patch.object(QMessageBox,'warning') as warned:requests.next()
        self.assertFalse(requests.pending)
        self.assertIn('Serververbindung',warned.call_args.args[2])


if __name__=='__main__':unittest.main()
