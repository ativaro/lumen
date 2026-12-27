"""Private server-app host; object links open separately authorized native apps."""
from pathlib import Path
from dataclasses import dataclass, replace
import os
import stat
import tempfile
import threading
import hashlib
import json
import time
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, QDateTime, QEvent, QFileSystemWatcher, Signal, QLockFile, Slot, QSettings
from PySide6.QtGui import QAction, QKeyEvent, QPalette
from PySide6.QtNetwork import QNetworkCookie, QSslCertificate
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget, QVBoxLayout, QLabel, QPushButton, QStackedWidget, QMessageBox
from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from studio_design import font
from lumen_qt import is_deleted
from lumen_i18n import tr, language
from server_app_session import (AppSession, SessionError, APPS, APP_NAMES, Binding, origin, meeting_service,
                                meeting_services)
import lumen_connect

DEFAULT_SIZES = {'code': (1531, 1410), 'audio': (1400, 1399),
                 'projects': (1866, 1159), 'notes': (1658, 1015)}
# How often an open window reads its session, and how often a locked one tries again on its own.
POLL_MS, RETRY_MS = 2000, 5000
HANGS_MS = 3000  # a page asked before its window closes that says nothing for so long hangs

try:
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineProfileBuilder,
        QWebEngineScript, QWebEngineSettings, QWebEngineUrlRequestInterceptor, QWebEngineLoadingInfo)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    WEBENGINE = True
except ImportError:
    WEBENGINE = False


# Isolated world, main frame only; it exposes no native objects or credentials.
DRAFT_SCRIPT = '''(() => {
 const capture=event=>{const input=document.querySelector('#translation-text');
   if(event && event.target!==input)return;
   if(!event && typeof window.__lumenComposeDraft==='string')return;
   if(input && typeof input.value==='string' && input.value.length<=1048576)
     window.__lumenComposeDraft=input.value;};
 document.addEventListener('input',capture,true);
 document.addEventListener('change',capture,true);
 new MutationObserver(()=>capture()).observe(document,{childList:true,subtree:true});
 capture();
})()'''
DRAFT_READ = "window.__lumenComposeDraft ?? ''"
APP_DRAFT_SCRIPT = """(() => {
 const capture=()=>{
  const warning=new Event('beforeunload',{cancelable:true});
  window.__lumenAppAsks=!window.dispatchEvent(warning);
  if(!window.__lumenAppAsks){window.__lumenAppDraft='';return;}
  window.__lumenAppDraft=Array.from(document.querySelectorAll(
   'main textarea,main input[type=text],main input:not([type]),dialog[open] textarea,dialog[open] input[type=text]'))
   .map(el=>el.value).filter(Boolean).join('\\n\\n').slice(0,262000);
 };
 document.addEventListener('input',()=>setTimeout(capture,0),true);
 document.addEventListener('change',()=>setTimeout(capture,0),true);
 window.__lumenCaptureAppDraft=capture;
})()"""
# Its words, and beside them whether it would ask before it goes: a file or a recording only it holds has no words.
# As JSON text: a list does not come back from `runJavaScript`.
APP_DRAFT_READ = ("window.__lumenCaptureAppDraft?.(); "
                  "JSON.stringify([window.__lumenAppDraft ?? '', window.__lumenAppAsks === true])")
PRIVATE_DRAFT_SCRIPT = """window.__lumenPrivateDraft=()=>{
 const warning=new Event('beforeunload',{cancelable:true});
 return window.dispatchEvent(warning)?'':'unsaved';
};"""
PRIVATE_DRAFT_READ = "window.__lumenPrivateDraft?.() ?? ''"

NOTES_DRAFT_SCRIPT = '''(() => {
 const capture=()=>{
   const note=document.querySelector('.knowledge-editor');
   if(!note)return;
   const warning=new Event('beforeunload',{cancelable:true});
   if(window.dispatchEvent(warning)){window.__lumenNotesDraft='';return;}
   const text=(note.querySelector('.title-input')?.value ?? '')+'\\n\\n'+
     (note.querySelector('.note-rich-text')?.innerText ?? '');
   window.__lumenNotesDraft=new TextEncoder().encode(text).length<=1048576 ? text :
     text.slice(0,262000)+'\\n\\n[Textkopie gekürzt]';
 };
 window.__lumenCaptureNotesDraft=capture;
 document.addEventListener('input',()=>setTimeout(capture,0),true);
 document.addEventListener('change',()=>setTimeout(capture,0),true);
 new MutationObserver(capture).observe(document,{childList:true,subtree:true,characterData:true,
   attributes:true,attributeFilter:['disabled']});
 capture();
})()'''
NOTES_DRAFT_READ = "window.__lumenCaptureNotesDraft?.(); window.__lumenNotesDraft ?? ''"
# The page of Chat & Meet says that no meeting is open, or that this one was left.
MEETING_OVER = "!!document.querySelector('.ch-page:not([data-meeting]), .mt-after')"
# She is in one, not at its entrance: the button for leaving is there.
MEETING_ON = "!!document.querySelector('.mt-leave')"


def _desktop_theme():
    value=QApplication.instance().property('lumenDesign')
    from appearance_tokens import FROSTED_HOST_THEMES
    if isinstance(value,str) and value in FROSTED_HOST_THEMES:
        return FROSTED_HOST_THEMES[value]
    return value if type(value) is str and value in ('glass','graphite','atelier','midnight') else None


def _theme_source(value):
    assignment='delete window.__lumenDesktopTheme' if value is None else 'window.__lumenDesktopTheme='+json.dumps(value)
    return assignment+";window.dispatchEvent(new Event('lumen-desktop-theme'));true"


def _connection():
    """A scope is not a generation: retain the actual private file identity too."""
    try:
        path=lumen_connect.CONFIG
        if not path.is_absolute() or path.resolve()!=path:raise ValueError
        def stamp():
            s=path.lstat();parent=path.parent.stat()
            if (not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode & 0o077
                    or s.st_size>65536 or parent.st_uid!=os.getuid() or parent.st_mode & 0o022):raise ValueError
            return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,parent.st_dev,parent.st_ino)
        before=stamp();config=lumen_connect.read_config()
        if stamp()!=before:raise ValueError
        return config,(str(path),before,lumen_connect.connection_scope(config),config.get('ca_file'))
    except (OSError,ValueError,KeyError,TypeError):raise SessionError('connection') from None


