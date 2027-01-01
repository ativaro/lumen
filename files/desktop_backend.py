"""Explicit native server conversations over the existing paired-device bridge."""
import http.client
import threading
from datetime import date, datetime
from uuid import UUID, uuid4, uuid5
from urllib.error import HTTPError, URLError
from pathlib import Path
import os
import stat
import json

from PySide6.QtCore import QDate, QLocale, QObject, QTime, QTimer, Signal, Slot
from assistant_backend import Channel, OpenCodeBackend
from lumen_conversation_binding import connection, has_pairing, PREFIX
from lumen_i18n import language, tr
import seat_notice

# Daemon HTTP workers let a window/process close without cancelling the server job.
# The reply object stays alive until the worker finishes; Qt disconnects closed UIs.
_workers = set()


class Reply(QObject):
    result = Signal(object)
TERMINAL = {'completed', 'cancelled', 'failed', 'interrupted'}
# How long a new conversation waits for the Lumen Server before this device answers instead.
PROBE_SECONDS = 3
# A Server that answers the handover of a task with one of these is only disturbed for a moment: the task goes again.
DISTURBED = (500, 502, 503, 504)


def out_of_reach(error):
    """The Lumen Server did not take the request up: no connection, no answer in time, or a gateway with no server
    behind it. Any other answer, a refusal included, shows that it is there."""
    if isinstance(error, HTTPError):
        return error.code in (502, 503, 504)
    return isinstance(error, (URLError, TimeoutError, http.client.HTTPException))


def visible(text):
    """Marks what a card could not show, each as \\u{…}: control, direction and separator characters, and the three
    characters that a text widget draws as nothing or takes for a line break. Backslashes stay, so that the words of a
    request are shown as they come."""
    import unicodedata
    parts = []
    for ch in text:
        if unicodedata.category(ch) in ('Cc', 'Cf', 'Zl', 'Zp') or ch in '\ufdd0\ufdd1\ufffc':
            parts.append('\\' + f'u{{{ord(ch):X}}}')
            if ch == '\n':
                parts.append(ch)
        else:
            parts.append(ch)
    return ''.join(parts)


def provider_note(row):
    """What the Server says of a wait for the model (`engine_trace.provider`), as the web shows it
    (web/src/conversations.tsx, ProviderNote): when it tries again or from when the provider answers again, and the
    provider's words; where the Server marks a sentence as Lumen's own (`lumen`), that and the next attempt. A note
    without the mark, as an older Server writes it, counts as the provider's words. '' where the Server says
    nothing."""
    note = (row.get('engine_trace') or {}).get('provider')
    if not isinstance(note, dict) or note.get('state') == 'waiting' and row.get('state') in TERMINAL:
        return ''
    words, day = [], ''
    try:
        value = note.get('until')  # the Server says ISO 8601, this computer's service milliseconds
        until = (datetime.fromtimestamp(value / 1000) if isinstance(value, int)
                 else datetime.fromisoformat(str(value))).astimezone()
    except (ValueError, OverflowError, OSError):
        pass
    else:
        locale = QLocale(language())
        day = locale.toString(QTime(until.hour, until.minute), QLocale.ShortFormat)
        if until.date() != date.today():
            day = locale.toString(QDate(until.year, until.month, until.day), QLocale.ShortFormat) + ' ' + day
    if note.get('lumen'):
        words.append(visible(tr(str(note['lumen']))))
        if day and note.get('state') == 'waiting':
            words.append(tr('Nächster Versuch: {0}', day))
        return ' '.join(words)
    if note.get('state') == 'waiting':
        words.append(tr('Wartet auf das Modell. Nächster Versuch: {0}', day) if day else tr('Wartet auf das Modell'))
    elif day:
        words.append(tr('Laut Modellanbieter frühestens wieder ab {0}.', day))
    quote = visible(' '.join(str(note.get('quote') or '').split()))
    if quote:
        words.append(tr('Der Modellanbieter schreibt: „{0}“', quote if len(quote) <= 300 else quote[:299] + '…'))
    return ' '.join(words)


