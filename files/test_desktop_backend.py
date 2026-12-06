"""Native server lifecycle: uncertain submission, recovery and late cancellation."""
import os
import tempfile
import time
import unittest
from uuid import uuid4
from unittest.mock import patch
from urllib.error import HTTPError
from PySide6.QtCore import QSettings, QObject
from PySide6.QtWidgets import QApplication
from desktop_backend import DesktopBackend, PREFIX, _workers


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
        for status,path in ((503,'/bridge/tasks'),(413,'/bridge/context/capability')):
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

    def test_delivery_recovery_followup_cancel_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp}):
            cfg = {'server': 'https://synthetic.invalid', 'token': 'synthetic-token'}
            rows = {}; requests = []; uncertain = [True]; hold = [False]
            def request(config, path, body=None, **_):
                requests.append((path, body))
                if path == '/bridge/me': return {'workspace_id': 'test-workspace'}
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
                panel.paths=[];panel.composer.setPlainText('x'*20001);panel.submit(panel.composer.toPlainText())
                self.assertEqual(len(panel.composer.toPlainText()),20001)
                controller._attachments=[];controller.set_query('x'*20001);controller.submit(True)
                self.assertEqual(len(controller.query),20001)
            finally:
                controller.shutdown();window.hide();engine.deleteLater()
                panel.context_tools.close();panel.backend.shutdown();panel.close();panel.deleteLater();self.app.processEvents()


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
                if route=='/bridge/me':return dict(workspace_id=str(uuid4()))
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


class CommandCardTest(unittest.TestCase):
    def card(self, state='completed', command='cat one', stdout='', stderr='', time='10:00'):
        from desktop_backend import effect_cards
        row = dict(id=str(uuid4()), device_name='Synthetic', selection={'action': {'command': command}},
                   snapshot={'directory': '/synthetic', 'files': []})
        return effect_cards(dict(history=[dict(row, state=state, time=time)],
                  pending=[dict(row, id=str(uuid4()), fingerprint='f' * 64)],
                  outputs=[dict(id=row['id'], result=dict(stdout=stdout, stderr=stderr, truncated=False))]))

    def test_output_keeps_its_lines_while_every_other_control_and_direction_character_stays_marked(self):
        import sys
        import unicodedata
        marked = [chr(n) for n in range(sys.maxunicode + 1) if unicodedata.category(chr(n)) in ('Cc', 'Cf', 'Zl', 'Zp')]
        self.assertIn(chr(0x202e), marked)
        history, decision = self.card(command='one\ttwo\nthree', stdout='first\tcolumn\nsecond\n' + ''.join(marked),
                                      stderr='wrong\r\nliteral \\n\n')
        escaped = lambda c: chr(92) + 'u{' + format(ord(c), 'X') + '}'
        stdout, _, stderr = history['display'][-3:]
        self.assertEqual(stdout, 'first\tcolumn\nsecond\n' + ''.join(c if c in '\t\n' else escaped(c) for c in marked))
        self.assertEqual(stderr, 'wrong' + escaped('\r') + '\nliteral ' + chr(92) * 2 + 'n\n')
        # What the person approves still marks each tab and line break of the command, before and after the answer.
        command = 'one' + escaped('\t') + 'two' + escaped('\n') + '\nthree'
        self.assertIn(command, decision['display'])
        self.assertIn(command, history['display'])

    def test_every_state_of_the_card_is_german_or_english(self):
        import lumen_i18n
        # The states the server's command history can report, and one it does not know yet.
        words = dict(completed=('Ausgeführt', 'Executed'), failed=('Fehlgeschlagen', 'Failed'),
                     changed=('Die Freigabe oder die Eingabe hat sich geändert.', 'Access or the selected input has changed.'),
                     unknown=('Ausgang unklar', 'Outcome unknown'),
                     pending=('Wartet auf den Rechner', 'Waiting for the computer'), claimed=('In Arbeit', 'In progress'),
                     expired=('Abgelaufen', 'Expired'), declined=('Abgelehnt', 'Declined'),
                     later=('Ausgang unklar', 'Outcome unknown'))
        for index, language in enumerate(('de', 'en')):
            with patch.object(lumen_i18n, 'language', return_value=language):
                for state, expected in words.items():
                    with self.subTest(language=language, state=state):
                        history, decision = self.card(state)
                        self.assertEqual(history['display'][1], expected[index])
                        self.assertIn(expected[index], decision['display'])

    def test_the_card_gives_a_readable_time_and_heads_its_output_as_the_web_does(self):
        import lumen_i18n
        from PySide6.QtCore import QLocale
        self.addCleanup(QLocale.setDefault, QLocale())
        for language, locale, date, words, goes in (
                ('de', 'de_DE', '04.12.', ('Befehlsausgabe', 'Fehlerausgabe', 'Keine Ausgabe'),
                 'Du und Lumen sehen die Ausgabe; sie geht an deinen Modellanbieter.'),
                ('en', 'en_US', '12/4/', ('Command output', 'Standard error', 'No output'),
                 'You and Lumen see the output; it goes to your model provider.')):
            QLocale.setDefault(QLocale(locale))
            with self.subTest(language), patch.object(lumen_i18n, 'language', return_value=language):
                history, decision = self.card(time='2026-12-04T12:04:55.352275+00:00')
                self.assertIn(goes, decision['display'])
                shown = history['display'][0]
                self.assertIn(date, shown)
                self.assertNotIn('T', shown)
                self.assertNotIn('+00:00', shown)
                self.assertIn(shown, decision['display'])
                self.assertEqual(self.card(time='soon')[0]['display'][0], 'soon')
                self.assertEqual(self.card(stdout='out', stderr='err')[0]['display'][-4:], [words[0], 'out', words[1], 'err'])
                self.assertEqual(self.card(stdout='out')[0]['display'][-2:], [words[0], 'out'])
                self.assertEqual(self.card(stderr='err')[0]['display'][-3:], [words[0], words[1], 'err'])
                self.assertEqual(self.card()[0]['display'][-2:], [words[0], words[2]])

    def test_only_history_displays_private_output_and_only_pending_binds_a_decision(self):
        from desktop_backend import effect_cards
        action = {'command': 'cat <synthetic>\n' + chr(0x202e) + 'end' + 'x' * 500}
        row = dict(id=str(uuid4()), device_name='Synthetic', selection={'action': action},
                   snapshot={'directory': '/synthetic', 'files': [{'path': 'one', 'sha256': 'a' * 64}]})
        history, decision = effect_cards(dict(history=[dict(row, state='completed', time='10:00')],
                  pending=[dict(row, id=str(uuid4()), fingerprint='f' * 64)],
                  outputs=[dict(id=row['id'], result=dict(stdout='private-mark' + chr(0), stderr='', truncated=True))]))
        self.assertTrue(history['readonly'])
        self.assertFalse(decision['readonly'])
        self.assertIn('private-mark' + chr(92) + 'u{0}', history['display'])
        self.assertNotIn('private-mark', str(decision))
        self.assertTrue(decision['id'].endswith(':' + 'f' * 64))
        rendered = next(line for line in decision['display'] if '<synthetic>' in line)
        self.assertIn(chr(92) + 'u{202E}', rendered)
        self.assertNotIn(chr(0x202e), rendered)
        self.assertTrue(rendered.endswith('x' * 500))