@dataclass(frozen=True)
class ImportLease:
    window: object
    binding: object
    permissions_revision: int
    session: object
    generation: int
    connection: tuple
    cancelled: object
    destroyed: object
    gui_thread: int
    page: object
    profile: object

    def check(self):
        # Worker checks must never call Qt, including page/profile identity helpers.
        try:
            if (self.cancelled.is_set() or self.destroyed.is_set() or self.session.binding!=self.binding
                    or self.session._generation!=self.generation or not self.session.usable
                    or _connection()[1]!=self.connection or not self.session.usable
                    or self.session._generation!=self.generation
                    or self.cancelled.is_set()):raise SessionError('context')
        except SessionError:
            self.cancelled.set();raise

    def native_revision(self,job):
        job.check();self.check();config,_=_connection()
        me=lumen_connect.request(config,'/bridge/me',timeout=10)
        job.check();self.check()
        revision=me.get('permissions_revision')
        if (me.get('id')!=self.binding.account or me.get('device_id')!=self.binding.device
                or type(revision) is not int or revision<0
                or self.permissions_revision>=0 and revision!=self.permissions_revision
                or not isinstance(me.get('capabilities'),list)
                or not {'drive',APPS[self.binding.app][1]}<=set(me['capabilities'])):raise SessionError('identity')
        return revision

    def accept_import(self,reference,resolved):
        if threading.get_ident()!=self.gui_thread:raise SessionError('thread')
        self.window._accept_import(self,reference,resolved)


class Call(QThread):
    def __init__(self, function, parent):
        super().__init__(parent); self.function = function; self.ok = False

    def run(self):
        try:self.function(); self.ok = True
        except Exception:pass  # Only fixed native status text crosses the UI boundary.


def text_pilot_context(profile,job):
    if lumen_connect.CONFIG!=profile/'config/lumen-server/connection.json':raise SessionError('profile')
    job.check();config,stamp=_connection()
    if urlsplit(origin(config['server'])).hostname not in ('127.0.0.1','localhost','::1'):raise SessionError('origin')
    me=lumen_connect.request(config,'/bridge/me',timeout=10)
    job.check()
    if (_connection()[1]!=stamp or me.get('device_id')!=config.get('device_id')
            or me.get('capabilities')!=['translate'] or type(me.get('permissions_revision')) is not int
            or me['permissions_revision']<0):raise SessionError('identity')
    binding=Binding(config['server'],me.get('id'),me.get('device_id'),'compose')
    return config,binding,stamp


def run_text_pilot(app,profile):
    from interop_dialogs import run_job
    from tools_app import forward_window,listen_window
    from lumen_activation import present
    app.setApplicationName('lumen-translate');app.setDesktopFileName('lumen-translate')
    app.setQuitOnLastWindowClosed(False)
    try:
        context=run_job(None,tr('Lumen Compose · Private App-Sitzung wird geprüft …'),lambda job:text_pilot_context(profile,job))
        if context is None:return 1
        config,binding,stamp=context
        identity=json.dumps([binding.origin,binding.account,binding.device,binding.app])
        root=profile/'runtime'/('compose-'+hashlib.sha256(identity.encode()).hexdigest()[:24])
        if root.is_symlink() or root.resolve()!=root:raise SessionError('profile')
        root.mkdir(mode=0o700,exist_ok=True)
        if root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077:raise SessionError('profile')
        if forward_window(root,{},private=True):return 0
        lock=QLockFile(str(root/'window.lock'))
        if not lock.tryLock(0):
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                if forward_window(root,{},private=True):return 0
                time.sleep(.05)
            raise SessionError('busy')
        try:
            window=ServerAppWindow(AppSession(config,binding),root,pilot_connection=stamp)
            server=listen_window(window,lambda _:present(window),root=root)
            app.setApplicationDisplayName('Lumen Compose');app.setQuitOnLastWindowClosed(True)
            window.show()
            try:return app.exec()
            finally:server.close()
        finally:lock.unlock()
    except (OSError,ValueError):
        QMessageBox.warning(None,'Lumen Compose',tr('Die private App-Sitzung ist nicht verfügbar. Kein lokaler Ersatz wurde geöffnet.'))
        return 1


if WEBENGINE:
    class OriginRequests(QWebEngineUrlRequestInterceptor):
        def __init__(self, window, parent):
            super().__init__(parent); self.window = window

        def interceptRequest(self, info):
            w = self.window
            url = info.requestUrl().toString()
            # The service a meeting runs on, in Chat & Meet alone and only where the Server's own page says it is.
            meeting = meeting_service(url) in w._meeting_services
            if not w._live or not w.session.usable or not (meeting or w.session.binding.resource(url)):
                info.block(True); return
            if meeting:w._meeting = True
            info.setHttpHeader(b'Authorization', b'')

    class BoundPage(QWebEnginePage):
        def __init__(self, profile, window):
            super().__init__(profile, window); self.window = window
            self.newWindowRequested.connect(self._new_window)

        def _new_window(self, request):
            """A `target="_blank"` link of Chat & Meet after a real click: a file of the chat is saved, a thing of
            another Lumen app opens in that app on this desktop, every other https address goes to the person's browser:
            the own Server's other pages and this chat's messages too. No window opens here; everything else stays closed."""
            window=self.window
            if not (window._binding.app=='chat' and request.isUserInitiated()
                    and window._live and window.session.usable):return
            url=request.requestedUrl()
            file=window._binding.attachment(url.toString())
            if file:self.download(QUrl(file))
            elif url.scheme()=='https' and url.host() and not url.userInfo():
                if window.open_in_app(url.toString()):return
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(url)

        def acceptNavigationRequest(self, url, kind, main):
            window=self.window
            if not (window._live and window.session.usable):return False
            if not main:return window.session.binding.preview_navigation(url.toString())
            if window.session.binding.navigation(url.toString()):return True
            clicked=QWebEnginePage.NavigationType.NavigationTypeLinkClicked
            if kind in (clicked,clicked.value):
                if window._binding.oauth_launch(url.toString()):
                    from PySide6.QtGui import QDesktopServices
                    QDesktopServices.openUrl(url)
                    return False
                if (window._binding.app=='photos' and url.toString()==window._binding.origin+'/?app=files'
                        and window._pilot_current() and window._cookie_valid()):
                    from lumen_apps import launch
                    launch('files')
                    return False
                from server_app_links import clicked_reference
                reference=clicked_reference(url.toString(),window._binding)
                if reference:
                    window._cancelled_link=(url.toString(),window._generation,window.session._generation,window.page,window.view.url().toString())
                    window.open_app_reference(reference)
            return False

        def createWindow(self, kind):return None
        def chooseFiles(self, mode, old, types):
            offered,self.window._offered=self.window._offered,None
            if offered:return offered  # the chooser `share_in` asked the page to open
            if self.window._binding.app not in ('audio','vault','inbox','photos','chat'):return []
            from server_audio_permissions import choose
            return choose(self.window,mode)