def still_waits(row):
    """Whether a running run sits out the model now: a note of a wait whose next attempt is still to come, or
    runs and has not answered (the Server names no time then)."""
    note = (row.get('engine_trace') or {}).get('provider')
    if not isinstance(note, dict) or note.get('state') != 'waiting':
        return False
    if not note.get('until'):
        return True
    try:
        return datetime.fromisoformat(str(note.get('until'))).astimezone() > datetime.now().astimezone()
    except (ValueError, OverflowError, OSError):
        return False


def tool_card(row):
    """What the Server asks, as its plan says it (web/src/tool-approval.tsx): the question, what it adds as lines (label and
    text), the words themselves and what her yes means. A message, a mark, an invitation and a command on her computer are
    this one card: no kind of plan is known here, and the card has to be complete before she can allow it."""
    def shown(text):
        return '\n'.join(map(visible, str(text).split('\n')))
    body = str(row.get('body') or '')
    patterns, meta = [], []
    for line in row.get('lines') if isinstance(row.get('lines'), list) else []:
        if isinstance(line, dict):
            meta.append(len(patterns))
            patterns += [shown(line.get('label') or ''), shown(line.get('text') or '')]
    field = len(patterns)
    patterns.append(shown(body))
    if row.get('note'):
        meta.append(len(patterns))
        patterns.append(shown(row['note']))
    card = dict(id='tool:' + str(row['id']), permission='server', allow=tr('Erlauben'), patterns=patterns, meta=meta,
                field=field, incomplete=not body)
    if row.get('title'):
        card['heading'] = shown(row['title'])
    # Which card she saw comes back with her answer (`renewed`: who reads along now; `repeat`), as on the web.
    echo = {key: row[key] for key in ('renewed', 'repeat') if isinstance(row.get(key), str) and row[key]}
    if echo:
        card['echo'] = echo
    return card


def message_rows(rows):
    messages = []
    for row in rows:
        identity = str(row['id'])
        # A turn Lumen started itself (`engine_trace.woken`): its text is Lumen's own order to itself, never
        # shown as her words. A mark stands there, as on the web; `summary` keeps it out of copying and saving.
        if (row.get('engine_trace') or {}).get('woken'):
            mark = tr('Automatisch fortgesetzt')
            if row.get('state') in ('failed', 'interrupted') and not row.get('result'):
                mark += '\n\n' + tr('Serverauftrag fehlgeschlagen. Details im Server öffnen.')
            messages.append(dict(info=dict(id=identity, role='assistant', summary=True),
                                 parts=[dict(type='text', text=mark)]))
        else:
            messages.append(dict(info=dict(id=identity, role='user'), parts=[dict(type='text', text=row['prompt'])]))
        if row.get('result'):
            messages.append(dict(info=dict(id=identity+'-answer', role='assistant', parentID=identity),
                                 parts=[dict(type='text', text=row['result'])]))
    return messages


