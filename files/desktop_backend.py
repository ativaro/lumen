"""Explicit native server conversations over the existing paired-device bridge."""
import http.client
import threading
from uuid import UUID, uuid4, uuid5
from urllib.error import HTTPError, URLError
from pathlib import Path
import os
import stat
import json

from PySide6.QtCore import QDateTime, QLocale, QObject, Signal, Slot
from assistant_backend import OpenCodeBackend
from lumen_conversation_binding import connection, has_pairing, PREFIX
from lumen_i18n import tr
import seat_notice

# Daemon HTTP workers let a window/process close without cancelling the server job.
# The reply object stays alive until the worker finishes; Qt disconnects closed UIs.
_workers = set()


class Reply(QObject):
    result = Signal(object)
TERMINAL = {'completed', 'cancelled', 'failed', 'interrupted'}
# How long a new conversation waits for the Lumen Server before this device answers instead.
PROBE_SECONDS = 3


def out_of_reach(error):
    """The Lumen Server did not take the request up: no connection, no answer in time, or a gateway with no server
    behind it. Any other answer, a refusal included, shows that it is there."""
    if isinstance(error, HTTPError):
        return error.code in (502, 503, 504)
    return isinstance(error, (URLError, TimeoutError, http.client.HTTPException))


def visible(text, output=False, exact=False):
    """Marks what a card could not show, each as \\u{…}: control, direction and separator characters. A command also
    doubles the backslash, so that no text passes for a mark, and marks each of its line breaks and tabs; output keeps
    its own lines and tabs. A search query (`exact`) keeps its backslashes, since it is shown as it leaves, and marks
    the three characters that a text widget draws as nothing or takes for a line break, too."""
    import unicodedata
    parts = []
    for ch in text:
        if output and ch in '\n\t':
            parts.append(ch)
        elif ch == '\\' and not exact:
            parts.append('\\' * 2)
        elif unicodedata.category(ch) in ('Cc', 'Cf', 'Zl', 'Zp') or exact and ch in '\ufdd0\ufdd1\ufffc':
            parts.append('\\' + f'u{{{ord(ch):X}}}')
            if ch == '\n':
                parts.append(ch)
        else:
            parts.append(ch)
    return ''.join(parts)


def search_card(row):
    """The request of a search the Server holds back until the person's yes (kind `tool`, operation `search`): the
    words of the web card, the query as it would leave and who receives it. Its `heading` stands in place of a
    surface's general one, `meta` numbers the labels and `field` the query, which stands in a field of its own;
    without a query or a recipient there is nothing to allow."""
    query, recipient, country = (row.get(key) or '' for key in ('body', 'device_name', 'country'))
    # Each title is marked here, where the catalogue check reads it.
    titles = {'Websuche': tr('Websuche'), 'Ortssuche für das Wetter': tr('Ortssuche für das Wetter')}
    title = row.get('title') or 'Websuche'
    lines = [(tr('Lumen hat hier Privates von dir und fremde Inhalte gelesen. Diese Suche geht erst mit deinem Ja '
                 'hinaus: genau so, genau einmal.'), False), (tr('Suchfrage'), True), (visible(query, exact=True), False)]
    if country:
        lines += [(tr('Land'), True), (visible(country, exact=True), False)]
    lines += [(tr('Geht an'), True), (visible(recipient, exact=True), False)]
    return dict(id='tool:' + str(row['id']), permission='server', heading=titles.get(title) or visible(title, exact=True),
                patterns=[text for text, _ in lines], meta=[index for index, (_, quiet) in enumerate(lines) if quiet],
                field=2, incomplete=not (query and recipient), readonly=False)


