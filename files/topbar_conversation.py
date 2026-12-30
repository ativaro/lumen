"""Pipe adapter for the existing native conversation controller; no second engine."""
import copy
import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QSocketNotifier, QTimer

from desktop_backend import provider_note
from lumen_i18n import tr
from tool_title import tool_title


_SOURCE = dict(note='Notiz', memory='Erinnerung', project='Projekt', file='Datei', conversation='Gespräch',
               web='Websuche ausgeführt', system='System abgefragt', mail='Mail abgefragt', suche='Suche ausgeführt')
_PROOF = dict(start='im Startkontext', auszug='als Auszug im Startkontext',
              werkzeug='über ein Werkzeug', projekt='im Projekt abgerufen')
_STATE = dict(paused='Angehalten', pause_requested='Wird angehalten', device_running='Desktop arbeitet',
              queued='Wartet', running='Lumen arbeitet', completed='Erledigt', failed='Fehlgeschlagen',
              cancelled='Abgebrochen', interrupted='Unterbrochen', waiting_device='Wartet auf Desktop',
              waiting_approval='Wartet')  # a subtask changes nothing of hers: there is no yes she could give


def source_label(item):
    words = [tr(_SOURCE.get(item.get('kind'), 'Quelle'))]
    if item.get('title'):
        words.append(tr('„{0}“', item['title']))
    if item.get('revision') is not None:
        words.extend(('·', tr('Fassung'), str(item['revision'])))
    if item.get('changed'):
        words.extend(('·', tr('inzwischen geändert')))
    proof = _PROOF.get(item.get('nachweis'))
    if proof:
        words.append(tr(proof))
    return ' '.join(words)


def source_lines(record):
    # Only the server's visible selection and receipts. An absent field is silent on older servers.
    if not isinstance(record, dict) or 'auswahl' not in record or not isinstance(record.get('verwendet'), list):
        return []
    selected = record['auswahl']
    if selected == 'geerbt':
        label = tr('Wie im Hauptauftrag')
    elif isinstance(selected, list):
        label = ' · '.join(map(source_label, selected)) if selected else tr('Nur Auftragstext')
    else:
        label = tr('Quellenangaben nicht verfügbar')
    lines = [tr('Ausgewählt') + ' · ' + label]
    if record['verwendet']:
        used = tr('Bisher belegt') if record.get('stand') == 'offen' else tr('Im Lauf verwendet')
        lines.append(used + ' · ' + ' · '.join(map(source_label, record['verwendet'])))
    if not record.get('start', record.get('stand') == 'belegt'):
        lines.append(tr('Übergabe nicht belegt'))
    return lines


def tool_step(part, background):
    state = part.get('state', {})
    status, given = state.get('status', ''), state.get('input')
    # A call sent to the background ends at once while its work goes on. `background` speaks for the whole
    # conversation, so of several such calls an ended one reads as running until the last has ended.
    if background and status == 'completed' and isinstance(given, dict) and given.get('background') is True:
        status = 'running'
    return dict(title=tool_title(part), status=status)


def part_steps(parts):
    steps = []
    for part in parts:
        note = provider_note(part)
        status = 'Wartet auf das Modell' if note and part['state'] == 'queued' else _STATE.get(part['state'], '')
        steps.append(dict(title=part['title'], status=tr(status), details=[note] * bool(note) + source_lines(part.get('quellen'))))
    return steps