class DesktopBackend(OpenCodeBackend):
    executionChanged = Signal()
    serverModelsChanged = Signal(object)
    seatChanged = Signal()
    partsChanged = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.execution = 'local'
        self.server_model = ''
        self.prepared_context = []
        self.server_origin = ''
        self.binding = ''
        self.seat = 'used'  # what the service last reported: 'used', 'missing' or 'rejected' (seat_notice.py)
        self.conversation_id = ''
        self.events = None
        self.reconnect = QTimer(self)
        self.reconnect.setSingleShot(True)
        self.reconnect.timeout.connect(self._watch)
        self.remote_active = False
        self.remote_key = ''
        self.cancel_requested = False
        self.submitting = False
        self.handover = None  # what hands the current task over, to do it again after a disturbed Server
        self.disturbed = 0  # how often in a row the Server was disturbed during this handover
        self.unreached = ''  # the out-of-reach line the views show, until the Server answers again
        self.server_sessions = []
        self.server_cursor = None
        self.history_rows = []
        self.history_more = False
        self.waits_for_part = False
        self.answered_elsewhere = False  # a wait for her permission whose request the Server lists no card of here
        self.task_parts = {}
        self.part_requests = {}
        self.previous_task = ''
        self.sessionChanged.connect(self.clear_steps)
        self.attempt = None  # what a new server conversation sends, while this device could still answer it instead
        self.fell_back = False  # this conversation runs on this device because the Lumen Server was out of reach
        self.placed = False  # the person said where this conversation runs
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
        self.placed = False
        return True

    def follow_pairing(self):
        """Connected while this window already waited (search and the bar's conversation start at login): a
        conversation that nothing has happened in, and that she placed nowhere, belongs to the Lumen Server."""
        untouched = not (self.placed or self.busy or self.session or self.messages or self.fell_back)
        if self.execution == 'local' and untouched and has_pairing() and self._pair():
            self.set_execution('server')
            self.placed = False

    def set_execution(self, target):
        if self.busy or target not in ('local', 'server'):
            return False
        if target != self.execution and target == 'server' and not self._pair():
            self.failed.emit(tr('Bitte Lumen Desktop zuerst mit einem Lumen Server verbinden.'))
            return False
        self.placed = True
        if target == self.execution:
            return True
        # Only the place changes: what this device's conversation still runs goes on.
        self.detach()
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

    def clear_steps(self):
        self.task_parts.clear()
        self.part_requests.clear()
        self.previous_task = ''
        self.partsChanged.emit()

    def show_previous_steps(self, identity):
        if identity and (identity == self.message_id or not any(r['id'] == identity for r in self.history_rows)):
            raise ValueError(tr('Dieses Gespräch gehört zu einer anderen Serververbindung.'))
        self.task_parts.pop(self.previous_task, None)
        self.part_requests.pop(self.previous_task, None)
        self.previous_task = identity
        self.partsChanged.emit()
        if identity:
            self.refresh_steps(identity)

    def refresh_steps(self, identity):
        # Re-read only the visible detail. Replaying a poll here would also replay completion and approvals.
        if self.execution != 'server' or not identity or identity in self.part_requests:
            return
        if identity == self.message_id and (self.busy or self.remote_key or self.polling):
            return
        if identity not in (self.message_id, self.previous_task):
            return
        path = '/bridge/tasks/' + str(UUID(identity))
        token = object()
        self.part_requests[identity] = token
        self._run(('parts', identity, token), lambda request: request(path))

    def _unwatch(self):
        self.reconnect.stop()
        if self.events is not None:
            self.events.close()
            self.events = None

    def detach(self):
        self._unwatch()
        super().detach()

    def _watch(self):
        """One subscription for the selected server conversation, including between turns."""
        if (not self.conversation_id or self.events or self.reconnect.isActive()
                or self.execution != 'server' or self.remote_key):
            return
        from lumen_connect import _connection
        try:
            config, binding = connection()
            if binding != self.binding:
                return
            request = dict(op='bridge.events', conversation=self.conversation_id,
                           current=self.identity(), **_connection(config))
        except (OSError, KeyError, ValueError):
            self.reconnect.start(3000)
            return

        def closed():
            self.events = None
            self.reconnect.start(3000)

        self.events = Channel(self, request, self._changed, closed)

    def _changed(self, change):
        row = change.get('task')
        if not change.get('changed') and (not row or row.get('conversation_id') != self.conversation_id):
            return
        try:
            if connection()[1] != self.binding:
                self._unwatch()
                return
        except (OSError, KeyError, ValueError):
            self._unwatch()
            self.reconnect.start(3000)
            return
        if change.get('changed'):
            self.poll()
            return
        # No reply to the old turn (including an outstanding decision or Stop) may
        # update the next one. Display it through the very same path as a local poll.
        self.generation += 1
        self.timer.stop()
        self.cancel_requested = self.remote_active = False
        self.permissions.clear()
        self.permission_replies.clear()
        self.publish_requests()
        self.session = PREFIX + self.binding + '/' + row['id']
        self.sessionChanged.emit(self.session)
        self._received((self.generation, 'poll', (row, change['history']), False))

    def _run(self, operation, function):
        generation, binding = self.generation, self.binding
        submission = (binding, self.session, self.remote_key)
        origin = self.server_origin
        def work():
            try:
                from lumen_connect import request, request_seated, server_reason
                config, current = connection()
                if current != binding:
                    raise ValueError('Connection changed')
                def call(path, body=None, timeout=None):
                    return request(config, path, body, **({'timeout': timeout} if timeout else {}))
                # Her own task and her decisions go with her own key through the service (which lends it to nothing
                # else); every other call keeps the device token. The state says what the service did.
                call.seated = lambda path, body: request_seated(config, path, body)
                result = function(call)
                if operation in ('poll', 'cancel', 'approvals') or isinstance(operation, tuple):
                    if connection()[1] != binding:
                        raise ValueError('Connection changed')
                return generation, operation, result, False
            except HTTPError as error:
                # The task route judged the request itself: it is surely not taken, and why is the Server's to say.
                rejected = operation == 'submit' and bool(submission[2]) and error.code in (400, 413, 422) and error.geturl() == origin + '/bridge/tasks'
                reason = server_reason(error) if rejected else ''
                error.close()
                if rejected:
                    reason = reason or (tr('Der Auftrag überschreitet das Serverlimit. Bitte den Text kürzen oder weniger Quellen auswählen.') if error.code == 413
                                        else tr('Der Server hat den Auftrag nicht angenommen (HTTP {0}).', error.code))
                    return generation, operation, dict(rejected_submission=submission, local_context_error=reason), False
                if operation == 'poll' and error.code in DISTURBED:
                    return generation, operation, 'retry', True
                if operation in ('submit', 'receipt') and error.code in DISTURBED:
                    return generation, operation, dict(later=submission), False
                return generation, operation, None, True
            except Exception as error:
                # Never expose bearer headers, provider responses or credentials. An answer that is too large is told
                # apart from none: the Server is there, and what was sent has arrived.
                if operation == 'poll' and isinstance(error, (OSError, http.client.HTTPException)):
                    return generation, operation, 'retry', True
                return generation, operation, getattr(error, 'too_large', None), True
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
        if isinstance(operation, tuple):
            _, identity, token = operation
            if self.part_requests.get(identity) is not token:
                return
            del self.part_requests[identity]
            if error or not isinstance(data, dict) or data.get('id') != identity:
                self.clear_steps()
                return
            parts = data.get('parts') or []
            if self.task_parts.get(identity) != parts:
                self.task_parts[identity] = parts
                self.partsChanged.emit()
            return
        if operation == 'sessions_overview':
            if error:
                self.overviewHistoryFailed.emit(tr('Serververlauf konnte nicht geladen werden.'))
                return
            operation = 'sessions'
        if operation == 'submit' and not error and isinstance(data, dict) and 'seat' in data:
            self._seated(data.pop('seat'))
        if not error and operation in ('submit', 'receipt') and isinstance(data, dict) and 'later' in data:
            if data['later'] == (self.binding, self.session, self.remote_key):
                self.submitting = self.polling = False
                if not self.cancel_requested:
                    self.statusChanged.emit(tr('Server · Vorübergehend gestört, Lumen versucht es gleich noch einmal …'))
                # Stop during the handover asks at once whether it arrived, and then waits like any other try.
                self.timer.start(0 if self.cancel_requested and operation == 'submit' else min(60000, 3000 << min(self.disturbed, 5)))
                self.disturbed += 1
            return
        if operation == 'submit':
            if not error and data.get('rejected_submission') is not None and data['rejected_submission'] != (self.binding, self.session, self.remote_key):
                return
            self.submitting = False
            if not error and data.get('unreachable'):
                self._answer_here()
                return
            if not error and data.get('local_context_error'):
                self.handover = None
                self.remember(self.remote_key,remove=True);self.remote_key='';self.remote_active=False
                self.polling=False;self.timer.stop();self.set_busy(False)
                self._watch()
                self.failed.emit(data['local_context_error'])
                self.statusChanged.emit(tr('Anfrage fehlgeschlagen') if 'rejected_submission' in data else tr('Auswahl verkleinern und erneut senden.'))
                return
        if error:
            if operation == 'poll' and data == 'retry':
                self.polling = False
                if self.cancel_requested:  # Stop still goes out; where it does not arrive either, the view is free
                    self._cancel()
                    return
                # A lost read is not a failed submission. Keep the turn and its draft.
                self.statusChanged.emit(tr('Server · Vorübergehend gestört, Lumen versucht es gleich noch einmal …'))
                self.timer.start(3000)
                return
            if operation in ('models','approvals','approval_reply'):
                if operation=='models':self.serverModelsChanged.emit([])
                elif operation=='approval_reply':
                    self.permission_replies.clear()
                    # The Server confirms only with the person's own key of this desktop.
                    self.failed.emit(tr('Erlaubnis nicht bestätigt. Sie gilt nur mit dem Schlüssel der Person; zuerst die Verbindung wiederherstellen.')
                                     if self.seat != 'used' else tr('Erlaubnis nicht bestätigt. Serverstatus erneut prüfen.'))
                return
            if operation in ('sessions', 'sessions_more'):
                self.failed.emit(tr('Serververlauf konnte nicht geladen werden.'))
                return
            self.handover = None  # reported as not sent again: nothing hands it over by itself from here on
            self.clear_steps()
            self.permissions.clear()
            self.publish_requests()
            self.polling = False
            self.timer.stop()
            self.set_busy(False)
            large = data == 'too_large'
            line = (tr('Der Lumen Server hat geantwortet, aber die Antwort ist für dieses Gerät zu groß. Das Gespräch steht im Browser.')
                    if large else tr('Server nicht erreichbar oder Zugriff nicht erlaubt. Verbindung prüfen; der Auftrag wurde nicht erneut gesendet.'))
            if not large:
                self.unreached = line
            self.failed.emit(line)
            self.statusChanged.emit(tr('Server · Antwort zu groß für dieses Gerät') if large else tr('Serverstatus unbekannt · Verbindung prüfen'))
            return
        if operation == 'approvals':
            if self.waits_for_part:
                return
            self.permissions = []
            for item in data:
                if item['kind'] == 'tool' and not item.get('operation'):
                    self.permissions.append(tool_card(item))
                else:
                    self.permissions.append(dict(id=item['kind']+':'+str(item['id']),permission='server',patterns=[item.get('title',''),item.get('origin',''),item.get('operation',''),json.dumps(item.get('before',{}),ensure_ascii=False),json.dumps(item.get('body',''),ensure_ascii=False)]))
            self.answered_elsewhere = self.remote_active and not self.permissions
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
        if self.unreached:
            self.recovered.emit(self.unreached)
            self.unreached = ''
        if operation == 'submit' or operation == 'receipt':
            self.polling = False
            # After a disturbed Server that never got the task, the same request (same key) goes to it again.
            if data is None and self.handover and self.disturbed and not self.cancel_requested:
                self.submitting = True
                self._run('submit', self.handover)
                return
            if data is None:
                self.set_busy(False)
                self.statusChanged.emit(tr('Noch keine Serverbestätigung. Verbindung erneut prüfen oder ein neues Gespräch beginnen.'))
                return
            if self.remote_key:
                self.remember(self.remote_key, remove=True)
            self.remote_key = ''
            self.handover, self.disturbed = None, 0
            self.session = PREFIX+self.binding+'/'+str(data['id'])
            self.sessionChanged.emit(self.session)
            self.polling = False
            self.poll()
            return
        self.polling = False
        row, history = data
        if self.session and self.session != PREFIX + self.binding + '/' + str(row['id']):
            self.clear_steps()
            return
        self.message_id = str(row['id'])
        if row.get('conversation_id') and self.session:
            self.conversation_id = row['conversation_id']
            self._watch()
        self.part_requests.pop(self.message_id, None)
        parts = row.get('parts') or []
        if self.task_parts.get(self.message_id) != parts:
            self.task_parts[self.message_id] = parts
            self.partsChanged.emit()
        latest = {item['id'] for item in history}
        self.history_rows = [item for item in self.history_rows if item['id'] not in latest]+history
        self.history_more = bool(self.history_rows and self.history_rows[0].get('parent_id'))
        messages = message_rows(self.history_rows)
        changed = self.messages != messages
        if changed:
            self.messages = messages
            self.messagesChanged.emit(messages)
        state = row['state']
        self.waits_for_part = state == 'waiting_approval' and row.get('waits_for_part') is True
        if state != 'waiting_approval':self.answered_elsewhere = False
        if self.waits_for_part:
            self.permissions.clear()
            self.publish_requests()
        elif state in TERMINAL or state == 'waiting_approval':
            self._run('approvals', lambda request: request('/bridge/tasks/'+str(row['id'])+'/approvals'))
        if state in TERMINAL:
            was_active = self.remote_active
            self.remote_active = False
            self.cancel_requested = False
            self.set_busy(False)
            self.timer.stop()
            # A change Lumen holds for her yes leaves its run completed; the Server counts what is held (`waiting`, when it says).
            held = row.get('waiting') if state == 'completed' else None
            self.statusChanged.emit(tr('Server · Wartet auf deine Erlaubnis ({0}) im Browser oder am Handy', held)
                                    if type(held) is int and held > 0 else
                                    tr('Server · Abgeschlossen') if state == 'completed' else tr('Server · Auftrag beendet'))
            if was_active:
                result = row.get('result', '') if state == 'completed' else (tr('Abgebrochen') if state == 'cancelled' else row.get('error') or tr('Serverauftrag fehlgeschlagen. Details im Server öffnen.'))
                if state in ('failed', 'interrupted'):
                    result = '\n'.join(filter(None, (result, provider_note(row))))
                    self.failed.emit(result)
                self.completed.emit(state == 'completed', result)
            # An event of some other task reads this conversation again; that keeps the loaded list pages.
            if was_active or changed or not self.server_sessions:
                self.refresh_sessions()
        elif self.cancel_requested and operation != 'cancel':
            self._cancel()
        else:
            self.remote_active = True
            self.set_busy(True)
            status = tr('Server · Lumen arbeitet …')
            # A queued run waits for what its note says; a running one only while the next attempt is ahead.
            if (state == 'queued' or still_waits(row)) and provider_note(row):
                status = 'Server · ' + provider_note(row)
            if state == 'waiting_approval':
                status = (tr('Server · Wartet, bis die Arbeit fertig ist') if self.waits_for_part
                          # A connected service asks her to fill something in; no card of that comes here.
                          else tr('Server · Ein verbundener Dienst fragt nach. Antworte im Browser.')
                          if row.get('waits_for_service') is True and not self.permissions
                          else tr('Server · Wartet auf deine Erlaubnis im Browser oder am Handy') if self.answered_elsewhere
                          else tr('Server · Wartet auf Erlaubnis'))
            self.statusChanged.emit(status)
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
        self._unwatch()
        self.conversation_id = ''
        self.remote_active = False
        self.remote_key = ''
        self.cancel_requested = False
        self.attempt = None
        self.handover, self.disturbed = None, 0
        self.waits_for_part = self.answered_elsewhere = False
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
            # A conversation of this device is a choice of the place while it is still being read; '' (the list's
            # "new conversation") is none.
            if (session or self.execution != 'local') and not self.set_execution('local'):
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
        before = self.execution
        self.follow_pairing()  # before anyone prepares the question for the wrong place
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
            if before != 'server':  # she attached them while the window still showed this device
                self.failed.emit(tr('Lumen ist jetzt mit deinem Lumen Server verbunden. Noch nichts gesendet: Erneutes Senden schickt die Anhänge dorthin, sonst unter „Ausführung“ „Dieses Gerät“ wählen.'))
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
        if kwargs.get('proposal') or kwargs.get('project_task'):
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
        self._unwatch()
        self.generation += 1
        self.polling = False
        self.timer.stop()
        self.clear_steps()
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
            # Only the first try may give up on the Server: a later one follows a 5xx, maybe after the task was posted.
            probe = asks_first and not self.disturbed
            try:
                user = request('/bridge/me', timeout=PROBE_SECONDS) if probe else request('/bridge/me')
            except Exception as error:
                if not probe or not out_of_reach(error):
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
            try:answer, state = request.seated('/bridge/tasks', dict(body, attachments=refs))
            except OverflowError:  # more than the service carries, so also more than the Server takes: nothing was sent
                return dict(local_context_error=tr('Der Auftrag überschreitet das Serverlimit. Bitte den Text kürzen oder weniger Quellen auswählen.'))
            return dict(answer, seat=state)
        self.submitting = True
        self.handover, self.disturbed = submit, 0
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
        if not item or allow and item.get('incomplete'):
            return
        kind, identity = request_id.split(':')
        identity = str(UUID(identity))
        answer = dict(allow=bool(allow))
        for key, value in (item.get('echo') or {}).items():
            if allow or key == 'repeat':answer[key] = value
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