class ServerAppWindow(QMainWindow):
    import_reference_ready=Signal(object,object)

    def __init__(self, session, profile_root, parent=None, *, pilot_connection=None):
        super().__init__(parent)
        if not isinstance(session, AppSession) or session.binding.app not in APPS:raise SessionError('identity')
        self.session = session
        self._app_name = APP_NAMES.get(session.binding.app,('Lumen Compose',None))[0]  # what scripts and tests call it
        self._app_title = tr(self._app_name)
        self._binding=session.binding;self._bound_profile=None;self._profile_cookie=None
        self._live = self._loaded = self._disposed = self._closing = self._leaving = self._hangs = False
        self._away = False  # Chat's page is on screen without the Server, as it is in a browser without a connection
        self._page_asks = False  # an app page's own word at the last read of its draft (`APP_DRAFT_READ`)
        self._granted = []  # what Chat & Meet was granted (microphone, camera, screen), taken back in block()
        self._meeting = False  # camera, screen or a meeting's service were used by the loaded page
        self._meeting_services = set()  # the `wss:` addresses the loaded page of Chat & Meet names
        self._generation = 0; self._worker = None; self._temporary = None
        self._opening_link=False
        self.start_url=None  # an object to open with the first load, instead of the app's start
        self._offered=None  # the files of one „In Chat teilen“, until the page's chooser has taken them
        self._role_dialog = None
        self._role_pending = False
        self._cancelled_link=None
        self._gui_thread=threading.get_ident();self._import_destroyed=threading.Event()
        self.destroyed.connect(self._import_destroyed.set)
        self._import_lease=self._import_reference=self._import_error=None
        self._import_running=self._import_accepting=self._import_close=False
        self._connection_watcher=None
        self._pilot_connection=pilot_connection;self._pilot_invalid=False
        self._theme_serial=0;self._theme_reveal=False;self._theme_script=None;self._theme_watcher=None
        self._theme_timer=QTimer(self);self._theme_timer.setSingleShot(True)
        self._theme_timer.timeout.connect(self._send_theme)
        self.profile = self.page = self.view = None
        self.setWindowTitle(self._app_title); self.setFont(font(14))
        self._window_settings=QSettings('Lumen','Assistant')
        self._geometry_key='windows/server/'+self._binding.app+'/geometry'
        from window_geometry import restore
        from lumen_apps import startup_preference
        app_key=APP_NAMES.get(self._binding.app,('', 'lumen-translate'))[1].removeprefix('lumen-')
        restore(self,self._window_settings,self._geometry_key,DEFAULT_SIZES.get(self._binding.app,(1400,900)),startup_preference(app_key,'restoreGeometry',self._window_settings))
        self.stack = QStackedWidget()
        # One calm line above the app while its session was issued without the person's own key of this desktop
        # (seat_notice.py): the Server then does not count what Lumen does here as hers. The existing muted label
        # of the desktop's widgets, in the palette's placeholder colour; no extra bar when there is nothing to say.
        self.seat_hint = QLabel();self.seat_hint.setWordWrap(True);self.seat_hint.setObjectName('muted')
        self.seat_hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self.seat_hint.setContentsMargins(PAGE_MARGIN,PAGE_SPACING//2,PAGE_MARGIN,PAGE_SPACING//2);self.seat_hint.hide()
        container = QWidget();frame = QVBoxLayout(container);frame.setContentsMargins(0,0,0,0);frame.setSpacing(0)
        frame.addWidget(self.seat_hint);frame.addWidget(self.stack,1);self.setCentralWidget(container)
        self.status_page = QWidget(); layout = QVBoxLayout(self.status_page)
        layout.setContentsMargins(PAGE_MARGIN,PAGE_MARGIN,PAGE_MARGIN,PAGE_MARGIN);layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self._app_title))
        self.status = QLabel(tr('App-Sitzung wird geprüft.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        self.retry = QPushButton(tr('Erneut prüfen'));self.retry.clicked.connect(lambda:self.verify(reconnect=True));layout.addWidget(self.retry,0,Qt.AlignLeft)
        self.copy = QPushButton(tr('Entwurf kopieren'));self.copy.clicked.connect(self.copy_draft);self.copy.setEnabled(False);layout.addWidget(self.copy,0,Qt.AlignLeft)
        self.copy.setVisible(self._binding.app!='vault')
        if session.binding.app=='notes':self.copy.setText(tr('Textkopie der ungespeicherten Notiz'))
        if pilot_connection is not None and session.binding.app=='compose':self.copy.hide()
        layout.addStretch();self.stack.addWidget(self.status_page)
        self.timer = QTimer(self)
        # A window the Server never answered has no session to read: it connects instead.
        self.timer.timeout.connect(lambda:self.verify(reconnect=not self._loaded and not self.session.has_cookie))
        if not WEBENGINE:
            self.status.setText(tr('Qt WebEngine fehlt. Diese Serveransicht ist nicht verfügbar.'))
            self.retry.setEnabled(False);return
        self._profile(profile_root)
        if self._binding.app=="notes":
            from topbar_context import install_note
            install_note(self)
        self._theme_watcher=getattr(QApplication.instance(),'theme_watcher',None)
        if self._theme_watcher is not None:
            self._theme_watcher.fileChanged.connect(self._theme_changed)
            self._theme_watcher.directoryChanged.connect(self._theme_changed)
        if pilot_connection is not None:
            if not self._pilot_current():raise SessionError('connection')
            self._watch_connection()
        QTimer.singleShot(0,lambda:self.verify(reconnect=True))

    def _profile(self, profile_root):
        root = Path(profile_root)
        if (not root.is_absolute() or root.resolve()!=root or not root.is_dir()
                or root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o022):raise SessionError('profile')
        self._temporary = tempfile.TemporaryDirectory(prefix='lumen-app-',dir=root)
        builder = QWebEngineProfileBuilder()
        builder.setPersistentStoragePath(self._temporary.name)
        builder.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        builder.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        ca = self.session._config.get('ca_file')
        if ca:
            data = Path(ca).read_bytes()
            if len(data)>1024*1024 or b'PRIVATE KEY' in data:raise SessionError('tls')
            certs = QSslCertificate.fromData(data)
            if not certs:raise SessionError('tls')
            builder.setAdditionalTrustedCertificates(certs)
        # An empty name is off-the-record; the builder retains the explicit CA.
        self.profile = builder.createProfile('',self)
        if self.profile is None:raise SessionError('profile')
        self._bound_profile=self.profile
        temporary = self._temporary
        def cleanup(attempt=0):
            try:temporary.cleanup()
            except OSError:
                if attempt>=3:raise
                QTimer.singleShot(100,lambda:cleanup(attempt+1))
                return
            if not is_deleted(self) and self._closing:self._finish_close()
        # Chromium's final filesystem work can outlive QObject.destroyed.
        self.profile.destroyed.connect(lambda *_:QTimer.singleShot(0,cleanup))
        self.interceptor = OriginRequests(self,self.profile);self.profile.setUrlRequestInterceptor(self.interceptor)
        from server_app_downloads import download
        self.profile.downloadRequested.connect(lambda request:download(self,request))
        self.profile.cookieStore().setCookieFilter(lambda request:not request.thirdParty)
        self.view = QWebEngineView();self.page = BoundPage(self.profile,self);self.view.setPage(self.page)
        if self._binding.app=='code':
            from server_code_host import install
            install(self, root)
        self.connection_action = QAction(tr('Serververbindung'), self)
        self.connection_action.setShortcut('Ctrl+,')
        self.connection_action.triggered.connect(self._show_connection)
        self.addAction(self.connection_action)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        settings = self.page.settings()
        for name in ('LocalContentCanAccessRemoteUrls','LocalContentCanAccessFileUrls','JavascriptCanOpenWindows',
                     'JavascriptCanAccessClipboard','JavascriptCanPaste','PluginsEnabled','HyperlinkAuditingEnabled',
                     'DnsPrefetchEnabled','ScreenCaptureEnabled'):
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute,name),False)
        if self._binding.app=='chat':
            from server_audio_permissions import share
            settings.setAttribute(QWebEngineSettings.WebAttribute.ScreenCaptureEnabled,True)
            self.page.desktopMediaRequested.connect(lambda request:share(self,request))
            from server_chat_keep import install as keep_text;keep_text(self)
        settings.setUnknownUrlSchemePolicy(QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
        # Only user-initiated sanitized writes; clipboard reading remains denied.
        if self._binding.app=='vault':
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,True)
        if self._binding.app in ('audio','chat'):
            from server_audio_permissions import permission
            self.page.permissionRequested.connect(lambda request:permission(self,request))
        else:self.page.permissionRequested.connect(lambda permission:permission.deny())
        self.page.fileSystemAccessRequested.connect(lambda request:request.reject())
        self.page.certificateError.connect(self._certificate)
        self.page.renderProcessTerminated.connect(self._renderer_gone)
        self.page.loadingChanged.connect(self._load_status)
        self.profile.cookieStore().cookieAdded.connect(lambda c,p=self.profile:self._cookie_added(p,c))
        self.profile.cookieStore().cookieRemoved.connect(lambda c,p=self.profile:self._cookie_removed(p,c))
        script = QWebEngineScript();script.setName(self._app_name+' draft')
        script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(PRIVATE_DRAFT_SCRIPT if self._binding.app=='vault' else NOTES_DRAFT_SCRIPT if self.session.binding.app=='notes' else DRAFT_SCRIPT if self.session.binding.app=='compose' else APP_DRAFT_SCRIPT.replace('.slice(0,262000)','') if self._binding.app=='code' else APP_DRAFT_SCRIPT)
        self.page.scripts().insert(script)
        if self._pilot_connection is not None:
            links=QWebEngineScript();links.setName('Lumen native app links')
            links.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
            links.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            links.setRunsOnSubFrames(False)
            links.setSourceCode("Object.defineProperty(window,'__lumenNativeAppLinks',{value:1});")
            self.page.scripts().insert(links)
        # The page of the Server reads its language from this key when its scripts start, like on the iPhone. The window is
        # its own process and `language()` is fixed for it, so a changed language reaches the next window that opens.
        words=QWebEngineScript();words.setName('Lumen desktop language')
        words.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        words.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        words.setRunsOnSubFrames(False)
        words.setSourceCode("try{localStorage.setItem('lumen-language',"+json.dumps(language())+")}catch(e){}")
        self.page.scripts().insert(words)
        self._theme_script=QWebEngineScript();self._theme_script.setName('Lumen desktop theme')
        self._theme_script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        self._theme_script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        self._theme_script.setRunsOnSubFrames(False)
        self._theme_script.setSourceCode(_theme_source(_desktop_theme()));self.page.scripts().insert(self._theme_script)
        self.stack.addWidget(self.view)

    @Slot(str)
    def _theme_changed(self, _path):
        self._queue_theme()

    def _queue_theme(self, *, reveal=False):
        if self._disposed:return
        self._theme_serial+=1;self._theme_reveal|=reveal
        if (not self._closing and self.page is not None and not is_deleted(self.page)
                and self.profile is self._bound_profile and self.profile is not None and not is_deleted(self.profile)
                and self.view is not None and not is_deleted(self.view) and self.view.page() is self.page
                and self.page.profile() is self._bound_profile and self._theme_script is not None):
            scripts=self.page.scripts();scripts.remove(self._theme_script)
            self._theme_script.setSourceCode(_theme_source(_desktop_theme()));scripts.insert(self._theme_script)
        # Reuse the existing native watcher after its QSettings/palette update.
        if not self._closing:self._theme_timer.start(0)

    def _theme_current(self, context):
        page,profile,view,session,binding,generation,session_generation,serial,theme=context
        if (is_deleted(self) or self._disposed or self._closing or not self._live or not self._loaded
                or page is not self.page or profile is not self.profile or view is not self.view
                or session is not self.session or binding!=self._binding or binding!=session.binding
                or generation!=self._generation or session_generation!=session._generation
                or serial!=self._theme_serial or theme!=_desktop_theme() or not session.usable
                or not self._pilot_current()):return False
        return bool(all(obj is not None and not is_deleted(obj) for obj in (page,profile,view))
                    and view.page() is page and self._cookie_valid())

    def _send_theme(self):
        context=(self.page,self.profile,self.view,self.session,self._binding,self._generation,
                 self.session._generation,self._theme_serial,_desktop_theme())
        if not self._theme_current(context):return
        page=context[0]
        def applied(value):
            # Qt may invoke this callback while destroying the old page.
            if value is not True or not self._theme_current(context):return
            if self._theme_reveal:
                self._theme_reveal=False;self.stack.setCurrentWidget(context[2])
        page.runJavaScript(_theme_source(context[-1]),QWebEngineScript.ScriptWorldId.MainWorld,applied)

    def _cancel_theme(self):
        self._theme_timer.stop();self._theme_serial+=1;self._theme_reveal=False

    def open_reference(self, reference, completed):
        """Ask the existing app to select its object, retaining its draft guard."""
        self.session.binding.reference_url(reference)
        context=(self.page,self.profile,self.view,self.session,self._binding,
                 self._generation,self.session._generation)
        def current():
            page,profile,view,session,binding,generation,session_generation=context
            return bool(not is_deleted(self) and not self._disposed and not self._closing
                and self._live and self._loaded and self.session is session
                and self._binding==binding==session.binding and self._generation==generation
                and session._generation==session_generation and session.usable
                and page is self.page and profile is self.profile and view is self.view
                and all(obj is not None and not is_deleted(obj) for obj in (page,profile,view))
                and view.page() is page and self._cookie_valid() and self._pilot_current())
        if not current() or self._worker is not None:
            completed(None);return
        def ready():
            if not current():completed(None);return
            target=dict(app=reference['app'],id=reference['id'])
            for key in ('item_id','meeting'):
                if key in reference:target[key]=reference[key]
            value=json.dumps(target)
            script="typeof window.__lumenOpenReference==='function' ? window.__lumenOpenReference("+value+") : null"
            self.page.runJavaScript(script,QWebEngineScript.ScriptWorldId.MainWorld,
                lambda accepted:completed(accepted if current() and type(accepted) is bool else None))
        self.verify(ready=ready,failed=lambda:completed(None))

    def share_in(self, text, paths, completed):
        """„In Chat teilen …“: the Server's own page asks where this goes, and she sends it herself. For files it opens
        its file chooser on an F24 from here, answered with exactly these (`chooseFiles`): the page reads them from the
        disk as with „+“, so no copy is made. `completed`: True it is there, False this Server's page cannot take it,
        None not ready yet."""
        page,generation=self.page,self._generation
        def current():
            return bool(not is_deleted(self) and not self._disposed and not self._closing and page is self.page
                and generation==self._generation and self._live and self.session.usable)
        # A page that is not on screen opens no chooser.
        if not current() or self.stack.currentWidget() is not self.view or self.isMinimized():completed(None);return
        def answered(taken):
            if not current() or type(taken) is not bool:completed(None);return
            if not taken or not paths:completed(taken);return
            self._offered=list(paths);deadline=time.monotonic()+3
            target=self.view.focusProxy() or self.view
            for kind in (QEvent.Type.KeyPress,QEvent.Type.KeyRelease):
                QApplication.sendEvent(target,QKeyEvent(kind,Qt.Key.Key_F24,Qt.KeyboardModifier.NoModifier))
            def settle():
                if current() and self._offered is None:completed(True)
                elif current() and time.monotonic()<deadline:QTimer.singleShot(50,settle)
                # Never left over for the next „+“.
                else:self._offered=None;completed(None)
            settle()
        # A page of an older Server has the first hook only: it is there, and cannot take this.
        page.runJavaScript('window.__lumenShare ? window.__lumenShare('+json.dumps(text)+','+json.dumps(bool(paths))+')'
            ' : window.__lumenOpenReference ? false : null',QWebEngineScript.ScriptWorldId.MainWorld,answered)

    # The apps `interop_open.open_url` hands a Server thing to; Photos and Files have none here.
    NATIVE_APPS=('note','projects','code','media','inbox')

    def open_in_app(self, address):
        """Whether the app that owns the thing an address of the own Server names takes it now. An address of this app,
        of one without a window of its own here or of one this device holds no right of stays with the caller: the browser
        opens it with the person's own rights, where the app would only say that its right is missing."""
        from server_app_links import clicked_reference
        reference=clicked_reference(address,self._binding)
        if (reference is None or reference['app'] not in self.NATIVE_APPS or self._pilot_connection is None
                or reference['app']==APPS[self._binding.app][0]
                or dict(APPS.values())[reference['app']] not in self.session.capabilities):return False
        self.open_app_reference(reference);return True

    def open_app_reference(self, reference):
        """Keep the source window and its cookie; the receiver obtains its own session."""
        if self._opening_link or self._pilot_connection is None:return
        from server_app_links import navigation
        if reference.get('app')=='files':
            from server_app_links import validate_ref
            reference=validate_ref(reference)
            if reference['locator']!=dict(server=self._binding.origin,account=self._binding.account):return
        else:
            reference=navigation(reference,dict(server=self._binding.origin,account=self._binding.account))['reference']
        if reference['app']==APPS[self._binding.app][0]:return
        snapshot=(self.page,self.profile,self.view,self.session,self._generation,self.session._generation)
        def current():
            return bool(not is_deleted(self) and not self._disposed and not self._closing
                and not self._import_close and self._live and self._loaded
                and snapshot==(self.page,self.profile,self.view,self.session,self._generation,self.session._generation)
                and self.session.usable and self._cookie_valid() and self._pilot_current())
        if not current():return
        self._opening_link=True;deadline=time.monotonic()+30
        def done():self._opening_link=False
        def opened():
            try:
                if not current():return
                from interop_data import Registry
                from interop_open import open_url
                url=Registry().register(reference)
                if current():open_url(url)
            except (ValueError,OSError,RuntimeError) as error:
                if current():QMessageBox.warning(self,self._app_title,str(error))
            finally:done()
        def check():
            if not current() or time.monotonic()>deadline:done();return
            if self._worker is not None:
                QTimer.singleShot(25,check);return
            self.verify(ready=opened,failed=done)
        check()

    def _context_menu(self, point):
        from desktop_design import MENU_STYLE
        if self._disposed or self._closing:
            return
        menu = self.view.createStandardContextMenu()
        menu.setStyleSheet(MENU_STYLE)
        if self._binding.app == 'notes':
            from server_notes_links import controller
            controller(self).add_to_menu(menu)
        menu.addSeparator()
        menu.addAction(self.connection_action)
        menu.exec(self.view.mapToGlobal(self.view.rect().center() if point.x() < 0 else point))
        if not is_deleted(menu):
            menu.deleteLater()

    def _show_connection(self):
        from lumen_connect_gui import ConnectionDialog, open_server_page
        if self._disposed or self._closing or not self._live or not self._loaded:
            return
        if self._role_dialog is not None:
            self._role_dialog.activateWindow()
            return
        dialog = ConnectionDialog(self, app_binding=self._binding)
        self._role_dialog = dialog

        def open_account():
            if self._pilot_current():
                open_server_page('account', dialog.panel.status, self.session._config)

        def closed():
            self._role_pending = False
            self._role_dialog = None
            dialog.deleteLater()

        dialog.panel.account.clicked.connect(open_account)
        dialog.finished.connect(closed)
        dialog.reactivated.connect(self._refresh_role)
        dialog.open()
        self._refresh_role()

    def _refresh_role(self):
        # A return during a poll supersedes its result. Keep just one follow-up in the same queue.
        if self._role_dialog is None or self._closing or self._disposed:
            return
        if not self._live or not self._cookie_valid() or not self._pilot_current():
            self._role_dialog.panel.set_role(connected=False)
            return
        self._role_pending = self._worker is not None
        if not self._role_pending:
            self.verify()

    def verify(self, *, reconnect=False, ready=None, failed=None):
        def unavailable():
            if failed is not None:failed()
        if self._disposed or self._closing or not WEBENGINE or self.page is None or self._worker is not None:
            unavailable();return
        if not self._pilot_current():self._invalidate_pilot();unavailable();return
        if self.session.state=='identity':self.retry.setEnabled(False);unavailable();return
        if reconnect and self._loaded and not self.session.has_cookie and not self.session.can_renew:
            self.block(self.session.state)
            if not self._disconnected():self.status.setText(tr('Sitzung beendet. Entwurf kopieren und die App erneut öffnen.'))
            self.retry.setEnabled(False);unavailable();return
        generation = self._generation
        self.retry.setEnabled(False)
        connection=self._pilot_connection
        dialog = self._role_dialog
        session = self.session
        session_generation = session._generation
        role = None

        def display_role(value):
            nonlocal role
            role = value

        def check():
            if connection is not None and _connection()[1]!=connection:raise SessionError('connection')
            if reconnect and not session.has_cookie and not session.can_renew:
                session.connect()
            else:
                session.check(display_role=display_role if dialog is not None else None)
            if connection is not None and _connection()[1]!=connection:raise SessionError('connection')
        worker = Call(check,self);self._worker = worker
        def finished():
            notified=False
            def available():
                nonlocal notified
                notified=True
                if dialog is not None and dialog is self._role_dialog and not self._role_pending:
                    current = session is self.session and session_generation == session._generation
                    dialog.panel.set_role(role if current else None)
                if ready is not None:ready()
            try:self._verified(worker,generation,available)
            finally:
                if not notified:unavailable()
                if self._role_pending:
                    self._refresh_role()
        worker.finished.connect(finished);worker.start()

    def _verified(self, worker, generation, ready=None):
        self._worker = None;worker.deleteLater()
        if self._disposed:return
        if self._closing:self._closing=False;self._begin_close();return
        if generation!=self._generation:return
        if not self._pilot_current():self._invalidate_pilot();return
        self.retry.setEnabled(True)
        if not worker.ok or not self.session.usable:self.block(self.session.state);return
        if self._meeting and self._loaded:self._ask_meeting_over()
        if self.session.missed:return  # a tolerated failure: the page stays, and nothing counts as proven
        self._show_seat_hint()
        if self._loaded:
            if not self._cookie_valid():self.block('cookie');return
            self._live=True;self._away=False;self.page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
            self._queue_theme(reveal=True);self.timer.start(POLL_MS)
            if ready is not None:ready()
            return
        self.timer.start(POLL_MS)
        if self._live:return
        cookies = QNetworkCookie.parseCookies(self.session.web_cookie())
        if len(cookies)!=1 or cookies[0].sameSitePolicy()!=QNetworkCookie.SameSite.Strict:self.block('cookie');return
        self._live = True;self._away=False
        # A discarded page keeps its profile and cookie. Set again, the cookie would first be removed, which blocks
        # the window for good: load the app directly.
        if self._cookie_valid():
            self.view.load(QUrl(self.start_url or self.session.url));return
        # Initialize Chromium's blank page before waiting for its cookie signal.
        self.page.runJavaScript('void 0',QWebEngineScript.ScriptWorldId.ApplicationWorld)
        self.profile.cookieStore().loadAllCookies()
        self.profile.cookieStore().setCookie(cookies[0],QUrl(self.session.binding.origin))

    def _ask_meeting_over(self):
        # Only the page's word ends a meeting here: one that hangs or says nothing of it is still dropped at once.
        generation=self._generation
        def answered(over):
            if over is True and not self._disposed and generation==self._generation:self._meeting=False
        self.page.runJavaScript(MEETING_OVER,QWebEngineScript.ScriptWorldId.ApplicationWorld,answered)

    def _show_seat_hint(self):
        import seat_notice
        text = seat_notice.text(self.session.seat, window=True)
        self.seat_hint.setText(text);self.seat_hint.setVisible(bool(text))

    def _cookie_valid(self):
        cookie=self._profile_cookie
        # Qt 6.12's signal omits SameSite; native exchange/insertion enforce Strict.
        return bool(cookie is not None and self.session.binding==self._binding
            and self.profile is self._bound_profile and not is_deleted(self.profile)
            and self.page is not None and self.page.profile() is self._bound_profile
            and self.session.has_cookie and bytes(cookie.value())==self.session._cookie
            and cookie.domain()==QUrl(self._binding.origin).host() and cookie.path()=='/'
            and cookie.isHttpOnly() and cookie.isSecure()
            and (cookie.isSessionCookie() or cookie.expirationDate()>QDateTime.currentDateTimeUtc()))

    def _cookie_added(self, profile, cookie):
        if self._disposed or self._closing or bytes(cookie.name())!=b'lumen_session':return
        self._profile_cookie=QNetworkCookie(cookie) if profile is self._bound_profile else None
        if not self._cookie_valid():
            self._profile_cookie=None;profile.cookieStore().deleteCookie(cookie)
            self.session.close('identity');self.block('identity');return
        if not self._live or not self.session.usable:return
        if not self._loaded:self.view.load(QUrl(self.start_url or self.session.url))
        else:
            self.page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
            self._queue_theme(reveal=True)

    def _cookie_removed(self, profile, cookie):
        if self._disposed or self._closing or profile is not self._bound_profile or bytes(cookie.name())!=b'lumen_session':return
        self._profile_cookie=None
        self.block(self.session.state if self.session.state in ('identity','revoked','expired') else 'cookie')

    def _load_status(self, info):
        status=info.status()
        if status==QWebEngineLoadingInfo.LoadStatus.LoadStartedStatus:return
        # A document that failed leaves nothing of the app behind: the next good read loads it anew.
        if status==QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus:self._loaded=False
        cancelled=self._cancelled_link;self._cancelled_link=None
        if (self._binding.app=='chat' and status==QWebEngineLoadingInfo.LoadStatus.LoadSucceededStatus
                and self._binding.resource(info.url().toString())):
            headers=info.responseHeaders()
            if headers:self._meeting_services=meeting_services(headers)
        if (status==QWebEngineLoadingInfo.LoadStatus.LoadStoppedStatus and info.errorCode()==-3
                and self._loaded and cancelled==(info.url().toString(),self._generation,
                    self.session._generation,self.page,self.view.url().toString())):
            return
        self._loaded_page(status==QWebEngineLoadingInfo.LoadStatus.LoadSucceededStatus)

    def _loaded_page(self, ok):
        if self._disposed or not self._live or not self.session.usable:return
        if not ok:self.block('load');return
        self._loaded = True;self.start_url=None;self._queue_theme(reveal=True)

    def _renderer_gone(self, *_):
        # A page the window drops itself (Audio, Vault, a meeting) ends its renderer too: that is no crash, and it
        # must not end the attempts of the locked window.
        if self.page is not None and self.page.lifecycleState()!=QWebEnginePage.LifecycleState.Discarded:
            self.block('renderer')

    def _certificate(self, error):
        error.rejectCertificate();self.block('tls')

    def _invalidate_import(self,reason,lease=None):
        if lease is not None and self._import_lease is not lease:
            lease.cancelled.set();return
        if self._import_lease is not None:self._import_lease.cancelled.set()
        self._import_lease=None;self._import_accepting=False;self._import_reference=None
        self._import_error=reason

    def _watch_connection(self):
        if self._connection_watcher is None:
            self._connection_watcher=QFileSystemWatcher(self)
            self._connection_watcher.fileChanged.connect(lambda *_:self._connection_changed(True))
            self._connection_watcher.directoryChanged.connect(lambda *_:self._connection_changed(False))
        path=lumen_connect.CONFIG;watcher=self._connection_watcher
        missing={str(path),str(path.parent)}-set(watcher.files())-set(watcher.directories())
        if missing and watcher.addPaths(sorted(missing)):raise SessionError('connection')

    def _connection_changed(self,file_event):
        lease=self._import_lease
        try:
            current=_connection()[1]
            changed=(file_event or lease is not None and current!=lease.connection
                     or self._pilot_connection is not None and current!=self._pilot_connection)
            self._watch_connection()
        except SessionError:changed=True
        if changed:
            if self._pilot_connection is not None:self._invalidate_pilot();return
            if lease is not None:self._generation+=1
            self._invalidate_import('connection')

    def _pilot_current(self):
        if self._pilot_connection is None:return True
        try:return not self._pilot_invalid and _connection()[1]==self._pilot_connection
        except SessionError:return False

    def _invalidate_pilot(self):
        self._pilot_invalid=True;self.session.close('identity');self._profile_cookie=None
        if not self._disposed and not self._closing:
            self.block('identity');self.retry.setEnabled(False)

    def _import_gui(self,lease):
        if threading.get_ident()!=self._gui_thread:raise SessionError('thread')
        lease.check()
        if (self._disposed or self._closing or self._import_close or not self._live or not self._loaded
                or self._import_lease is not lease or self.session is not lease.session
                or self.page is not lease.page or self.profile is not lease.profile
                or self.view is None or is_deleted(self.view) or is_deleted(self.page)
                or not self._cookie_valid() or self.view.page() is not self.page):raise SessionError('identity')

    def _fresh_import(self,lease,callback):
        try:self._import_gui(lease)
        except SessionError:
            self._invalidate_import('context',lease);return
        if self._worker is not None:
            QTimer.singleShot(20,lambda:self._fresh_import(lease,callback));return
        def ready():
            try:self._import_gui(lease);callback()
            except Exception:self._invalidate_import('unavailable',lease)
        self.verify(ready=ready,failed=lambda:self._invalidate_import('unavailable',lease))

    def _lumen_file_import(self,token=None):
        """Native-only entry point; no renderer object, menu or launcher registration."""
        if self.session.binding.app not in ('compose','projects','audio'):raise SessionError('identity')
        if threading.get_ident()!=self._gui_thread:raise SessionError('thread')
        if self._import_lease is not None or self._import_running:raise SessionError('busy')
        self._invalidate_import(None)
        try:
            config,connection=_connection()
            if (lumen_connect.connection_scope(config)!=lumen_connect.connection_scope(self.session._config)
                    or config.get('ca_file')!=self.session._config.get('ca_file')):raise SessionError('connection')
            self._watch_connection()
            lease=ImportLease(self,self._binding,-1,self.session,self.session._generation,connection,
                threading.Event(),self._import_destroyed,self._gui_thread,self.page,self.profile)
            self._import_lease=lease;self._import_gui(lease)
            self._fresh_import(lease,lambda:self._run_import(lease,token))
        except SessionError:
            self._invalidate_import('context');raise

    def _run_import(self,lease,token):
        from interop_dialogs import run_job
        from server_file_import_ui import start_import
        self._import_running=True
        try:
            revision=run_job(self,tr('Lumen Drive · App-Freigabe wird geprüft …'),lease.native_revision)
            if revision is None:return
            self._import_gui(lease)
            lease=replace(lease,permissions_revision=revision);self._import_lease=lease
            start_import(self,lease,token)
        except Exception:self._invalidate_import('unavailable')
        finally:
            self._import_running=False
            if not self._import_accepting and self._import_lease is lease:self._invalidate_import('cancelled')
            if self._import_close:self._import_close=False;self.close()

    def _accept_import(self,lease,reference,resolved):
        from server_file_import_ui import _filtered
        self._import_gui(lease)
        if self._import_accepting:raise SessionError('busy')
        result=_filtered(reference,resolved,lease.binding)
        self._import_accepting=True
        # Leave the coordinator's stack before another fresh native/app proof.
        QTimer.singleShot(0,lambda:self._fresh_import(lease,lambda:self._publish_import(lease,result)))

    def _publish_import(self,lease,result):
        from interop_dialogs import run_job
        self._import_running=True
        try:
            revision=run_job(self,tr('Lumen Drive · Ergebnisfreigabe wird geprüft …'),lease.native_revision)
            if revision is None:return
            self._import_gui(lease)
            self._import_reference=result
            lease.cancelled.set();self._import_lease=None;self._import_accepting=False
            self.import_reference_ready.emit(result['reference'],result['resolved'])
        finally:
            self._import_running=False
            if self._import_lease is lease:self._invalidate_import('cancelled')
            if self._import_close:self._import_close=False;self.close()

    def _capture(self, callback, ask=None):
        if (self.page is None or not self._loaded or self._hangs
                or self.page.lifecycleState()==QWebEnginePage.LifecycleState.Frozen):callback();return
        generation = self._generation
        read = (PRIVATE_DRAFT_READ if self._binding.app=='vault' else NOTES_DRAFT_READ if self.session.binding.app=='notes'
                else DRAFT_READ if self.session.binding.app=='compose' else APP_DRAFT_READ)
        def captured(value):
            if self._disposed or generation!=self._generation:return
            if read==APP_DRAFT_READ and value:value,self._page_asks=json.loads(value)
            if isinstance(value,str):self.session.remember_draft(value)
            self.copy.setEnabled(bool(self.session.draft(self.session.binding)) and self._copy_allowed())
            callback()
        (ask or self.page.runJavaScript)(read,QWebEngineScript.ScriptWorldId.ApplicationWorld,captured)

    def _disconnected(self):
        # A revoked device loses its pairing file through the connector, or the Server refuses it first.
        return self.session.state=='revoked' or not lumen_connect.CONFIG.exists()

    def block(self, reason='offline'):
        if self._role_dialog is not None:
            self._role_pending = False
            self._role_dialog.panel.set_role(connected=False)
        if self._disposed or self._closing:return
        self._cancel_theme()
        self._invalidate_import('session')
        self._generation += 1;self._live = False;self.timer.stop();self.session.suspend(reason)
        self._offered=None
        # A blocked chat window keeps no microphone or camera. A frozen page would go on recording; taking the
        # permission back ends that, without waiting for the renderer, and the next recording asks again.
        for granted in self._granted:granted.reset()
        self._granted=[]
        self.retry.setEnabled(True)
        # A lock for want of a connection opens by itself: the same read, in calm intervals, for as long as the session
        # can be renewed, or was never there because the Server did not answer. Refused access, another account and a
        # disconnected device end that; what the page itself refuses (cookie, certificate, crashed renderer) waits for
        # the person.
        trying=(reason in ('offline','expired','load') and not self._disconnected() and (self.session.can_renew
                or reason=='offline' and not self._loaded and not self.session.has_cookie))
        if trying:self.timer.start(RETRY_MS)
        # For want of a connection alone, Chat's own page copes as in a browser: it stays on screen, holds what she
        # writes and sends it once the session is proven again; until then nothing of it goes out (`OriginRequests`).
        # Only silence counts as that want: after an answer (an error, an unknown certificate) the page is covered while
        # the window tries again. A meeting is dropped as before, and whatever else ends here covers the page.
        self._away=(trying and reason!='load' and not self.session.answered and self._binding.app=='chat'
                    and self._loaded and not self._meeting)
        self.stack.setCurrentWidget(self.view if self._away else self.status_page)
        if self._disconnected():
            text=tr('Dieses Gerät wurde vom Server getrennt. Eingaben werden nicht erneut gesendet. '
                    'Verbinde es neu und öffne die App noch einmal.')
        elif self.session.uncertain:
            text=tr('Schreibbestätigung unklar. Kein erneutes Senden; Auftrag zuerst auf dem Server prüfen.')
        # A refused navigation is a 'load' lock too: only a failed read after it proves that the connection is missing.
        elif trying and reason!='load':text=tr('Keine Verbindung zum Server. Lumen versucht es selbst weiter.')
        else:text=tr('App-Sitzung nicht verfügbar. Eingaben werden nicht erneut gesendet.')
        self.status.setText(text)
        if self._away:
            # Covered a moment ago (an error before the silence), the page is frozen.
            self.page.setLifecycleState(QWebEnginePage.LifecycleState.Active);return
        if self._binding.app=='vault' or self._meeting:
            # A hung renderer must never keep an unlocked Vault alive after revocation, nor share a screen: a shared
            # screen survives the withdrawn permission, and a frozen page stays in the meeting. No draft read first.
            if self._binding.app=='vault':self.session.remember_draft('')
            if self.page is not None:self.page.setLifecycleState(QWebEnginePage.LifecycleState.Discarded)
            self._loaded=False;self._meeting=False
            return
        def freeze():
            if self.page is not None:
                # Discarding Audio stops capture even if its renderer ignores JavaScript.
                discard=self._binding.app=='audio'
                self.page.setLifecycleState(QWebEnginePage.LifecycleState.Discarded if discard
                                            else QWebEnginePage.LifecycleState.Frozen)
                if discard:self._loaded=False
        self._capture(freeze)

    def _copy_allowed(self):
        return (self._binding.app!='vault' and not self._disposed and self.session.binding==self._binding and self.session.state!='identity'
                and (self._pilot_connection is None or self._binding.app in APP_NAMES and self._pilot_current()))

    def copy_draft(self):
        if not self._copy_allowed():return
        QApplication.clipboard().setText(self.session.draft(self._binding))

    def closeEvent(self, event):
        if self._disposed:event.accept();return
        event.ignore()
        if self._meeting and self._loaded and not self._closing:self._leave_meeting()
        else:self._begin_close()

    def _leave_meeting(self):
        """A browser asks before the page of a meeting she is in goes, a window does not: asked here, with the page's
        own sentence. Nothing is closing yet, so an access that ends meanwhile still drops the meeting at once."""
        if self._leaving:return
        self._leaving=True
        def answered(on):
            if self._disposed:return
            stay=on is True and QMessageBox.question(self,self._app_title,tr('Dabei verlässt du die Besprechung. Trotzdem weiter?'),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)!=QMessageBox.StandardButton.Yes
            self._leaving=False
            if not stay and not self._disposed:self._begin_close()
        self._ask_page(MEETING_ON,QWebEngineScript.ScriptWorldId.ApplicationWorld,answered)

    def _ask_page(self, script, world, answered):
        """Asks the page before its window goes. One that hangs never answers and would keep the window open: after a
        moment she decides, and a late answer changes nothing any more."""
        waiting=[True]
        def answer(value):
            if waiting:waiting.clear();answered(value)
        def silent():
            if not waiting or is_deleted(self) or self._disposed:return
            waiting.clear()
            leave=QMessageBox.question(self,self._app_title,
                tr('Die Seite antwortet nicht. Fenster trotzdem schließen? Nicht gesendete Eingaben können verloren gehen.'),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)==QMessageBox.StandardButton.Yes
            if is_deleted(self) or self._disposed:return
            if leave:self._hangs=True;answered(None)
            else:self._stay()
        self.page.runJavaScript(script,world,answer)
        QTimer.singleShot(HANGS_MS,silent)

    def _stay(self):
        """She keeps the window: what came up while it was closing is caught up on."""
        self._closing=self._leaving=self._hangs=False
        if not self._pilot_current():self._invalidate_pilot()
        elif not self.session.usable:self.block(self.session.state)
        else:self._queue_theme(reveal=self._live and self._loaded)

    def _begin_close(self):
        self._cancel_theme()
        if self._role_dialog is not None:
            self._role_dialog.reject()
        self._invalidate_import('closed')
        if self._import_running:
            self._import_close=True;self._generation+=1;self.timer.stop()
            dialog=QApplication.activeModalWidget()
            if dialog is not None and self.isAncestorOf(dialog):dialog.reject()
            return
        if self._worker is not None:
            self._closing=True;return
        if self._closing:return
        self._closing=True
        def finish():
            # Words she typed, or what only the page holds: a page that was dropped holds nothing any more.
            unsent=self.session.draft(self.session.binding) or self._page_asks and self._loaded
            keep=getattr(self,'_chat_keep',None)
            prompt=(tr('Ungespeicherte Notizänderungen verwerfen und schließen? Bereits gespeicherte Inhalte bleiben auf dem Server.')
                if self.session.binding.app=='notes' else keep.question if keep is not None and keep.kept and unsent else
                tr('Ungesendete Eingaben verwerfen und schließen? Ein Serverauftrag kann weiterlaufen.'))
            if (unsent or self.session.uncertain) and QMessageBox.question(self,self._app_title,prompt,
                    QMessageBox.StandardButton.Discard|QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)!=QMessageBox.StandardButton.Discard:
                self._stay();return
            from window_geometry import remember
            remember(self,self._window_settings,self._geometry_key)
            self.timer.stop();self._live=False;self._generation+=1
            self._profile_cookie=None;self.session.remember_draft('');self.session.close()
            if self.page is not None:
                page,profile,view=self.page,self.profile,self.view
                self.page=self.profile=self.view=None;self._loaded=False
                view.deleteLater();page.destroyed.connect(profile.deleteLater);page.deleteLater()
            else:self._finish_close()
        self._capture(finish,self._ask_page)

    def _finish_close(self):
        self._cancel_theme()
        if self._theme_watcher is not None and not is_deleted(self._theme_watcher):
            self._theme_watcher.fileChanged.disconnect(self._theme_changed)
            self._theme_watcher.directoryChanged.disconnect(self._theme_changed)
            self._theme_watcher=None
        self._disposed=True;self.close()