class ConversationPipe(QObject):
    def __init__(self, controller, output, parent=None):
        super().__init__(parent)
        self.controller=controller; self.output=output; self.width=680
        self.language=None
        self.refresh=QTimer(self); self.refresh.setSingleShot(True); self.refresh.setInterval(60)
        self.refresh.timeout.connect(self.publish)
        self.details = QTimer(self)
        self.details.setInterval(4000)
        self.details.timeout.connect(self.refresh_steps)
        self.details.start()
        for signal in (controller.backend.partsChanged,controller.stateChanged,controller.messagesChanged,controller.requestsChanged,
                       controller.sessionsChanged,controller.themeChanged,controller.voiceChanged,
                       controller.answerChecksChanged,controller.queryChanged,controller.rich.changed,
                       controller.rich.valuesChanged,controller.rich.tablesChanged,controller.rich.stateChanged):
            signal.connect(lambda: self.refresh.start() if not self.refresh.isActive() else None)
        # A refusal gives her words back: at once, before the bar's own draft (empty since the send) overwrites them.
        controller.backend.failed.connect(lambda _: self.publish())

    def refresh_steps(self):
        b = self.controller.backend
        if b.task_parts.get(b.message_id):
            b.refresh_steps(b.message_id)
        if b.previous_task:
            b.refresh_steps(b.previous_task)

    def hidden(self):
        self.details.stop()
        self.controller.backend.clear_steps()
        self.controller.hidden()

    def snapshot(self):
        c=self.controller
        value={name:getattr(c,name) for name in ('messages','busy','status','error','session','theme','query',
                'permissions','questions','voiceActive','voiceStatus','voiceSetupRequired','execution','serverOrigin','paired','notice')}
        value['messages']=copy.deepcopy(value['messages'])
        value['note']=c.note_context
        value['title']=next((s['title'] for s in c.sessions if s['id'] and s['id']==c.session),c.text('Gespräch mit Lumen'))
        for message in value['messages']:
            for block in message.get('blocks',[]):
                if block.get('kind')=='table':block['body']=c.answer_table(block,self.width)
        r=c.rich
        value['rich']={name:getattr(r,name) for name in ('blocks','title','submitLabel','values','active','editable','canSubmit','tableRevision')}
        value['rich']['rows']={b['id']:r.table_rows(b['id']) for b in r.blocks if b['type']=='table'}
        value['steps']=[tool_step(p,c.backend.background)
                        for m in c.backend.messages for p in m.get('parts',[]) if p.get('type')=='tool']
        b = c.backend
        if b.execution == 'server' and self.details.isActive():
            value['steps'] += part_steps(b.task_parts.get(b.message_id, []))
            value['previousTask'] = b.previous_task
            value['previousSteps'] = part_steps(b.task_parts.get(b.previous_task, []))
            if b.previous_task:
                value['previousStatus'] = (tr('Wird geladen …') if b.previous_task not in b.task_parts
                                           else tr('Keine Arbeitsschritte verfügbar.'))
            earlier = {row['id'] for row in b.history_rows if row['id'] != b.message_id}
            for message in value['messages']:
                if message['key'] in earlier:
                    message['earlier'] = True
        return value

    def write(self, value):
        self.output.write(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n');self.output.flush()

    def publish(self):
        from lumen_i18n import catalog,language
        state=self.snapshot();current=language()
        if current!=self.language:
            state['labels']=catalog() if current=='en' else {};self.language=current
        self.write({'state':state})

    def dispatch(self, value):
        identity=value.get('id','') if isinstance(value,dict) else ''
        try:
            if not isinstance(value,dict) or set(value)-{'method','args','id'}:raise ValueError('Invalid conversation request')
            method=value.get('method');args=value.get('args')
            if not isinstance(method,str) or not isinstance(args,list) or not isinstance(identity,str):raise ValueError('Invalid conversation request')
            c=self.controller
            commands={'stop':((),c.stop),'voice':((),c.toggle_voice),'voice_setup':((),c.open_voice_setup),'hidden':((),self.hidden),
                'steps':((str,),c.backend.show_previous_steps),
                'permission':((str,bool),c.permission_reply),'question':((str,list),c.question_reply),
                'reject_question':((str,),c.skip_question),'open_link':((str,),c.open_link),
                'save':((bool,),c.capture_knowledge),
                'check':((str,str,bool),c.check_answer_item),
                'rich.set_value':((str,object),c.rich.set_value),'rich.filter_table':((str,str),c.rich.filter_table),
                'rich.sort_table':((str,int),c.rich.sort_table),'rich.select_row':((str,int),c.rich.select_row),
                'rich.export_table':((str,str),c.rich.export_table),
                'rich.open_file':((str,int),c.rich.open_file),'rich.submit':((),c.rich.submit)}
            if method=='submit':
                if len(args)!=2 or not isinstance(args[0],str) or not isinstance(args[1],dict):raise ValueError('Invalid prompt')
                prompt,note=args
                if not prompt.strip() or '\0' in prompt:raise ValueError('Invalid prompt')
                if c.busy:raise ValueError(c.text('Bitte den laufenden Vorgang zuerst abschließen oder abbrechen.'))
                if note:
                    from topbar_context import validate_note
                    note=validate_note(note)
                c.note_context=note;c.set_query(prompt);c.submit(True)
                if c.query.strip()==prompt.strip():raise ValueError(c.error or c.text('Die Frage konnte nicht gesendet werden.'))
            elif method=='execution':
                if len(args)!=1 or args[0] not in ('local','server'):raise ValueError('Invalid execution')
                if c.busy:raise ValueError(c.text('Bitte den laufenden Vorgang zuerst abschließen oder abbrechen.'))
                c.set_execution(args[0])
            elif method=='width':
                if len(args)!=1 or type(args[0]) not in (int,float) or not 120<=args[0]<=10000:raise ValueError('Invalid content width')
                self.width=args[0]
                reopening = not self.details.isActive()
                self.details.start()
                b = c.backend
                if hasattr(b, 'follow_pairing'): b.follow_pairing()
                if b.execution == 'server' and b.session and not b.busy:
                    if not b.message_id and not b.remote_key:
                        # Recovery keeps only text. Read the turn IDs and the current detail together.
                        c.check_server()
                    elif reopening:
                        b.clear_steps()
                        b.refresh_steps(b.message_id)
            elif method=='draft':
                if len(args)!=2 or not isinstance(args[0],str) or not isinstance(args[1],dict) or '\0' in args[0]:raise ValueError('Invalid conversation draft')
                if args[1]:
                    from topbar_context import validate_note
                    args[1]=validate_note(args[1])
                c.set_query(args[0]);c.note_context=args[1]
            elif method=='copy' and not args:
                self.write({'clipboard':c.last_answer})
            elif method=='reset' and not args:
                if c.busy:raise ValueError(c.text('Bitte den laufenden Vorgang zuerst abschließen oder abbrechen.'))
                draft,note=c.query,c.note_context
                c.reset();c.show_conversation();c.set_query(draft);c.note_context=note
            elif method=='rich.copy_table' and len(args)==1 and isinstance(args[0],str):
                self.write({'clipboard':c.rich.table_text(args[0],'\t')})
            elif method in commands:
                types,command=commands[method]
                if len(args)!=len(types) or any(t is not object and type(a) is not t for a,t in zip(args,types)):raise ValueError('Invalid conversation arguments')
                command(*args)
            else:raise ValueError('Unknown conversation action')
            self.write({'id':identity,'error':''})
        except (ValueError,TypeError,KeyError,OSError) as error:
            self.controller.show_error(str(error)[:400])
            self.write({'id':identity,'error':str(error)[:400]})
        self.publish()


def main():
    from PySide6.QtGui import QGuiApplication
    from search_controller import SearchController
    from lumen_i18n import install
    from lumen_crash import read_json,write_json
    from lumen_store import state_path
    app=QGuiApplication(['lumen-topbar-conversation']);app.setQuitOnLastWindowClosed(False);install(app)
    directory=Path(os.environ.get('LUMEN_WORKDIR') or QSettings('Lumen','Assistant').value('workdir',str(Path.home()/'Documents/work'))).expanduser()
    controller=SearchController(str(directory if directory.is_dir() else Path.home()),applications=[])
    controller.cancel_scan();controller.debounce.stop();controller.show_conversation()
    recovery=state_path()/'topbar-conversation.json'
    saved=read_json(recovery)
    if saved:
        try:
            controller.restore_recovery(saved)
            if saved.get('topbar_note'):
                from topbar_context import validate_note
                controller.note_context=validate_note(saved['topbar_note'])
        except (TypeError,ValueError,KeyError,OSError):controller.show_error(controller.text('Das gespeicherte Gespräch konnte nicht wiederhergestellt werden. Bitte in Lumen erneut öffnen.'))
    bridge=ConversationPipe(controller,sys.stdout,app)
    longest=16*1024**2  # one line of the pipe: transport only, twice what the Server takes in one request
    buffer=bytearray();fd=sys.stdin.fileno();os.set_blocking(fd,False)
    notifier=QSocketNotifier(fd,QSocketNotifier.Read,app)
    def read():
        try:data=os.read(fd,65536)
        except BlockingIOError:return
        if not data:app.quit();return
        buffer.extend(data)
        while b'\n' in buffer:
            line,_,rest=buffer.partition(b'\n');buffer[:]=rest
            if len(line)>longest:bridge.write({'id':'','error':'Invalid conversation request'});continue
            try:request=json.loads(line)
            except (ValueError,UnicodeError):bridge.write({'id':'','error':'Invalid conversation request'});continue
            if isinstance(request,dict) and request.get('method')=='close':app.quit();return
            bridge.dispatch(request)
        if len(buffer)>longest:buffer.clear();bridge.write({'id':'','error':'Invalid conversation request'})
    notifier.activated.connect(read)
    previous=None
    def save():
        nonlocal previous
        try:
            state=controller.recovery_state();state['topbar_note']=controller.note_context
            if state != previous:
                recovery.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_json(recovery, state)
                previous = copy.deepcopy(state)
        except (OSError,ValueError,TypeError):controller.show_error(controller.text('Der Gesprächsentwurf konnte nicht gespeichert werden.'))
    timer=QTimer(app);timer.setInterval(1000);timer.timeout.connect(save);timer.start()
    app.aboutToQuit.connect(save);app.aboutToQuit.connect(controller.shutdown)
    bridge.publish();app.exec()