def effect_cards(view):
    """Plain, complete display values from the private response. Never append them to messages.

    `display` lists the lines of a card; `meta` numbers the quieter ones: labels, times and checksums."""
    from datetime import datetime

    def when(value):
        # The server's instant in the window's language and this computer's time; anything else stays as it came.
        try:
            stamp = datetime.fromisoformat(value).timestamp()
        except ValueError:
            return visible(value)
        return QLocale().toString(QDateTime.fromSecsSinceEpoch(int(stamp)), QLocale.ShortFormat)

    # A line is a pair: its text, and whether it is metadata.
    def lines(row):
        action = row['selection']['action']
        snapshot = row['snapshot']
        fields = [(tr('Rechner'), True), (visible(row['device_name']), False),
                  (tr('Arbeitsordner'), True), (visible(snapshot['directory']), False),
                  (tr('Befehl'), True), (visible(action['command']), False)]
        for item in snapshot['files']:
            fields.extend([(visible(item['path']), False), (item['sha256'], True)])
        return fields

    def card(identity, kind, title, detail, readonly):
        return dict(id=identity, kind=kind, title=title, readonly=readonly, display=[text for text, _ in detail],
                    meta=[index for index, (_, quiet) in enumerate(detail) if quiet])

    # Each word is marked here, where the catalogue check reads it. The same words as the web card.
    states = {'completed':tr('Ausgeführt'),'failed':tr('Fehlgeschlagen'),'pending':tr('Wartet auf den Rechner'),
              'claimed':tr('In Arbeit'),'unknown':tr('Ausgang unklar'),'expired':tr('Abgelaufen'),
              'changed':tr('Die Freigabe oder die Eingabe hat sich geändert.'),'declined':tr('Abgelehnt')}
    prior = []
    cards = []
    results = {item['id']: item['result'] for item in view['outputs']}
    for old in view['history']:
        detail = [(when(old['time']), True), (states.get(old['state'], states['unknown']), False), *lines(old)]
        prior.extend(detail)
        result = results.get(old['id'])
        if result:
            detail.append((tr('Befehlsausgabe'), True))
            if result['stdout']:
                detail.append((visible(result['stdout'], True), False))
            if result['stderr']:
                detail.extend([(tr('Fehlerausgabe'), True), (visible(result['stderr'], True), False)])
            if not result['stdout'] and not result['stderr']:
                detail.append((tr('Keine Ausgabe'), False))
            if result['truncated']:
                detail.append((tr('Die Ausgabe hat die Längengrenze erreicht.'), False))
        cards.append(card('effect-history:'+old['id']+':'+old['state'], 'effect-history', tr('Vorherige Handlung'), detail, True))
    for row in view['pending']:
        detail = ([(tr('Vorherige Handlungen'), True), *prior] if prior else []) + lines(row)
        detail.extend([(tr('Du und Lumen sehen die Ausgabe; sie geht an deinen Modellanbieter.'), False),
                       (tr('Zeitlimit: 30 Sekunden. Kein Netzwerk. Nur bestätigte Eingaben.'), False),
                       ('bash, cat, wc, head, ls, sort, sleep, true', True)])
        cards.append(card('tool:'+row['id']+':'+row['fingerprint'], 'effect', tr('Befehl am Rechner prüfen'), detail, False))
    return cards


def message_rows(rows):
    messages = []
    for row in rows:
        identity = str(row['id'])
        messages.append(dict(info=dict(id=identity, role='user'), parts=[dict(type='text', text=row['prompt'])]))
        if row.get('result'):
            messages.append(dict(info=dict(id=identity+'-answer', role='assistant', parentID=identity),
                                 parts=[dict(type='text', text=row['result'])]))
    return messages


