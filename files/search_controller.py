"""Qt 6 state for one search/composer, using Lumen's existing engine and voice."""
import json
import os
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QObject, Property, Signal, Slot, QTimer, QProcess, QSettings, QUrl, QFileSystemWatcher
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPalette, QColor
from lumen_i18n import tr, worker_process
from conversation_actions import prompt_title
from desktop_backend import DesktopBackend as OpenCodeBackend
from lumen_conversation_binding import has_pairing
from appearance_tokens import COLORS, RADII, DEFAULT_DESIGN, normalize_design
from lumen_tracking import TaskTracker
from lumen_jobs import Job
from voice_session import VoiceSession
from search_document import message_rows
from search_paths import PathSearch, local_path
from search_calculator import SearchCalculator, calculation
from search_saved_places import SavedPlaces
from search_applications import ApplicationCatalogue


class SearchController(QObject):
    queryChanged = Signal()
    resultsChanged = Signal()
    selectionChanged = Signal()
    stateChanged = Signal()
    messagesChanged = Signal()
    answerChecksChanged = Signal()
    requestsChanged = Signal()
    sessionsChanged = Signal()
    themeChanged = Signal()
    voiceChanged = Signal()
    hideRequested = Signal()
    focusRequested = Signal()
    expandRequested = Signal()

    def __init__(self, directory=None, backend=None, applications=None, parent=None, panel=None, *, prepared=False):
        super().__init__(parent)
        self.panel = panel
        self.directory = str(directory or Path.home())
        self.settings = panel.settings if panel else QSettings('Lumen', 'Assistant')
        self.backend = panel.backend if panel else backend or OpenCodeBackend(self.directory, self)
        self.backend.settings = self.settings
        if hasattr(self.backend, 'executionChanged'):
            self.backend.executionChanged.connect(self.stateChanged)
        if hasattr(self.backend, 'seatChanged'):
            self.backend.seatChanged.connect(self.stateChanged)
        from rich_controller import RichController
        self.rich = panel.rich if panel else RichController(self.backend, self, file_results=True)
        if not panel: self.rich.submitted.connect(self.submit_view)
        self.rich.failed.connect(self.show_error)
        from search_home import SearchHome
        self.home = SearchHome(self); self.home.failed.connect(self.show_error)
        self.tracker = panel.tracker if panel else TaskTracker(self.backend, self)
        self._attachments = list(panel.paths) if panel else []
        self._query = ''; self._results = []; self._selection = 0
        self._answer_checks = {}
        self._history_error = ''
        self._error_source = ''
        self._conversation = False; self._messages = []; self._permissions = []; self._questions = []
        self._sessions = [dict(id='', title=tr('Neues Gespräch'))]; self._theme = {}; self._hint = ''; self._error = ''; self._status = tr('Bereit')
        self._mode = self.settings.value('defaultMode', 'build')
        self._auto_approve = False; self._learn = False; self.last_prompt = ''; self.last_answer = ''
        self.note_context={}
        self.process = None; self.scan_jobs = []; self.generation = 0; self.last_query = ''
        self.navigated = False; self.memory_job = None; self._voice_level = 0.
        self._voice_setup_required = False
        self.debounce = QTimer(self); self.debounce.setSingleShot(True); self.debounce.setInterval(100)
        self.pending_file_search = None
        self.paths = PathSearch(self)
        self.places = SavedPlaces()
        self.places_dirty = True
        self.place_query = None
        self.place_rows = []
        self.place_paths = {}
        self.file_results = []
        self.calculator = SearchCalculator(self)
        self.debounce.timeout.connect(self.start_file_search)
        self.voice = panel.context_tools.conversation if panel else VoiceSession(self.backend, self.settings, self)
        self.voice.started.connect(self.start_voice)
        if not panel: self.voice.transcribedText.connect(self.voice_submit)
        self.voice.changed.connect(self.voiceChanged)
        self.voice.levelChanged.connect(self.set_voice_level)
        self.voice.failed.connect(self.show_error)
        self.voice.setupRequested.connect(self.voice_setup_required)
        self.backend.messagesChanged.connect(self.update_messages)
        self.backend.requestsChanged.connect(self.update_requests)
        self.backend.sessionsChanged.connect(self.update_sessions)
        self.backend.overviewHistoryFailed.connect(self.history_failed)
        self._server_models=[dict(id="",name=tr("Serverstandard"))]
        self.backend.serverModelsChanged.connect(self.update_server_models)
        self.backend.sessionChanged.connect(lambda _: self.sessionsChanged.emit())
        self.backend.personaChanged.connect(self.sessionsChanged)
        self.backend.busyChanged.connect(lambda _: self.stateChanged.emit())
        self.backend.statusChanged.connect(self.set_status)
        self.backend.memoryStatus.connect(self.set_status)
        self.backend.failed.connect(self.failed)
        self.backend.recovered.connect(lambda line: self._error == line and self.show_error(''))
        self.watcher = QFileSystemWatcher(self)
        self.theme_timer = QTimer(self); self.theme_timer.setSingleShot(True)
        self.theme_timer.timeout.connect(self.reload_settings)
        self.watcher.fileChanged.connect(lambda _: self.theme_timer.start(60))
        self.watcher.directoryChanged.connect(lambda _: self.theme_timer.start(60))
        self.applications = ApplicationCatalogue(applications, self, lambda: self._search_apps and
                                                 not self._hidden and not self._conversation)
        self.applications.changed.connect(self.applications_changed)
        self.pending_app_submit = None
        self.waiting_for_apps = False
        self._search_apps = self._search_files = self._search_settings = self._search_math = True
        self._search_places = True
        self._hidden = prepared
        self.reload_settings(refresh_search=False)
        self.search()
        if panel:
            panel.composer.textChanged.connect(lambda: self.set_query(panel.composer.toPlainText()))
            self.queryChanged.connect(lambda: panel.composer.setPlainText(self._query) if panel.composer.toPlainText() != self._query else None)
            panel.backend.sessionChanged.connect(lambda _: self.sync_panel())
            self.sync_panel()

    def sync_panel(self):
        if not self.panel: return
        self.directory = self.backend.directory
        self._attachments = list(self.panel.paths)
        self._mode = self.panel.mode.currentData()
        self._learn = self.panel.context_tools.learn.isChecked()
        self._auto_approve = self.panel.dont_ask.isChecked()
        self._conversation = bool(self.backend.session or self.backend.messages or self.backend.busy)
        self.set_query(self.panel.composer.toPlainText())
        self.update_messages(self.backend.messages)
        self.update_requests(self.backend.permissions, self.backend.questions)
        self.stateChanged.emit()

    @Slot()
    def expand(self): self.expandRequested.emit()

    sharedConversation = Property(bool, lambda self: self.panel is not None, constant=True)
    attachments = Property('QVariantList', lambda self: self._attachments, notify=stateChanged)
    query = Property(str, lambda self: self._query, notify=queryChanged)
    homeView = Property(QObject, lambda self: self.home, constant=True)
    richView = Property(QObject, lambda self: self.rich, constant=True)
    results = Property('QVariantList', lambda self: self._results, notify=resultsChanged)
    selectedIndex = Property(int, lambda self: self._selection, notify=selectionChanged)
    conversation = Property(bool, lambda self: self._conversation, notify=stateChanged)
    busy = Property(bool, lambda self: self.backend.busy, notify=stateChanged)
    background = Property(bool, lambda self: self.backend.background, notify=stateChanged)
    hint = Property(str, lambda self: self._hint, notify=stateChanged)
    status = Property(str, lambda self: self._status, notify=stateChanged)
    error = Property(str, lambda self: self._error, notify=stateChanged)
    messages = Property('QVariantList', lambda self: self._messages, notify=messagesChanged)
    permissions = Property('QVariantList', lambda self: self._permissions, notify=requestsChanged)
    questions = Property('QVariantList', lambda self: self._questions, notify=requestsChanged)
    serverModels = Property('QVariantList',lambda self:self._server_models,notify=sessionsChanged)

    def update_server_models(self, rows):
        self._server_models=[dict(id='',name=tr('Serverstandard'))]+rows;self.sessionsChanged.emit()

    @Slot(str)
    def set_server_model(self, model):
        if not self.backend.busy:self.backend.server_model=model

    sessions = Property('QVariantList', lambda self: self._sessions, notify=sessionsChanged)
    historyError = Property(str, lambda self: self._history_error, notify=sessionsChanged)
    persona = Property(str, lambda self: self.backend.persona_choice(), notify=sessionsChanged)
    personaOptions = Property('QVariantList', lambda self: self.persona_options(), constant=True)
    session = Property(str, lambda self: self.backend.session, notify=sessionsChanged)
    theme = Property('QVariantMap', lambda self: self._theme, notify=themeChanged)
    execution = Property(str, lambda self: getattr(self.backend, 'execution', 'local'), notify=stateChanged)
    serverOrigin = Property(str, lambda self: getattr(self.backend, 'server_origin', ''), notify=stateChanged)
    # One calm line of the conversation: this device answers because the Lumen Server was out of reach, or the server
    # conversation has no key of the person's own (DesktopBackend.notice).
    notice = Property(str, lambda self: self.backend.notice() if hasattr(self.backend, 'notice') else '', notify=stateChanged)
    # Whether this desktop is paired with a Lumen Server, so that the choice of where a conversation runs means something.
    paired = Property(bool, lambda self: has_pairing(), notify=stateChanged)
    mode = Property(str, lambda self: self._mode, notify=stateChanged)
    autoApprove = Property(bool, lambda self: self._auto_approve, notify=stateChanged)
    learn = Property(bool, lambda self: self._learn, notify=stateChanged)
    voiceActive = Property(bool, lambda self: self.voice.active, notify=voiceChanged)
    voiceState = Property(str, lambda self: self.voice.state, notify=voiceChanged)
    voiceStatus = Property(str, lambda self: self.voice.status, notify=voiceChanged)
    voiceLevel = Property(float, lambda self: self._voice_level, notify=voiceChanged)
    voiceSetupRequired = Property(bool, lambda self: self._voice_setup_required, notify=voiceChanged)

    @Slot(result=bool)
    def clipboard_protected(self):
        from clipboard_image import protected_clipboard
        return protected_clipboard(QGuiApplication.clipboard())

    @Slot(result=bool)
    def paste_image(self):
        """True consumes paste; False leaves normal text insertion to QML."""
        if self.clipboard_protected(): return True
        mime=QGuiApplication.clipboard().mimeData()
        from clipboard_image import has_image
        if not has_image(mime): return False
        if self.backend.busy: return True
        if len(self._attachments)>=24:
            self.show_error(tr('Bitte höchstens 24 Anhänge hinzufügen.')); return True
        from clipboard_image import save
        try:
            path=save(mime)
            if path: self.add_attachments([QUrl.fromLocalFile(path).toString()])
        except (OSError,ValueError,TypeError) as error: self.show_error(str(error))
        return True

    @Slot(str, result=str)
    def text(self, source):
        return tr(source)

    def persona_options(self):
        import lumen_service
        try: presets = lumen_service.persona_catalogue()['presets']
        except (OSError, ValueError): presets = []
        return [dict(id='', title=tr('Persönlichkeit · Globale Einstellung'))] + [dict(id=row['id'], title=row['title']) for row in presets]

    @Slot(str)
    def set_persona(self, choice):
        self.backend.set_persona(choice)

    @Slot()
    def reload_settings(self, *, refresh_search=True):
        self.settings.sync()
        search_apps = self.settings.value('search/apps', True, type=bool)
        search_files = self.settings.value('search/files', True, type=bool)
        search_settings = self.settings.value('search/settings', True, type=bool)
        search_math = self.settings.value('search/calculator', True, type=bool)
        sources = (search_apps, search_files, search_settings, search_math)
        sources_changed = sources != (self._search_apps, self._search_files, self._search_settings, self._search_math)
        self._search_apps, self._search_files, self._search_settings, self._search_math = sources
        if not search_apps:
            self.pending_app_submit = None
        self.applications.start()
        places_enabled = self.settings.value('search/places', True, type=bool)
        places_changed = places_enabled != self._search_places
        self._search_places = places_enabled
        self.places_dirty = True
        if refresh_search and self.place_query and places_enabled and not self._hidden and not self._conversation:
            places_changed = self.places.refresh() or places_changed
            self.places_dirty = False
        self.home.set_recent_enabled(self.settings.value('search/recent', True, type=bool))
        if sources_changed and refresh_search and not self._hidden and not self._conversation:
            self.debounce.stop()
            self.search()
        elif places_changed and refresh_search and not self._hidden and not self._conversation and self.place_query:
            self.merge_locations()
        name = normalize_design(self.settings.value('appearance', DEFAULT_DESIGN))
        values = COLORS.get(name)
        if values is None:
            palette = QGuiApplication.palette()
            values = tuple(palette.color(role).name() for role in (QPalette.Window, QPalette.Base,
                QPalette.AlternateBase, QPalette.Text, QPalette.Button, QPalette.Mid, QPalette.Dark,
                QPalette.Highlight, QPalette.HighlightedText))
        theme = dict(zip(('window', 'base', 'hover', 'text', 'button', 'border', 'muted', 'accent', 'onAccent'), values))
        theme.update(name=name, radius=RADII[name], light=QColor(theme['window']).lightness() >= 128)
        from ui_typography import metrics
        theme.update(metrics(self.settings))
        if theme != self._theme:
            self._theme = theme; self.themeChanged.emit(); self.update_messages(self.backend.messages)
        self._auto_approve = self.settings.value('autoApproveTools', False, type=bool)
        self.backend.set_auto_approve(self._auto_approve); self.stateChanged.emit()
        file = Path(self.settings.fileName()); file.parent.mkdir(parents=True, exist_ok=True)
        for path in (file, file.parent, *self.places.watch_paths()):
            if path.exists() and str(path) not in self.watcher.files()+self.watcher.directories(): self.watcher.addPath(str(path))

    @Slot(str)
    def set_query(self, text):
        if text == self._query: return
        self.pending_app_submit = None
        self.clear_place_error()
        self._query = text; self.queryChanged.emit()
        if not self._conversation and not self._hidden:
            self.search(delay_files=True)

    def set_hint(self, text):
        self._hint = text; self.stateChanged.emit()

    def set_status(self, text):
        self._status = text; self.stateChanged.emit()

    def show_error(self, text, *, source=''):
        self._error_source = source
        self._error = text; self.stateChanged.emit()

    def clear_place_error(self):
        if self._error_source == 'places':
            self.show_error('')

    def failed(self, text):
        if not self._query: self.set_query(self.last_prompt)
        self.show_error(text)

    def cancel_scan(self):
        self.paths.cancel()
        self.calculator.cancel()
        self.debounce.stop()
        self.pending_file_search = None
        self.generation += 1
        if self.process: self.process.kill(); self.process = None

    @staticmethod
    def result(title, detail, kind, value, icon):
        return dict(title=title, detail=detail, kind=kind, value=value, icon=icon)

    def publish_results(self):
        if self._error_source == 'apps' and (not self._search_apps or not self.applications.failed):
            self.show_error('')
        self.resultsChanged.emit(); self.selectionChanged.emit()

    def matching_apps(self, query, limit):
        rows = []
        if not self._search_apps or limit < 1:
            return rows
        terms = query.casefold().split()
        for title, identity, icon in self.applications.rows:
            name = title.casefold()
            if all(term in name for term in terms):
                rows.append(self.result(title, tr('Anwendung'), 'app', identity, icon))
                if len(rows) == limit:
                    break
        return rows

    @Slot()
    def applications_changed(self):
        if self._hidden or self._conversation or not self._search_apps:
            return
        if self.place_query:
            if self.waiting_for_apps:
                self._selection = 0
                self.waiting_for_apps = False
            self.merge_locations(refresh_places=False, refresh_apps=True)
        elif not self._query.strip():
            self._results = self.matching_apps('', 6)
            self.publish_results()
        if self.pending_app_submit == self._query:
            self.pending_app_submit = None
            if self.applications.failed:
                self.show_error(tr('App-Liste nicht verfügbar.'), source='apps')
            elif 0 <= self._selection < len(self._results):
                self.submit()

    def activate_search(self):
        self._hidden = False
        self.reload_settings(refresh_search=False)
        if hasattr(self.backend, 'follow_pairing'): self.backend.follow_pairing()
        if not self._conversation:
            self.debounce.stop()
            self.search()

    @Slot()
    def search(self, *, delay_files=False):
        if self._conversation: return
        query = self._query.strip()
        same_search = self.place_query is not None and query == self.last_query
        server = self.selected_server() if same_search else None
        needs_selection = same_search and self._selection < 0 and not self.waiting_for_apps
        self.cancel_scan(); self._results = []; self._selection = -1 if needs_selection else 0; self.navigated = False
        self.waiting_for_apps = False
        self.place_query = None
        self.file_results = []
        self.place_paths = {}
        self.last_query = query
        if not query:
            self._results = self.matching_apps('', 6)
            self.set_hint(tr('Suchbegriff eingeben oder eine Frage stellen.'))
            self.publish_results(); return
        path = local_path(self._query, self.directory)
        if path is not None:
            self.paths.start(path, delay_files, self._search_files)
            return
        expression = calculation(query) if self._search_math else None
        if expression is not None:
            self._results.append(self.calculator.pending(expression))
            if query.startswith('='):
                self.set_hint('')
                self.publish_results()
                return
        query = query[:300]
        self.set_hint(tr('Enter startet · Umschalt+Enter für eine neue Zeile'))
        question = '?' in query or query.lower().split()[0] in ('wie', 'warum', 'was', 'welche', 'welcher', 'wieso', 'kannst', 'erkläre', 'how', 'why', 'what', 'which', 'who', 'where', 'when', 'can', 'could', 'explain')
        ask = self.result(query, tr('Hier mit Lumen besprechen'), 'question', query, 'lumen')
        if question:
            self._results.append(ask)
        elif self._search_settings:
            from settings_destinations import matching_pages
            for name, flag in matching_pages(query):
                self._results.append(self.result(name, tr('In den Lumen-Einstellungen öffnen'), 'setting', flag, 'configure'))
        self._results.extend(self.matching_apps(query, 20 - len(self._results)))
        if not question: self._results.append(ask)
        self.place_query = (query, question)
        self.merge_locations(previous_server=server)
        if not self._search_files: return
        self.pending_file_search = query
        if delay_files:
            self.debounce.start()
        else:
            self.start_file_search()

    def selected_server(self):
        if 0 <= self._selection < len(self._results):
            row = self._results[self._selection]
            if row['kind'] == 'place' and not self.result_folder(row):
                return row['value']
        return None

    def merge_locations(self, *, refresh_places=True, previous_server=None, refresh_apps=False):
        """Add saved places and streamed files while keeping the keyboard target stable."""
        if not self.place_query:
            return
        query, question_first = self.place_query
        server = previous_server or (self.selected_server() if not refresh_apps or self.navigated else None)
        selected = self._results[self._selection] if 0 <= self._selection < len(self._results) else None
        if not self.navigated and not (refresh_apps and selected and selected['kind'] == 'app'):
            selected = None
        selected_path = self.result_folder(selected) if selected else ''
        if refresh_places:
            if self._search_places and self.places_dirty:
                self.places.refresh()
                self.places_dirty = False
            self.place_rows = self.places.matches(query) if self._search_places else []
            self.place_paths = {row['value']: self.places.local_path(row['value']) for row in self.place_rows}
        saved_paths = set(self.place_paths.values())
        locations = self.place_rows + [row for row in self.file_results if row['value'] not in saved_paths]
        rows = [row for row in self._results if row['kind'] not in ('place', 'file', 'folder')]
        if refresh_apps:
            rows = [row for row in rows if row['kind'] != 'app']
            app_index = len(rows) if question_first else len(rows) - 1
            rows[app_index:app_index] = self.matching_apps(query, 20 - app_index)
        index = len(rows) if question_first else len(rows) - 1
        rows[index:index] = locations
        self._results = rows
        if server:
            # An index can now identify another login on exactly the same server.
            self._selection = next((i for i, row in enumerate(rows)
                                    if row['kind'] == 'place' and row['value'] == server), -1)
        elif selected in rows:
            self._selection = rows.index(selected)
        elif selected and selected['kind'] == 'app':
            self._selection = next((i for i, row in enumerate(rows)
                                    if row['kind'] == 'app' and row['value'] == selected['value']), -1)
        elif selected:
            self._selection = next((i for i, row in enumerate(rows) if selected_path and
                                    self.result_folder(row) == selected_path), min(self._selection, len(rows) - 1))
        elif self._selection >= 0:
            self._selection = 0
        if (self._search_apps and (not self.applications.ready or self.applications.failed) and not self.navigated
                and not question_first and rows and rows[0]['kind'] in ('place', 'file', 'folder', 'question')):
            # A not-yet-loaded app can rank above these rows. Don't highlight a provisional default.
            self._selection = -1
            self.waiting_for_apps = True
        self.publish_results()

    def result_folder(self, row):
        if row['kind'] == 'place':
            return self.place_paths.get(row['value'], '')
        return row['value'] if row['kind'] == 'folder' else ''

    def start_file_search(self):
        query = self.pending_file_search
        self.pending_file_search = None
        if query is None or self._hidden or self._conversation: return
        generation = self.generation; process = worker_process(self); self.process = process
        self.scan_jobs.append(process); buffer = bytearray(); finished = False
        timer = QTimer(process); timer.setSingleShot(True); timer.timeout.connect(process.kill)
        def read():
            buffer.extend(bytes(process.readAllStandardOutput()))
            changed = False
            while b'\n' in buffer:
                line, _, rest = buffer.partition(b'\n'); buffer[:] = rest
                if generation != self.generation: continue
                try: value = json.loads(line)
                except ValueError: continue
                if isinstance(value, dict) and 'path' in value:
                    folder = value['directory']
                    row = self.result(value['name'], str(Path(value['path']).parent), 'folder' if folder else 'file', value['path'], 'folder' if folder else 'text-x-generic')
                    self.file_results.append(row); changed = True
            if changed:
                self.merge_locations(refresh_places=False)
        def done(code=0, *_):
            nonlocal finished
            if finished: return
            finished = True; timer.stop(); read()
            if process in self.scan_jobs: self.scan_jobs.remove(process)
            if self.process is process:
                self.process = None
                self.set_hint(tr('Dateisuche unterbrochen.') if code else tr('Enter startet · Umschalt+Enter für eine neue Zeile'))
            process.deleteLater()
        process.readyReadStandardOutput.connect(read); process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done(-1) if error == QProcess.FailedToStart else None)
        process.start(sys.executable, [str(Path(__file__).with_name('file_listing_worker.py'))])
        process.write((json.dumps(dict(root=self.directory, query=query, hidden=False, limit=100, classify_links=True))+'\n').encode())
        process.closeWriteChannel(); timer.start(8000)

    @Slot(int)
    def move_selection(self, offset):
        self.pending_app_submit = None
        self.waiting_for_apps = False
        self.calculator.copy_when_ready = False
        self.navigated = True
        self._selection = max(0, min(len(self._results)-1, self._selection+offset)); self.selectionChanged.emit()

    @Slot(int)
    @Slot(int, str, str)
    def activate_result(self, index, kind=None, value=None):
        if 0 <= index < len(self._results):
            row = self._results[index]
            if kind is None or (row['kind'], row['value']) == (kind, value):
                self.pending_app_submit = None
                self.waiting_for_apps = False
                self.navigated = True
                self._selection = index
                self.submit(False)

    @Slot('QVariantList')
    def add_attachments(self, urls):
        if self.backend.busy:return
        for value in urls[:24]:
            url=QUrl(str(value))
            if url.isLocalFile() and url.toLocalFile() not in self._attachments:
                self._attachments.append(url.toLocalFile())
        self._attachments=self._attachments[:24]
        if self.panel: self.panel.paths=list(self._attachments);self.panel.update_context()
        self.stateChanged.emit()

    @Slot(str)
    def set_execution(self, target):
        if hasattr(self.backend, 'set_execution'):
            self.backend.set_execution(target)
            self.stateChanged.emit()

    @Slot()
    def check_server(self):
        if self.execution == 'server': self.backend.poll()

    @Slot()
    def clear_attachments(self):
        if not self.backend.busy:
            self._attachments=[]
            if self.panel: self.panel.paths=[];self.panel.update_context()
            self.stateChanged.emit()

    @Slot(bool)
    def submit(self, ask=False):
        if self.backend.busy: return
        if not self._conversation and self.last_query != self._query.strip(): self.search()
        query = self._query.strip()
        if self._conversation or ask:
            self.pending_app_submit = None
            if not query: return
            if self.panel:
                self.cancel_scan()
                self._conversation = True; self.panel.submit(query)
                self.stateChanged.emit(); self.focusRequested.emit(); return
            if hasattr(self.backend, 'preflight') and not self.backend.preflight(self._attachments): return
            self.cancel_scan(); self._conversation = True; self.last_prompt = query; self._error = ''
            self.set_hint(tr('Gespräch · Antworten und Rückfragen bleiben in dieser Suche.'))
            self.set_query('')
            prompt = query + (tr('\n\nErkläre die wesentlichen Schritte, ihre Wirkung und wie ich sie selbst wiederholen kann.') if self._learn else '')
            self.backend.background_task = False
            import mimetypes
            files=[]
            if self._attachments and self.execution=='server':
                files=[(path,mimetypes.guess_type(path)[0] or 'text/plain') for path in self._attachments]
            elif self._attachments:
                prompt += tr('\n\nAusgewählte Pfade (Kontext):\n')+'\n'.join(self._attachments)
                for path in self._attachments:
                    mime=mimetypes.guess_type(path)[0] or ''
                    if mime.startswith('image/') or mime=='application/pdf':files.append((path,mime))
            context={'context_data':{'note_reference':self.note_context['reference']}} if self.note_context else {}
            if self.backend.send(prompt, files, agent=self._mode, memory_text=query,**context) is False:
                self.set_query(query)
            else:self.note_context={}
            self.focusRequested.emit(); return
        if self.waiting_for_apps:
            self.pending_app_submit = self._query
            if self.applications.failed:
                self.applications.start()
            return
        if self._selection < 0:
            return
        if not self._results: self.submit(True); return
        row = self._results[self._selection]
        if row['kind'] in ('math', 'math-wait', 'math-info'):
            self.calculator.activate(row)
            return
        if row['kind'] == 'path-wait':
            self.paths.open_when_ready()
            return
        if row['kind'] == 'path-info':
            return
        if row['kind'] == 'question': self.submit(True); return
        try:
            if row['kind'] == 'setting':
                if self.open_setup(row['value']):
                    self.clear_place_error()
                    self.hideRequested.emit()
                return
            if row['kind'] in ('folder', 'reveal'):
                from lumen_detail_routes import launch
                action = '--open-folders' if row['kind'] == 'folder' else '--reveal-items'
                launch('lumen-files', [action, row['value']])
            elif row['kind'] == 'place':
                self.settings.sync()
                if not self.settings.value('search/places', True, type=bool):
                    self._search_places = False
                    self.merge_locations()
                    return
                try:
                    self.places.activate(row['value'])
                except (OSError, ValueError) as error:
                    self.merge_locations()
                    self.show_error(str(error), source='places')
                    return
            elif row['kind'] == 'app':
                from lumen_actions import desktop_file
                subprocess.Popen(['gio', 'launch', str(desktop_file(row['value']))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(row['value'])):
                raise ValueError(tr('Der Treffer konnte nicht geöffnet werden.'))
            self.clear_place_error()
            self.hideRequested.emit()
        except (OSError, ValueError) as error: self.show_error(str(error))

    @Slot()
    def browse(self):
        returning = self._conversation
        self._conversation = False; self.stateChanged.emit()
        if returning and not self._hidden:
            self.reload_settings(refresh_search=False)
            self.search(delay_files=True)
        self.home.start()

    @Slot()
    def show_conversation(self):
        self.pending_app_submit = None
        self.cancel_scan()
        self._conversation = True; self.stateChanged.emit()

    def update_messages(self, messages):
        rows, answer = message_rows(messages, self.rich.file_results)
        for row in rows:
            for block in row['blocks']:
                for item in block.get('items', []):
                    item['checked'] = self._answer_checks.get((self.backend.session, row['key'], item['key']), item['checked'])
        self.last_answer = answer
        if rows != self._messages: self._messages = rows; self.messagesChanged.emit()

    def submit_view(self, text, data):
        if self.backend.busy: return
        self._conversation = True; self._error = ''; self.last_prompt = text
        self.backend.send(text, [], agent=self._mode, memory_text=text, context_data=data)
        self.stateChanged.emit()

    def update_requests(self, permissions, questions):
        names = {'edit': tr('Dateien ändern'), 'bash': tr('Befehl ausführen'),
                 'external_directory': tr('Auf Ordner zugreifen'), 'read': tr('Dateien lesen'),
                 'webfetch': tr('Website abrufen'), 'task': tr('Teilaufgabe ausführen')}
        permissions = [dict(request, label=names.get(request.get('permission'), tr('Aktion ausführen'))) for request in permissions]
        if self._permissions == permissions and self._questions == questions: return
        self._permissions = permissions; self._questions = questions; self.requestsChanged.emit()

    def history_failed(self, message):
        self._history_error = message
        self.sessionsChanged.emit()

    def update_sessions(self, sessions):
        self._history_error = ''
        self._sessions = [dict(id='', title=tr('Neues Gespräch'))] + [dict(id=s['id'], title=s.get('title') or tr('Gespräch'), updated=s.get('time', {}).get('updated', 0)) for s in sorted(sessions, key=lambda s: s.get('time', {}).get('updated', 0), reverse=True)]
        if self.backend.session and not any(s['id'] == self.backend.session for s in self._sessions):
            self._sessions.append(dict(id=self.backend.session, title=tr('Aktuelles Gespräch')))
        self.sessionsChanged.emit()

    @Slot(str)
    def select_session(self, identity):
        if self.backend.busy: return
        if identity != self.backend.session and self.panel and (self.panel.composer.toPlainText().strip() or self.panel.paths):
            self.show_error(tr('Bitte den Entwurf oder angehängte Dateien zuerst abschließen.')); return
        self.voice.stop(); self._conversation = bool(identity); self._error = ''
        if self.panel and identity:
            self.panel.paths=[];self.panel.update_context()
        self.backend.select_session(identity) if identity else self.reset()
        self.stateChanged.emit()

    @Slot()
    def load_sessions(self): self.backend.refresh_sessions()

    @Slot(str, bool)
    def permission_reply(self, identity, allow): self.backend.permission_reply(identity, allow)

    @Slot(str, 'QVariantList')
    def question_reply(self, identity, answers):
        request = next((q for q in self._questions if q['id'] == identity), None)
        if not request: return
        if len(answers) != len(request['questions']) or any(not isinstance(a, list) or not a or any(not isinstance(v, str) or not v.strip() for v in a) for a in answers):
            self.show_error(tr('Bitte jede Frage beantworten oder die Rückfrage überspringen.')); return
        self._error = ''; self.stateChanged.emit(); self.backend.question_reply(identity, answers)

    @Slot(str)
    def skip_question(self, identity): self.backend.question_reply(identity)

    @Slot(bool)
    def set_auto_approve(self, enabled):
        self._auto_approve = enabled; self.settings.setValue('autoApproveTools', enabled); self.settings.sync()
        self.backend.set_auto_approve(enabled)
        if self.panel: self.panel.dont_ask.setChecked(enabled)
        self.stateChanged.emit()

    @Slot(str)
    def set_mode(self, mode):
        if mode in ('build', 'plan') and not self.backend.busy:
            self._mode = mode
            if self.panel: self.panel.mode.setCurrentIndex(self.panel.mode.findData(mode))
            self.stateChanged.emit()

    @Slot(bool)
    def set_learn(self, enabled):
        self._learn = enabled
        if self.panel: self.panel.context_tools.learn.setChecked(enabled)
        self.stateChanged.emit()

    @Slot()
    def reset(self):
        if self.backend.busy: return
        self.voice.stop()
        if self.panel: self.panel.new_conversation();self.panel.paths=[];self.panel.update_context()
        else: self.backend.start_conversation()
        self._conversation = False
        self.reload_settings(refresh_search=False)
        self.note_context={}
        self._error = ''; self.last_prompt = ''; self._attachments=[]; self.set_query(''); self.search(); self.stateChanged.emit(); self.focusRequested.emit()

    @Slot()
    def stop(self): self.voice.stop(); self.backend.stop()

    @Slot()
    def toggle_voice(self):
        self._voice_setup_required = False; self._error = ''
        self.voice.toggle(); self.voiceChanged.emit(); self.stateChanged.emit()

    def voice_setup_required(self):
        self._voice_setup_required = True; self.voiceChanged.emit()
        self.show_error(tr('Sprachgespräche sind noch nicht vollständig eingerichtet. Mikrofon, Spracherkennung und Stimme unter „Sprache einrichten“ prüfen.'))

    @Slot()
    def open_voice_setup(self):
        self.open_setup('--speech')

    @Slot()
    def interrupt_voice(self): self.voice.interrupt()

    def set_voice_level(self, level): self._voice_level = level; self.voiceChanged.emit()

    def start_voice(self):
        self.show_conversation()

    def voice_submit(self, text): self.set_query(text); self.submit(True)

    @Slot()
    def hidden(self):
        self._hidden = True
        self.pending_app_submit = None
        self.home.stop(); self.debounce.stop(); self.voice.stop(); self.cancel_scan()

    @Slot(str, str, bool)
    def check_answer_item(self, message, key, checked):
        # Local reading aid, never a tool invocation or a change to model history.
        for row in self._messages:
            if row['key'] != message: continue
            for block in row['blocks']:
                for item in block.get('items', []):
                    if item['key'] == key:
                        self._answer_checks[(self.backend.session, message, key)] = checked
                        item['checked'] = checked
        self.answerChecksChanged.emit()

    @Slot(str, str, bool, result=bool)
    def answer_item_checked(self, message, key, default):
        return self._answer_checks.get((self.backend.session, message, key), default)

    @Slot('QVariantMap', float, result=str)
    def answer_table(self, block, width):
        from answer_blocks import table_html
        return table_html(block, width, self._theme['muted'], self._theme['border'], self._theme['fontSize'])

    @Slot()
    def copy_answer(self): QGuiApplication.clipboard().setText(self.last_answer)

    @Slot(str)
    def open_link(self, link):
        url = QUrl(link)
        if url.scheme() in ('https', 'http'): QDesktopServices.openUrl(url)

    @Slot()
    def open_setup(self, section=None):
        from lumen_launch import executable
        if section is None and not self._conversation: section = '--search-settings'
        try:
            subprocess.Popen([executable('lumen-settings')] + ([section] if section else []), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError as error:
            self.show_error(str(error))
            return False

    @Slot(bool)
    def capture_knowledge(self, remember):
        if self.memory_job or not self.last_answer.strip(): return
        if len(self.last_answer) > 20000: self.show_error(tr('Bitte einen Abschnitt bis 20.000 Zeichen auswählen.')); return
        from lumen_memory import worker as memory_worker
        from wissen_data import worker as notebook_worker
        title = prompt_title(self.last_prompt or tr('Gespräch mit Lumen'))
        source = tr('Von dir gespeichert · Gespräch „')+title+'“'; text = self.last_answer
        job = Job(lambda job: memory_worker(job, self.tracker.store, 'remember', title=title, text=text, source=source) if remember else notebook_worker(job, self.tracker.store, 'save_memory', title=title, text=text, source=source), self)
        self.memory_job = job
        job.result.connect(lambda _: self.set_status(tr('Im Lumen-Gedächtnis gespeichert.') if remember else tr('In deinem Notizbuch gespeichert.')))
        job.failed.connect(self.show_error)
        def done(): self.memory_job = None; job.deleteLater()
        job.finished.connect(done); job.start()

    def recovery_state(self):
        messages = [dict(info=dict(role=m.get('info', {}).get('role')), parts=[dict(type='text', text='\n\n'.join(p.get('text', '') for p in m.get('parts', []) if p.get('type') == 'text' and not p.get('synthetic'))[:20000])]) for m in self.backend.messages[-20:]]
        return dict(conversation=self._conversation, rich_view=self.rich.recovery_state(), chat=dict(directory=self.backend.directory, session=self.backend.session, draft=self._query[:100000], messages=messages, paths=self._attachments, mode=self._mode, execution=self.execution, placed=getattr(self.backend, 'placed', False), persona=self.backend.persona_choice()))

    def restore_recovery(self, state):
        if self.backend.busy: raise ValueError(tr('Bitte den laufenden Auftrag zuerst abschließen.'))
        chat = state.get('chat')
        if not isinstance(chat, dict) or not isinstance(chat.get('messages', []), list): raise ValueError(tr('Keine gültige Sitzungssicherung.'))
        self.backend.new_conversation(chat.get('directory') or self.directory)
        # An empty chat nobody placed follows the pairing of today. Versions without `placed` kept a draft where it was.
        held = chat.get('session') or chat.get('messages') or chat.get('placed', chat.get('draft'))
        if held and chat.get('execution') in ('local', 'server'): self.set_execution(chat['execution'])
        self.backend.session = str(chat.get('session', '')); self.backend.messages = chat.get('messages', [])
        if not self.backend.session: self.backend.set_persona(chat.get('persona', ''))
        self._attachments=[p for p in chat.get('paths',[]) if isinstance(p,str) and p.startswith('/')][:24]
        self._conversation = bool(state.get('conversation')); self._mode = 'plan' if chat.get('mode') == 'plan' else 'build'
        self.update_messages(self.backend.messages); self.set_query(str(chat.get('draft', ''))[:100000])
        self.rich.restore(state.get('rich_view'))
        self.set_status(tr('Wiederhergestellt · Kein Auftrag wurde erneut gestartet')); self.sessionsChanged.emit()
        if self.backend.session and self.execution == 'server':
            self.backend.poll()
        if not self._conversation: self.search()

    def shutdown(self):
        self.applications.close()
        self.home.shutdown()
        self.debounce.stop(); self.theme_timer.stop(); self.cancel_scan(); self.voice.stop()
        for process in self.scan_jobs[:]: process.kill(); process.waitForFinished(1000)
        if self.memory_job: self.memory_job.cancelled.set(); self.memory_job.wait(3000)
        if not self.panel: self.tracker.interrupt(); self.backend.shutdown()
