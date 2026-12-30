"""Native server lifecycle: uncertain submission, recovery and late cancellation."""
import os
import tempfile
import time
import unittest
from uuid import uuid4
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from PySide6.QtCore import QSettings, QObject
from PySide6.QtWidgets import QApplication
from desktop_backend import DesktopBackend, PREFIX, _workers, message_rows


def task_route(request):
    """The person's own task and decisions go through `request_seated` (the service sends her key with them); the fake answers them
    like the task route and says that no key was used."""
    return patch('lumen_connect.request_seated',side_effect=lambda config,path,body,**_:(request(config,path,body),'used'))


class ServerConversationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, predicate):
        until = time.monotonic()+5
        while not predicate() and time.monotonic() < until:
            self.app.processEvents(); time.sleep(.01)
        self.assertTrue(predicate())

    def test_wait_for_parts_replaces_a_stale_request_but_not_a_real_one(self):
        from test_request_cards import computer
        for lang, expected in [('de', 'Wartet, bis die Arbeit fertig ist'), ('en', 'Waiting for the work to finish')]:
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp, \
                    patch('lumen_i18n.language', return_value=lang):
                backend = DesktopBackend(tmp)
                backend.execution = 'server'
                status = []
                backend.statusChanged.connect(status.append)
                task = dict(id=str(uuid4()), state='waiting_approval', waits_for_part=True)
                try:
                    with patch.object(backend, '_run') as run:
                        def show(operation, data):
                            backend._apply_response((backend.generation, operation, data, False))
                        show('approvals', [computer()])
                        show('poll', (task, []))
                        self.assertEqual(status[-1], 'Server · ' + expected)
                        run.assert_not_called()
                        show('approvals', [computer()])
                        self.assertFalse(backend.permissions)
                        show('poll', (dict(task, waits_for_part=False), []))
                        self.assertEqual(run.call_args.args[0], 'approvals')
                        show('approvals', [computer()])
                        self.assertEqual(len(backend.permissions), 1)
                finally:
                    backend.shutdown()

    def test_a_wait_for_a_connected_service_says_so(self):
        for lang, expected in [('de', 'Ein verbundener Dienst fragt nach. Antworte im Browser.'),
                               ('en', 'A connected service is asking. Answer in the browser.')]:
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp, \
                    patch('lumen_i18n.language', return_value=lang):
                backend = DesktopBackend(tmp)
                backend.execution = 'server'
                status = []
                backend.statusChanged.connect(status.append)
                task = dict(id=str(uuid4()), state='waiting_approval', waits_for_service=True)
                try:
                    with patch.object(backend, '_run'):
                        for operation, data in [('poll', (task, [])), ('approvals', []), ('poll', (task, []))]:
                            backend._apply_response((backend.generation, operation, data, False))
                        self.assertEqual(status[-1], 'Server · ' + expected)
                finally:
                    backend.shutdown()

    def test_notes_keep_the_original_reference_and_reject_changed_access(self):
        account=str(uuid4());note_id=str(uuid4())
        note=dict(reference=dict(version=2,app='note',id=note_id,title='Workshop',
            locator=dict(server='https://synthetic.invalid',account=account)),revision=4)
        for allowed in (True,False):
            with self.subTest(allowed=allowed),tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ,LUMEN_DATA=tmp),patch('lumen_connect.read_config',return_value=dict(server='https://synthetic.invalid',token='synthetic')):
                backend=DesktopBackend(tmp);backend.settings=QSettings(tmp+'/settings.ini',QSettings.IniFormat)
                backend.execution='server';from desktop_backend import connection
                backend.binding=connection()[1];backend.server_origin='https://synthetic.invalid'
                requests=[];errors=[];backend.failed.connect(errors.append)
                def request(config,path,body=None,**_):
                    requests.append((path,body))
                    if path=='/bridge/me':return dict(id=account)
                    if path=='/bridge/context/capability':
                        if not allowed:raise HTTPError(config['server']+path,403,'Private server body',{},None)
                        return dict(body,supported=True)
                    if path.startswith('/bridge/context-files/'):return dict(id=str(uuid4()),version=1)
                    if path=='/bridge/tasks':return dict(id=str(uuid4()))
                    raise AssertionError(path)
                try:
                    with patch('lumen_connect.request',side_effect=request),task_route(request),patch.object(backend,'poll'):
                        self.assertTrue(backend.send('Zusammenfassen',context_data=dict(note_reference=note)))
                        self.wait(lambda:not _workers and not backend.submitting)
                    tasks=[body for path,body in requests if path=='/bridge/tasks']
                    if allowed:
                        self.assertEqual(tasks[0]['attachments'][0],dict(id=note_id,kind='note',revision=4,mode='reference'))
                        self.assertFalse(errors)
                    else:
                        self.assertFalse(tasks);self.assertFalse(backend.remote_key)
                        self.assertTrue(errors);self.assertNotIn('Private server body',errors[0])
                finally:backend.set_busy(False);backend.shutdown();self.wait(lambda:not _workers)

    def test_confirmed_context_rejection_clears_only_its_exact_submission(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,LUMEN_DATA=tmp),patch('lumen_connect.read_config',return_value=dict(server='https://synthetic.invalid',token='synthetic')):
            backend=DesktopBackend(tmp);backend.settings=QSettings(tmp+'/settings.ini',QSettings.IniFormat)
            backend.execution='server'
            from desktop_backend import connection
            backend.binding=connection()[1]
            backend.server_origin='https://synthetic.invalid'
            errors=[];backend.failed.connect(errors.append)
            def request(config,path,body=None,**_):
                if path=='/bridge/me':return dict(id=str(uuid4()))
                raise HTTPError(config['server']+path,413,'Do not display secret body',{},None)
            try:
                with patch('lumen_connect.request',side_effect=request),task_route(request):
                    self.assertTrue(backend.send('Two individually readable sources exceed the combined limit'))
                    self.wait(lambda:not _workers and not backend.busy)
                self.assertEqual(backend.remote_key,'');self.assertFalse(backend.remote_active)
                self.assertEqual(backend.pending(),[])
                self.assertEqual(len(errors),1);self.assertIn('Serverlimit',errors[0]);self.assertNotIn('secret',errors[0])
                old_key,new_key=str(uuid4()),str(uuid4())
                backend.remote_key=new_key;backend.remote_active=True;backend.set_busy(True);backend.remember(new_key)
                late=dict(local_context_error='Old rejection',rejected_submission=(backend.binding,backend.session,old_key))
                backend._apply_response((backend.generation,'submit',late,False))
                self.assertEqual(backend.remote_key,new_key);self.assertTrue(backend.busy)
                self.assertIn(new_key,backend.pending())
                late['rejected_submission']=(backend.binding,'another-conversation',new_key)
                backend._apply_response((backend.generation,'submit',late,False))
                self.assertEqual(backend.remote_key,new_key);self.assertTrue(backend.busy)
                late['rejected_submission']=(backend.binding,backend.session,new_key)
                backend._apply_response((backend.generation-1,'submit',late,False))
                self.assertEqual(backend.remote_key,new_key);self.assertTrue(backend.busy)
            finally:backend.set_busy(False);backend.shutdown();self.wait(lambda:not _workers)

    def test_other_http_failures_remain_uncertain(self):
        for status,path in ((409,'/bridge/tasks'),(413,'/bridge/context/capability')):
            with self.subTest(status=status,path=path),tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,LUMEN_DATA=tmp),patch('lumen_connect.read_config',return_value=dict(server='https://synthetic.invalid',token='synthetic')):
                backend=DesktopBackend(tmp);backend.settings=QSettings(tmp+'/settings.ini',QSettings.IniFormat)
                backend.execution='server'
                from desktop_backend import connection
                backend.binding=connection()[1];backend.server_origin='https://synthetic.invalid'
                def request(config,route,body=None,**_):
                    if route=='/bridge/me':return dict(id=str(uuid4()))
                    raise HTTPError(config['server']+path,status,'Not a confirmed task rejection',{},None)
                try:
                    with patch('lumen_connect.request',side_effect=request),task_route(request):
                        self.assertTrue(backend.send('Keep uncertain receipt'))
                        self.wait(lambda:not _workers and not backend.busy)
                    self.assertTrue(backend.remote_active)
                    self.assertTrue(backend.remote_key)
                    self.assertIn(backend.remote_key,backend.pending())
                finally:backend.shutdown();self.wait(lambda:not _workers)

    def test_a_disturbed_server_is_given_the_task_again_with_the_same_key(self):
        """A 5xx while the task is handed over is "later", not "failed": nothing is reported, the Server is asked whether it
        has the task, and the same request goes again. A stop while it waits sends nothing more."""
        for stopped in (False, True):
            with self.subTest(stopped=stopped), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LUMEN_DATA=tmp), \
                    patch('lumen_connect.read_config', return_value=dict(server='https://synthetic.invalid', token='synthetic')):
                backend = DesktopBackend(tmp); backend.settings = QSettings(tmp+'/settings.ini', QSettings.IniFormat)
                backend.execution = 'server'
                from desktop_backend import connection
                backend.binding = connection()[1]; backend.server_origin = 'https://synthetic.invalid'
                errors, said, posts, receipts = [], [], [], []
                backend.failed.connect(errors.append); backend.statusChanged.connect(said.append)
                down = [503, 502]; receipt_down = [500]; task = str(uuid4())
                def request(config, path, body=None, **_):
                    if path == '/bridge/me': return dict(id=str(uuid4()))
                    if path.startswith('/bridge/task-receipts/'):
                        receipts.append(path)
                        if receipt_down: raise HTTPError(config['server']+path, receipt_down.pop(), 'private', {}, None)
                        return None
                    if path == '/bridge/tasks':
                        posts.append(body)
                        if down: raise HTTPError(config['server']+path, down.pop(0), 'private', {}, None)
                        return dict(id=task)
                    if path.endswith('/history'): return []
                    if path == '/bridge/tasks/'+task: return dict(id=task, state='queued')
                    return dict(items=[])
                def answered():
                    self.wait(lambda: not _workers and not backend.submitting and not backend.polling)
                def due():  # the pause is over
                    self.assertTrue(backend.timer.isActive()); backend.timer.stop(); backend.poll(); answered()
                try:
                    with patch('lumen_connect.request', side_effect=request), task_route(request):
                        self.assertTrue(backend.send('Synthetic question')); answered()
                        self.assertTrue(backend.busy); self.assertEqual(errors, [])
                        self.assertIn('gestört', said[-1])
                        self.assertIn(backend.remote_key, backend.pending())
                        if stopped:
                            backend.stop(); answered(); due()
                            self.assertEqual(len(posts), 1); self.assertFalse(backend.busy)
                            continue
                        due()  # the receipt check is refused with 500: still later
                        self.assertEqual((len(receipts), len(posts), errors), (1, 1, []))
                        due()  # no receipt: handed over again, refused with 502
                        self.assertEqual((len(posts), errors), (2, []))
                        due()  # and taken
                        self.wait(lambda: backend.session.endswith(task))
                        self.assertEqual(len(posts), 3)
                        self.assertEqual(posts[0], posts[1]); self.assertEqual(posts[0], posts[2])
                        self.assertEqual((backend.remote_key, backend.pending(), errors), ('', [], []))
                finally:
                    backend.set_busy(False); backend.timer.stop(); backend.shutdown(); self.wait(lambda: not _workers)

    def test_a_wait_for_the_ai_provider_says_why_and_until_when(self):
        """`engine_trace.provider` of the task, as the web shows it (ProviderNote)."""
        from datetime import datetime
        today = datetime.now().astimezone().replace(hour=23, minute=59, second=0, microsecond=123456)
        note = dict(state='waiting', until=today.isoformat(), quote='Overloaded\u202e,\ntry later')
        for lang, words in [('de', ['Wartet auf das Modell. Nächster Versuch: 23:59', 'Der Modellanbieter schreibt: „Overloaded\\u{202E}, try later“']),
                            ('en', ['Waiting for the model. Next attempt: 11:59', 'The model provider writes: “Overloaded\\u{202E}, try later”'])]:
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp, patch('lumen_i18n.language', return_value=lang), \
                    patch('desktop_backend.language', return_value=lang):
                backend = DesktopBackend(tmp); backend.execution = 'server'
                said, errors = [], []
                backend.statusChanged.connect(said.append); backend.failed.connect(errors.append)
                task = dict(id=str(uuid4()), state='queued', engine_trace=dict(provider=note))
                try:
                    with patch.object(backend, '_run'):
                        backend._apply_response((backend.generation, 'poll', (task, []), False))
                        for part in words:
                            self.assertIn(part, said[-1])
                        self.assertTrue(said[-1].startswith('Server · '))
                        self.assertTrue(backend.busy)
                        backend._apply_response((backend.generation, 'poll', (dict(task, engine_trace=None), []), False))
                        self.assertNotIn('23:59', said[-1])
                        # A run that waits inside its turn says it too, as the web's note does.
                        backend._apply_response((backend.generation, 'poll', (dict(task, state='running'), []), False))
                        self.assertIn(words[0], said[-1])
                        # A note that is over (the next attempt has passed, or the run got no answer) does not stand
                        # in the way of a run that works again.
                        for old in (dict(note, until='2020-01-01T00:00:00+00:00'), dict(note, state='refused')):
                            over = dict(task, state='running', engine_trace=dict(provider=old))
                            backend._apply_response((backend.generation, 'poll', (over, []), False))
                            self.assertEqual(said[-1], 'Server · Lumen arbeitet …' if lang == 'de' else 'Server · Lumen is working …')
                        failed = dict(task, state='failed', error='Synthetic failure',
                                      engine_trace=dict(provider=dict(note, state='refused', quote='')))
                        backend._apply_response((backend.generation, 'poll', (failed, []), False))
                        self.assertIn('Synthetic failure', errors[-1])
                        self.assertIn('frühestens wieder ab 23:59' if lang == 'de' else 'possible again from 11:59', errors[-1])
                finally:
                    backend.timer.stop(); backend.shutdown()

    def test_a_sentence_the_server_marks_as_lumens_own_is_said_without_the_provider(self):
        """`engine_trace.provider.lumen` (`tool_host`, `own_model.rs`): the mark decides, not the wording."""
        import lumen_i18n
        from datetime import datetime
        from desktop_backend import provider_note
        from topbar_conversation import part_steps
        until = datetime.now().astimezone().replace(hour=23, minute=59).isoformat()
        sentences = [
            ('Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem '
             'Rechner“ nach dem Haken für das KI-Modell.', 'Your computer cannot be reached right now.'),
            ('Dieser Rechner ist nicht mehr verbunden. Wähle unter „KI und Modelle“ neu.', 'This computer is no longer connected.'),
            ('Auf deinem Rechner antwortet kein KI-Modell. Starte dort dein KI-Programm.', 'No AI model answers on your computer.'),
            ('Die Verbindung zum KI-Modell auf deinem Rechner ist abgebrochen.', 'The connection to the AI model on your computer broke off.'),
            ('Das KI-Programm auf deinem Rechner verlangt einen Schlüssel. Schalte dort die Schlüsselpflicht ab.',
             'The AI program on your computer asks for a key.'),
            ('Die Werkzeugverbindung ist beendet.', 'The tool connection has ended.'),
            ('Der Dienst ist vorübergehend nicht verfügbar.', 'The service is temporarily unavailable.')]
        for german, english in sentences:
            note = dict(state='waiting', until=until, quote=None, lumen=german)
            row = dict(state='queued', title='Teil', engine_trace=dict(provider=note))
            for lang, start, next_try, waits in [('de', german, 'Nächster Versuch: 23:59', 'Wartet auf das Modell'),
                                                 ('en', english, 'Next attempt: 11:59', 'Waiting for the model')]:
                with self.subTest(lang=lang, sentence=german), patch('lumen_i18n.language', return_value=lang), \
                        patch('desktop_backend.language', return_value=lang):
                    said = provider_note(row)
                    self.assertTrue(said.startswith(start), said)
                    self.assertIn(next_try, said)
                    self.assertNotRegex(said, 'Anbieter|provider')
                    step, = part_steps([row])
                    self.assertEqual(step['status'], waits)
                    refused = dict(row, engine_trace=dict(provider=dict(note, state='refused')))
                    self.assertTrue(provider_note(refused).startswith(start))
        # An older Server writes no mark: its note is shown as the provider's words, and nothing breaks.
        with patch('lumen_i18n.language', return_value='de'), patch('desktop_backend.language', return_value='de'):
            german = sentences[0][0]
            old = dict(state='queued', title='Teil', engine_trace=dict(provider=dict(state='waiting', until=until, quote=german)))
            self.assertIn('Der Modellanbieter schreibt: „' + german, provider_note(old))

    def test_a_wait_whose_next_attempt_runs_is_still_a_wait(self):
        """The Server names no time and no reason once the attempt runs and has not answered."""
        from desktop_backend import provider_note, still_waits
        row = dict(state='running', engine_trace=dict(provider=dict(state='waiting')))
        with patch('lumen_i18n.language', return_value='de'), patch('desktop_backend.language', return_value='de'):
            self.assertTrue(still_waits(row))
            self.assertEqual(provider_note(row), 'Wartet auf das Modell')

    def test_a_wait_of_a_run_on_this_computer_says_why_and_until_when(self):
        """The same words as for a task of the Server, from the events of the service."""
        from datetime import datetime
        until = int(datetime.now().astimezone().replace(hour=23, minute=59).timestamp() * 1000)
        with tempfile.TemporaryDirectory() as tmp, patch('lumen_i18n.language', return_value='de'), \
                patch('desktop_backend.language', return_value='de'):
            backend = DesktopBackend(tmp)
            said, errors = [], []
            backend.statusChanged.connect(said.append); backend.failed.connect(errors.append)
            try:
                channel = backend.turn = MagicMock()
                wait = dict(state='waiting', until=until, quote='Overloaded')
                backend.turn_event(channel, dict(event='status', text='Wartet auf das Modell', wait=wait))
                self.assertEqual(said[-1], 'Wartet auf das Modell. Nächster Versuch: 23:59 Der Modellanbieter schreibt: „Overloaded“')
                backend.turn_event(channel, dict(event='status', text='Lumen arbeitet …'))
                self.assertEqual(said[-1], 'Lumen arbeitet …')
                backend.turn_event(channel, dict(event='end', ok=False, provider=True, failed='Synthetic failure',
                                                 status='Antwort nicht abgeschlossen', wait=dict(wait, state='refused', quote=None)))
                self.assertEqual(errors[-1], 'Synthetic failure\nLaut Modellanbieter frühestens wieder ab 23:59.')
            finally:
                backend.turn = None; backend.timer.stop(); backend.shutdown()

    def test_a_new_conversation_on_a_paired_desktop_leaves_this_devices_work_running(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LUMEN_DATA=tmp), \
                patch('desktop_backend.has_pairing', return_value=True), patch.object(DesktopBackend, '_pair', return_value=True), \
                patch.object(DesktopBackend, '_run'), patch.object(DesktopBackend, 'refresh_sessions'), patch('lumen_service.ask') as service:
            backend = DesktopBackend(tmp)
            try:
                # The conversation ran on this device, and a command of it may still run there.
                backend.execution, backend.used, backend.session = 'local', True, 'ses_lumen'
                self.assertTrue(backend.start_conversation())
                self.assertEqual(backend.execution, 'server')
                service.assert_not_called()
            finally: backend.shutdown()

    def test_delivery_recovery_followup_cancel_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp}):
            cfg = {'server': 'https://synthetic.invalid', 'token': 'synthetic-token'}
            rows = {}; requests = []; uncertain = [True]; hold = [False]
            def request(config, path, body=None, **_):
                requests.append((path, body))
                if path == '/bridge/me': return {'id': 'test-person'}
                if path == '/bridge/conversations': return {'items': list(rows.values())[-5:]}
                if path == '/bridge/tasks':
                    identity = str(uuid4())
                    rows[identity] = dict(body, id=identity, title=body['prompt'], result='', state='queued')
                    while hold[0]: time.sleep(.01)
                    if uncertain[0]:
                        uncertain[0] = False
                        raise OSError('Response lost after commit')
                    return rows[identity]
                if path.startswith('/bridge/task-receipts/'):
                    return next((r for r in rows.values() if r['idempotency_key'] == path.rsplit('/',1)[-1]), None)
                identity = path.split('/')[3]; row = rows[identity]
                if path.endswith('/cancel'): row['state'] = 'cancelled'; return row
                if path.endswith('/history'):
                    parent = row.get('parent_id')
                    return ([rows[parent]] if parent else [])+[row]
                return row
            with patch('lumen_connect.read_config', return_value=cfg), patch('lumen_connect.request',side_effect=request),task_route(request), patch('assistant_backend.OpenCodeBackend.send') as local:
                backend = DesktopBackend(tmp); backend.settings = QSettings(tmp+'/state.ini', QSettings.IniFormat)
                errors=[]; completions=[]
                backend.failed.connect(errors.append); backend.completed.connect(lambda *args: completions.append(args))
                self.assertTrue(backend.set_execution('server')); self.wait(lambda: not _workers)
                self.assertFalse(backend.preflight(['/private/secret.txt']))
                backend.send('Synthetic question')
                self.wait(lambda: errors and not backend.busy and bool(rows) and not _workers)
                self.assertTrue(backend.remote_active)
                key = backend.remote_key
                self.assertIn(key, backend.pending())
                backend.send('Do not duplicate'); self.assertEqual(len(rows),1)
                backend.poll()
                self.wait(lambda: backend.session.startswith(PREFIX) and not backend.remote_key and backend.busy)
                identity = backend.identity(); rows[identity].update(state='completed', result='Synthetic answer')
                self.wait(lambda: not backend.busy)
                self.assertEqual(completions[-1], (True,'Synthetic answer')); self.assertEqual(backend.pending(),[])
                hold[0]=True; backend.send('Follow-up'); self.wait(lambda: len(rows)==2)
                backend.stop(); hold[0]=False; self.wait(lambda: len(completions)==2)
                child = list(rows.values())[-1]
                self.assertEqual(child['parent_id'], identity); self.assertEqual(child['state'],'cancelled')
                self.assertEqual([m['info']['role'] for m in backend.messages], ['user','assistant','user'])
                self.assertTrue(all('/private/' not in str(body) for _,body in requests if body))
                local.assert_not_called()
                backend.remember(key)
                recovered = DesktopBackend(tmp); recovered.settings = backend.settings
                recovered.set_execution('server'); recovered.select_session(PREFIX+backend.binding+'/pending/'+key)
                self.wait(lambda: recovered.session.endswith(identity) and not recovered.busy)
                self.assertEqual(recovered.messages[-1]['parts'][0]['text'],'Synthetic answer')
                recovered.shutdown();self.wait(lambda: not _workers)
                cfg['token']='replacement-token';before=len(requests);backend.poll()
                self.wait(lambda: not _workers);self.assertEqual(len(requests), before)
                backend.shutdown()

    def test_widgets_and_search_keep_attachment_drafts(self):
        from search_controller import SearchController
        from studio_chat import StudioChat
        from search_qml import create_window
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp}), patch.object(DesktopBackend, 'refresh_sessions'), patch('lumen_connect.read_config', return_value={'server':'https://test.invalid','token':'test'}):
            panel = StudioChat(tmp); controller = SearchController(tmp, applications=[])
            engine, window = create_window(self.app, controller)
            try:
                self.assertEqual(panel.backend.execution,'local')
                panel.execution.setCurrentIndex(1); panel.choose_execution()
                self.assertFalse(panel.persona.isEnabled())
                panel.backend.set_busy(True)
                with patch('assistant.QMessageBox.question', side_effect=AssertionError('Closing must not offer to cancel a remote task')):
                    self.assertTrue(panel.can_close())
                panel.backend.set_busy(False)
                panel.paths=['/private/data.txt'];panel.composer.setPlainText('Keep this draft')
                panel.submit(panel.composer.toPlainText());self.assertEqual(panel.composer.toPlainText(),'Keep this draft')
                controller.set_execution('server');controller.show_conversation()
                controller._attachments=['/private/data.txt'];controller.set_query('Keep search draft')
                controller.submit(True);self.assertEqual(controller.query,'Keep search draft')
                self.assertIsNotNone(window.findChild(QObject, 'executionChoice'))
                self.assertEqual(controller.execution,'server')
            finally:
                controller.shutdown();window.hide();engine.deleteLater()
                panel.context_tools.close();panel.backend.shutdown();panel.close();panel.deleteLater();self.app.processEvents()

    def test_a_turn_lumen_started_itself_is_never_shown_as_her_words(self):
        from search_document import message_rows as shown
        first, woken = str(uuid4()), str(uuid4())
        order = 'Lumen hat sich selbst geweckt: The person answered what you had prepared'
        history = [dict(id=first, prompt='Send the report', result='It waits for you.'),
                   dict(id=woken, parent_id=first, prompt=order, result='It reached you, not your phone.',
                        engine_trace=dict(woken=True))]
        for lang, mark in [('de', 'Automatisch fortgesetzt'), ('en', 'Continued automatically')]:
            with self.subTest(lang=lang), patch('lumen_i18n.language', return_value=lang):
                rows, answer = shown(message_rows(history))
                self.assertEqual([(row['role'], row['text']) for row in rows],
                                 [('user', 'Send the report'), ('assistant', 'It waits for you.'),
                                  ('assistant', mark), ('assistant', 'It reached you, not your phone.')])
                # Copying and saving take what Lumen answered, not the mark.
                self.assertEqual(answer, 'It reached you, not your phone.')
                self.assertEqual([row['actions'] for row in rows], [False, False, False, True])
                # A woken turn still without an answer offers no actions under its mark.
                waiting, _ = shown(message_rows([history[0], dict(history[1], result=None)]))
                self.assertEqual([row['actions'] for row in waiting], [False, True, False])
                # One that failed says so under its mark, and where she finds more.
                failed, _ = shown(message_rows([history[0], dict(history[1], result=None, state='failed')]))
                self.assertIn({'de': 'Details im Server öffnen', 'en': 'Open the server for details'}[lang], failed[-1]['text'])
                self.assertEqual([row['actions'] for row in failed], [False, True, False])