class DesktopBackend(OpenCodeBackend):
    executionChanged = Signal()
    serverModelsChanged = Signal(object)
    seatChanged = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.execution = 'local'
        self.server_model = ''
        self.prepared_context = []
        self.server_origin = ''
        self.binding = ''
        self.seat = 'used'  # what the service last reported: 'used', 'missing' or 'rejected' (seat_notice.py)
        self.remote_active = False
        self.remote_key = ''
        self.cancel_requested = False
        self.submitting = False
        self.server_sessions = []
        self.server_cursor = None
        self.history_rows = []
        self.history_more = False
        self.attempt = None  # what a new server conversation sends, while this device could still answer it instead
        self.fell_back = False  # this conversation runs on this device because the Lumen Server was out of reach
        # A paired desktop begins its conversation on the Lumen Server, as every conversation after it (start_conversation).
        if has_pairing() and self._pair():
            self.execution = 'server'
            self._run('models', lambda request: request('/bridge/models'))

    def _pair(self):
        """Takes the pairing for the server conversation: its address, its binding and whether the desktop holds the
        person's own key. False when the desktop has no usable pairing."""
        try:
            config, binding = connection()
        except (OSError, ValueError, KeyError):
            return False
        self.server_origin, self.binding = config['server'], binding
        self.seat = 'used' if self._has_seat(config) else 'missing'
        return True

    def start_conversation(self, directory=None):
        """The person begins a conversation: it runs on the Lumen Server when the desktop is paired and on this device
        when it is not. What she chose for the conversation before does not carry over; `set_execution` and a restored
        conversation keep theirs."""
        if not self.new_conversation(directory):
            return False
        target = 'server' if has_pairing() else 'local'
        if target != self.execution:
            self.set_execution(target)
        return True

    def set_execution(self, target):
        if self.busy or target not in ('local', 'server'):
            return False
        if target == self.execution:
            return True
        if target == 'server' and not self._pair():
            self.failed.emit(tr('Bitte Lumen Desktop zuerst mit einem Lumen Server verbinden.'))
            return False
        self.shutdown()
        self.execution = target
        self.new_conversation()
        self.sessionsChanged.emit([])
        self.executionChanged.emit()
        self.refresh_sessions()
        if target == 'server': self._run('models', lambda request: request('/bridge/models'))
        return True

    @staticmethod
    def _has_seat(config):
        try:
            from lumen_connect import has_seat
            return has_seat(config)
        except (OSError, ValueError, KeyError):
            return False

    def seat_notice(self):
        return seat_notice.text(self.seat) if self.execution == 'server' else ''

    def notice(self):
        """The one calm line of this conversation: this device answers because the Lumen Server was out of reach, or the
        server conversation has no key of the person's own."""
        return tr('Der Lumen Server ist nicht erreichbar. Dieses Gerät antwortet.') if self.fell_back else self.seat_notice()

    def _seated(self, state):
        if self.seat != state:
            self.seat = state
            self.seatChanged.emit()

    def pending(self):
        self.settings.sync()
        prefix = 'serverRequests/' + self.binding + '/'
        return [key.removeprefix(prefix) for key in self.settings.allKeys() if key.startswith(prefix)]

    def remember(self, key, remove=False):
        name = 'serverRequests/' + self.binding + '/' + key
        if remove:
            self.settings.remove(name)
        else:
            self.settings.setValue(name, True)
        self.settings.sync()

    def identity(self):
        prefix = PREFIX + self.binding + '/'
        if not self.session.startswith(prefix):
            raise ValueError('Different server identity')
        return str(UUID(self.session.removeprefix(prefix)))

    def _run(self, operation, function):
        generation, binding = self.generation, self.binding
        submission = (binding, self.session, self.remote_key)
        origin = self.server_origin
        def work():
            try:
                from lumen_connect import request, request_seated
                config, current = connection()
                if current != binding:
                    raise ValueError('Connection changed')
                def call(path, body=None, timeout=None):
                    return request(config, path, body, **({'timeout': timeout} if timeout else {}))
                # Her own task and her decisions go with her own key through the service (which lends it to nothing
                # else); every other call keeps the device token. The state says what the service did.
                call.seated = lambda path, body: request_seated(config, path, body)
                result = function(call)
                return generation, operation, result, False
            except HTTPError as error:
                rejected = operation == 'submit' and bool(submission[2]) and error.code == 413 and error.geturl() == origin + '/bridge/tasks'
                error.close()
                if rejected:
                    return generation, operation, dict(rejected_submission=submission, local_context_error=tr('Die gewählten Inhalte überschreiten das Serverlimit. Bitte weniger oder kleinere Quellen auswählen.')), False
                return generation, operation, None, True
            except Exception:
                # Never expose bearer headers, provider responses or credentials.
                return generation, operation, None, True
        reply = Reply()
        reply.result.connect(self._received)
        def deliver():
            try: reply.result.emit(work())
            finally:
                reply.deleteLater()
                _workers.discard(threading.current_thread())
        thread = threading.Thread(target=deliver, daemon=True)
        _workers.add(thread)
        thread.start()

    @Slot(object)
    def _received(self, response):
        try:
            self._apply_response(response)
        except (KeyError, ValueError, TypeError, AttributeError):
            generation, operation, _, _ = response
            self._apply_response((generation, operation, None, True))

    def _apply_response(self, response):
        generation, operation, data, error = response
        # The server's models belong to the pairing, not to a conversation: a conversation that began meanwhile keeps them.
        if (generation != self.generation and operation != 'models') or self.execution != 'server':
            return
        if operation == 'sessions_overview':
            if error:
                self.overviewHistoryFailed.emit(tr('Serververlauf konnte nicht geladen werden.'))
                return
            operation = 'sessions'
        if operation == 'submit' and not error and isinstance(data, dict) and 'seat' in data:
            self._seated(data.pop('seat'))
        if operation == 'submit':
            if not error and data.get('rejected_submission') is not None and data['rejected_submission'] != (self.binding, self.session, self.remote_key):
                return
            self.submitting = False
            if not error and data.get('unreachable'):
                self._answer_here()
                return
            if not error and data.get('local_context_error'):
                self.remember(self.remote_key,remove=True);self.remote_key='';self.remote_active=False
                self.polling=False;self.timer.stop();self.set_busy(False)
                self.failed.emit(data['local_context_error']);self.statusChanged.emit(tr('Auswahl verkleinern und erneut senden.'))
                return
        if error:
            if operation in ('models','approvals','approval_reply'):
                if operation=='models':self.serverModelsChanged.emit([])
                elif operation=='approval_reply':
                    self.permission_replies.clear()
                    # The Server confirms only with the person's own key of this desktop.
                    self.failed.emit(tr('Freigabe nicht bestätigt. Sie gilt nur mit dem Schlüssel der Person; zuerst die Verbindung wiederherstellen.')
                                     if self.seat != 'used' else tr('Freigabe nicht bestätigt. Serverstatus erneut prüfen.'))
                return
            if operation in ('sessions', 'sessions_more'):
                self.failed.emit(tr('Serververlauf konnte nicht geladen werden.'))
                return
            self.polling = False
            self.timer.stop()
            self.set_busy(False)
            self.failed.emit(tr('Server nicht erreichbar oder Zugriff nicht erlaubt. Verbindung prüfen; der Auftrag wurde nicht erneut gesendet.'))
            self.statusChanged.emit(tr('Serverstatus unbekannt · Verbindung prüfen'))
            return
        if operation == 'approvals':
            self.permissions = []
            for item in data:
                if item['kind'] in ('effect', 'effect-history'):
                    # A previous action is headed by its title in every surface already; do not repeat it below.
                    head = [] if item['readonly'] else [item['title']]
                    self.permissions.append(dict(id=item['id'], permission='server', patterns=head + item['display'],
                        meta=[index + len(head) for index in item['meta']], readonly=item['readonly']))
                elif item['kind'] == 'tool' and item.get('operation') == 'search':
                    self.permissions.append(search_card(item))
                else:
                    self.permissions.append(dict(id=item['kind']+':'+str(item['id']),permission='server',patterns=[item.get('title',''),item.get('origin',''),item.get('operation',''),json.dumps(item.get('before',{}),ensure_ascii=False),json.dumps(item.get('body',''),ensure_ascii=False)]))
            self.permission_replies.intersection_update(item['id'] for item in self.permissions)
            self.requestsChanged.emit([item for item in self.permissions if item['id'] not in self.permission_replies],[])
            return
        if operation == 'approval_reply':
            # The confirmed request leaves at once: its run goes on, and requests are read again only when it waits or ends.
            self.permissions = [item for item in self.permissions if item['id'] != data]
            self.publish_requests()
            self.poll()
            return
        if operation == 'models':
            self.serverModelsChanged.emit(data['items'])
            return
        if operation == 'history_more':
            existing = {row['id'] for row in self.history_rows}
            self.history_rows = [row for row in data if row['id'] not in existing]+self.history_rows
            self.history_more = bool(self.history_rows and self.history_rows[0].get('parent_id'))
            self.messages = message_rows(self.history_rows)
            self.messagesChanged.emit(self.messages)
            self.refresh_sessions()
            return
        if operation in ('sessions', 'sessions_more'):
            sessions = [dict(id=PREFIX+self.binding+'/'+row['id'], title=row['title']) for row in data['items']]
            self.server_sessions = (self.server_sessions if operation == 'sessions_more' else []) + sessions
            self.server_cursor = data.get('next')
            sessions = self.server_sessions[:]
            if self.server_cursor: sessions.append(dict(id=PREFIX+self.binding+'/more/'+self.server_cursor,title=tr('Weitere Gespräche laden')))
            if self.session and self.history_more: sessions.append(dict(id=PREFIX+self.binding+'/history',title=tr('Ältere Nachrichten laden')))
            sessions += [dict(id=PREFIX+self.binding+'/pending/'+key, title=tr('Übermittlung prüfen')) for key in self.pending()]
            self.sessionsChanged.emit(sessions)
            return
        if operation == 'submit' or operation == 'receipt':
            self.polling = False
            if data is None:
                self.set_busy(False)
                self.statusChanged.emit(tr('Noch keine Serverbestätigung. Verbindung erneut prüfen oder ein neues Gespräch beginnen.'))
                return
            if self.remote_key:
                self.remember(self.remote_key, remove=True)
            self.remote_key = ''
            self.session = PREFIX+self.binding+'/'+str(data['id'])
            self.sessionChanged.emit(self.session)
            self.polling = False
            self.poll()
            return
        self.polling = False
        row, history = data
        self.message_id = str(row['id'])
        latest = {item['id'] for item in history}
        self.history_rows = [item for item in self.history_rows if item['id'] not in latest]+history
        self.history_more = bool(self.history_rows and self.history_rows[0].get('parent_id'))
        self.messages = message_rows(self.history_rows)
        self.messagesChanged.emit(self.messages)
        state = row['state']
        if state in TERMINAL or state=='waiting_approval':
            def approvals(request):
                path = '/bridge/tasks/'+str(row['id'])+'/approvals'
                regular = request(path)
                if row.get('has_computer_effects'):
                    private, _ = request.seated(path+'?view=effects', None)
                    return regular + effect_cards(private)
                return regular
            self._run('approvals', approvals)
        if state in TERMINAL:
            was_active = self.remote_active
            self.remote_active = False
            self.cancel_requested = False
            self.set_busy(False)
            self.timer.stop()
            self.statusChanged.emit(tr('Server · Abgeschlossen') if state == 'completed' else tr('Server · Auftrag beendet'))
            if was_active:
                result = row.get('result', '') if state == 'completed' else ('Abgebrochen' if state == 'cancelled' else row.get('error') or tr('Serverauftrag fehlgeschlagen. Details im Server öffnen.'))
                if state in ('failed', 'interrupted'):
                    self.failed.emit(result)
                self.completed.emit(state == 'completed', result)
            self.refresh_sessions()
        elif self.cancel_requested and operation != 'cancel':
            self._cancel()
        else:
            self.remote_active = True
            self.set_busy(True)
            self.statusChanged.emit(tr('Server · Wartet auf Erlaubnis') if state == 'waiting_approval' else tr('Server · Lumen arbeitet …'))
            self.timer.start(1200)

    def _answer_here(self):
        """The Lumen Server did not answer the first question of a new conversation, so nothing was sent to it: this
        device answers the same message instead and says so (`notice`)."""
        text, files, args, kwargs, shown = self.attempt
        self.attempt = None
        self.remember(self.remote_key, remove=True)
        self.remote_key = ''
        self.remote_active = False
        self.set_busy(False)
        if shown in self.messages:
            self.messages.remove(shown)
            self.messagesChanged.emit(self.messages)
        if self.cancel_requested:
            self.cancel_requested = False
            self.statusChanged.emit(tr('Bereit'))
            return
        self.execution = 'local'
        self.fell_back = True
        self.sessionsChanged.emit([])
        self.executionChanged.emit()
        self.refresh_sessions()
        self.send(text, files, *args, **kwargs)

    def new_conversation(self, directory=None):
        if not super().new_conversation(directory):
            return False
        self.remote_active = False
        self.remote_key = ''
        self.cancel_requested = False
        self.attempt = None
        self.fell_back = False
        self.history_rows = []
        self.history_more = False
        return True

    def select_session(self, session):
        prefix = PREFIX+self.binding+'/'
        if self.execution == 'server' and session.startswith(prefix+'more/'):
            cursor = str(UUID(session.removeprefix(prefix+'more/')))
            self._run('sessions_more', lambda request: request('/bridge/conversations?before='+cursor))
            return
        if self.execution == 'server' and session == prefix+'history':
            if self.history_rows and self.history_more:
                identity = str(UUID(self.history_rows[0]['parent_id']))
                self._run('history_more', lambda request: request('/bridge/tasks/'+identity+'/history'))
            return
        self.history_rows = []
        self.history_more = False
        if not session.startswith(PREFIX):
            if self.execution != 'local' and not self.set_execution('local'):
                return
            return super().select_session(session)
        if self.execution != 'server' and not self.set_execution('server'):
            return
        if not self.new_conversation():
            return
        prefix = PREFIX+self.binding+'/'
        if not session.startswith(prefix):
            self.failed.emit(tr('Dieses Gespräch gehört zu einer anderen Serververbindung.'))
            return
        self.session = session
        self.sessionChanged.emit(session)
        if session.startswith(prefix+'pending/'):
            try: self.remote_key = str(UUID(session.removeprefix(prefix+'pending/')))
            except ValueError: return
        self.remote_active = True
        self.set_busy(True)
        self.poll()

    def refresh_sessions(self, *, overview=False):
        if self.execution == 'local':
            return super().refresh_sessions(overview=overview)
        self._run('sessions_overview' if overview else 'sessions', lambda request: request('/bridge/conversations'))

    def preflight(self, paths=False):
        if self.execution != 'server':
            return True
        self.prepared_context = []
        if paths:
            try:
                if not isinstance(paths, (list,tuple)) or len(paths)>20: raise ValueError('Invalid context')
                total=0
                for value in paths:
                    path=Path(value[0] if isinstance(value,tuple) else value)
                    if path.suffix.lower() not in ('.txt','.md','.json','.csv','.log','.py','.js','.ts','.yaml','.yml','.toml'):
                        raise ValueError('Unsupported context format')
                    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                    with os.fdopen(fd,'rb') as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('Not a file')
                        raw=stream.read(60001)
                    total+=len(raw)
                    if total>60000:raise ValueError('Context too large')
                    self.prepared_context.append(dict(name=path.name[:180],text=raw.decode('utf-8')))
            except (OSError,ValueError,TypeError):
                self.prepared_context=[]
                self.failed.emit(tr('Für den Server bitte UTF-8-Textdateien bis insgesamt 60 KB auswählen. Für andere Anhänge in diesem Gespräch unter „Ausführung“ „Dieses Gerät“ wählen.'))
                return False
        if self.remote_active or self.remote_key:
            self.failed.emit(tr('Den letzten Serverauftrag zuerst prüfen oder ein neues Gespräch beginnen.'))
            return False
        return True

    def send(self, text, files=None, *args, **kwargs):
        note=(kwargs.get('context_data') or {}).get('note_reference')
        if note and self.execution!='server':
            self.failed.emit(tr('Servernotizen bitte in einem Servergespräch verwenden. Dazu unter „Ausführung“ „Lumen Server · Textgespräch“ wählen.'));return False
        if self.session.startswith(PREFIX) and self.execution != 'server':
            # Recovery snapshots may set session directly. Never pass a server
            # identity to the local OpenCode process or silently change provider.
            self.failed.emit(tr('Das Servergespräch bitte im Serververlauf erneut öffnen.'))
            return False
        if self.execution != 'server':
            return super().send(text, files, *args, **kwargs)
        if self.busy or not text.strip() or not self.preflight(files or kwargs.get('screen_image')):
            return False
        if len(text) > 20000 or kwargs.get('proposal') or kwargs.get('project_task'):
            self.failed.emit(tr('Dieser Auftrag wird in Servergesprächen noch nicht unterstützt. Dafür in diesem Gespräch unter „Ausführung“ „Dieses Gerät“ wählen.'))
            return False
        try:
            parent = self.identity() if self.session else None
        except ValueError:
            self.failed.emit(tr('Dieses Gespräch gehört zu einer anderen Serververbindung.'))
            return False
        self.remote_key = str(uuid4())
        self.remember(self.remote_key)
        body = dict(prompt=text, parent_id=parent, idempotency_key=self.remote_key)
        if self.server_model: body['model']=self.server_model
        context = list(self.prepared_context)
        drive_refs=(kwargs.get('context_data') or {}).get('drive_references',[])
        if drive_refs:
            from drive_references import validate
            try:drive_refs=[validate(ref) for ref in drive_refs]
            except (ValueError,TypeError,KeyError):
                self.remember(self.remote_key,remove=True);self.remote_key=''
                self.failed.emit(tr('Die Drive-Auswahl ist ungültig. Bitte erneut auswählen.'));return False
        if kwargs.get('context_data'):
            encoded=json.dumps(kwargs['context_data'],ensure_ascii=False)
            if len(encoded.encode())+sum(len(item['text'].encode()) for item in context)>60000:
                self.remember(self.remote_key,remove=True);self.remote_key=''
                self.failed.emit(tr('Der ausgewählte Kontext ist zu groß.'));return False
            context.append(dict(name='Ausgewählte Eingaben.json',text=encoded))
        if len(context)+sum(ref['kind']=='drive_file' for ref in drive_refs)+bool(note)>20:
            self.remember(self.remote_key,remove=True);self.remote_key=''
            self.failed.emit(tr('Ein Servergespräch unterstützt höchstens 20 Anhänge einschließlich Auswahlbeschreibung. Bitte weniger Dateien auswählen oder in diesem Gespräch unter „Ausführung“ „Dieses Gerät“ wählen.'));return False
        receipt = UUID(self.remote_key)
        self.remote_active = True
        self.set_busy(True)
        self.statusChanged.emit(tr('Server · Auftrag wird übergeben …'))
        shown = dict(info=dict(role='user'), parts=[dict(type='text', text=text)])
        self.messages.append(shown)
        self.messagesChanged.emit(self.messages)
        # A new conversation asks the server first, within a few seconds, whether it answers at all. Nothing has been sent
        # then, so this device may answer instead. A note or a Drive file exists only on the server, and once the task
        # is posted its outcome is the server's alone.
        asks_first = parent is None and not note and not drive_refs
        self.attempt = (text, files, args, kwargs, shown) if asks_first else None
        def submit(request):
            try:
                user = request('/bridge/me', timeout=PROBE_SECONDS) if asks_first else request('/bridge/me')
            except Exception as error:
                if not asks_first or not out_of_reach(error):
                    raise
                if isinstance(error, HTTPError):
                    error.close()
                return dict(unreachable=True)
            refs=[]
            if note:
                from topbar_context import note_attachment
                try:selected=note_attachment(note,self.server_origin,user['id'])
                except ValueError as error:return dict(local_context_error=str(error))
                try:capability=request('/bridge/context/capability',selected)
                except HTTPError as error:
                    if error.code not in (403,404,409,422):raise
                    error.close()
                    return dict(local_context_error=tr('Die Notes-Notiz wurde geändert oder ist nicht mehr für Lumen freigegeben. Bitte in Notes prüfen und erneut anhängen.'))
                if (not isinstance(capability,dict) or any(capability.get(key)!=value for key,value in selected.items())
                        or capability.get('supported') is not True):raise ValueError('Note is not available')
                if connection()[1]!=self.binding:raise ValueError('Connection changed')
                refs.append(selected)
            if drive_refs:
                from drive_references import task_attachments,ContextLimit
                try:config,refs=task_attachments(drive_refs,(kwargs.get('context_data') or {}).get('intent','open'),sum(len(item['text'].encode()) for item in context))
                except ContextLimit as exc:return dict(local_context_error=str(exc))
                if config['server']!=self.server_origin or any(ref['locator']['account']!=user['id'] for ref in drive_refs) or connection()[1]!=self.binding:
                    raise ValueError('Connection changed')
            for index,item in enumerate(context):
                file=request('/bridge/context-files/'+str(uuid5(receipt,str(index))),item)
                refs.append(dict(id=file['id'],kind='file',revision=file['version']))
            if drive_refs and connection()[1]!=self.binding:raise ValueError('Connection changed')
            answer, state = request.seated('/bridge/tasks', dict(body, attachments=refs))
            return dict(answer, seat=state)
        self.submitting = True
        self._run('submit', submit)
        return True

    def poll(self):
        if self.execution == 'local':
            return super().poll()
        if self.polling or self.submitting:
            return
        if self.remote_key:
            key = self.remote_key
            self.polling = True
            self._run('receipt', lambda request: request('/bridge/task-receipts/'+key))
        elif self.session:
            try: identity = self.identity()
            except ValueError:
                self.failed.emit(tr('Dieses Gespräch gehört zu einer anderen Serververbindung.')); return
            self.polling = True
            self._run('poll', lambda request: (request('/bridge/tasks/'+identity), request('/bridge/tasks/'+identity+'/history')))
        else:
            self.refresh_sessions()

    def permission_reply(self, request_id, allow):
        if self.execution != 'server':return super().permission_reply(request_id,allow)
        if request_id in self.permission_replies or not any(item['id']==request_id for item in self.permissions):return
        item = next((r for r in self.permissions if r['id']==request_id), None)
        if not item or item.get('readonly') or allow and item.get('incomplete'):
            return
        kind, identity, *snapshot = request_id.split(':')
        identity = str(UUID(identity))
        answer = dict(allow=bool(allow))
        if snapshot:
            if kind != 'tool' or len(snapshot) != 1 or len(snapshot[0]) != 64:
                return
            answer['fingerprint'] = snapshot[0]
        self.permission_replies.add(request_id)
        path='/bridge/tasks/'+self.identity()+'/approvals/'+kind+'/'+identity
        def decide(request):
            request.seated(path,answer)
            return request_id  # whose card the confirmation takes away
        self._run('approval_reply',decide)

    def _cancel(self):
        identity = self.identity()
        self._run('cancel', lambda request: (request('/bridge/tasks/'+identity+'/cancel', {}), request('/bridge/tasks/'+identity+'/history')))

    def stop(self):
        if self.execution == 'local':
            return super().stop()
        self.cancel_requested = True
        self.statusChanged.emit(tr('Server · Abbruch angefordert …'))
        if self.submitting:
            return
        if not self.polling and self.session and not self.remote_key:
            self._cancel()
        elif not self.polling:
            self.poll()