if __name__ == '__main__': unittest.main()

class NativeContextTest(unittest.TestCase):
    def test_selected_text_is_copied_without_local_paths_and_history_is_paginated(self):
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'LUMEN_DATA':tmp}),patch('lumen_connect.read_config',return_value=dict(server='https://example.invalid',token='test')):
            from pathlib import Path
            path=Path(tmp)/'Selected.md';path.write_text('# Selected\n\nOnly this content')
            backend=DesktopBackend(tmp);backend.settings=QSettings(tmp+'/settings.ini',QSettings.IniFormat)
            backend.execution='server'
            from desktop_backend import connection
            _,backend.binding=connection()
            calls=[]
            def request(route,body=None):
                calls.append((route,body))
                if route=='/bridge/me':return dict(id=str(uuid4()))
                if route.startswith('/bridge/context-files/'):return dict(id=str(uuid4()),version=1)
                return dict(id=str(uuid4()))
            try:
                def call(route,body=None,timeout=None):return request(route,body)
                call.seated=lambda path,body:(request(path,body),'used')
                with patch.object(backend,'_run',side_effect=lambda op,fn:fn(call)):
                    self.assertTrue(backend.send('Read my selected file',[(str(path),'text/markdown')]))
                self.assertNotIn(tmp,str(calls))
                self.assertEqual(calls[1][1]['text'],path.read_text())
                self.assertEqual(len(calls[-1][1]['attachments']),1)
                backend.set_busy(False)
                older=str(uuid4());newer=str(uuid4());cursor=str(uuid4())
                backend._apply_response((backend.generation,'sessions',dict(items=[dict(id=newer,title='Newest')],next=cursor),False))
                self.assertEqual(backend.server_cursor,cursor)
                backend._apply_response((backend.generation,'sessions_more',dict(items=[dict(id=older,title='Older')],next=None),False))
                self.assertEqual(len(backend.server_sessions),2)
                self.assertIsNone(backend.server_cursor)
                backend.history_rows=[dict(id=newer,parent_id=older,prompt='New',result='Answer')]
                with patch.object(backend,'refresh_sessions'):
                    backend._apply_response((backend.generation,'history_more',[dict(id=older,parent_id=None,prompt='Old',result='Old answer')],False))
                self.assertFalse(backend.history_more)
                self.assertEqual(backend.messages[0]['parts'][0]['text'],'Old')
            finally:backend.shutdown();app.processEvents()
