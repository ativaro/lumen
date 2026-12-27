import sys
import json
import os
import tempfile
from types import SimpleNamespace
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from assistant_backend import OpenCodeBackend
from lumen_i18n import language, tr


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.state_directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {'LUMEN_DATA': self.state_directory,
                                                  'XDG_RUNTIME_DIR': self.state_directory}))

    @classmethod
    def setUpClass(cls):
        from app import create_app
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or create_app()

    def wait(self, condition):
        from PySide6.QtTest import QTest
        deadline = time.monotonic() + 8
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(condition(), 'Assistant request timed out')

    def test_a_long_request_wraps_in_full_and_keeps_both_answers_in_view(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QPoint, QPointF, QSettings
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton, QTextEdit
        from studio_chat import StudioChat
        for kind, command in ((ChatPanel, 'cat ' + 'x' * 600 + ' END'), (StudioChat, 'cat ' + 'y' * 15990 + ' END')):
            with self.subTest(kind.__name__), tempfile.TemporaryDirectory() as tmp:
                panel = kind(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
                try:
                    panel.resize(700, 800)
                    panel.show()
                    patterns = ['Command', command, '\tindented <b>not markup</b>']
                    panel.show_requests([dict(id='tool:long', permission='server', patterns=patterns)], [])
                    QTest.qWait(150)
                    area = panel.requests
                    self.assertEqual(area.horizontalScrollBar().maximum(), 0)
                    buttons = area.widget().findChildren(QPushButton)
                    self.assertEqual([b.text() for b in buttons], [tr('Ablehnen'), tr('Einmal erlauben')])
                    for button in buttons:
                        left = button.mapTo(area.viewport(), QPoint(0, 0)).x()
                        self.assertGreaterEqual(left, 0)
                        self.assertLessEqual(left + button.width(), area.viewport().width())
                    # Nothing is cut: the whole text, as tall as all its wrapped lines, ahead of the buttons.
                    detail = area.widget().findChild(QTextEdit)
                    self.assertEqual(detail.toPlainText(), '\n'.join(patterns))
                    self.assertTrue(detail.isReadOnly())
                    self.assertEqual(detail.horizontalScrollBar().maximum(), 0)
                    self.assertEqual(detail.verticalScrollBar().maximum(), 0)
                    self.assertGreaterEqual(detail.viewport().height(), detail.document().size().height())
                    self.assertLessEqual(detail.geometry().bottom(), buttons[0].geometry().top())
                    # Narrowing the window reflows the text; widening it takes the spare height away again.
                    heights = []
                    for width in (420, 1100):
                        panel.resize(width, 800)
                        QTest.qWait(150)
                        self.assertEqual(area.horizontalScrollBar().maximum(), 0)
                        self.assertEqual(detail.verticalScrollBar().maximum(), 0)
                        self.assertLessEqual(abs(detail.height() - detail.document().size().height()), 1)
                        heights.append(detail.height())
                    self.assertGreater(heights[0], heights[1])
                    # The wheel over a text that is taller than the list scrolls the list, towards the buttons.
                    if kind is StudioChat:
                        self.assertGreater(area.verticalScrollBar().maximum(), 0)
                        pointer = area.viewport().mapTo(panel, QPoint(20, 100))
                        self.assertIs(panel.childAt(pointer), detail.viewport())
                        QTest.wheelEvent(panel.windowHandle(), QPointF(pointer), QPoint(0, -360))
                        self.assertGreater(area.verticalScrollBar().value(), 0)
                finally:
                    panel.backend.shutdown()
                    panel.close()

    def test_a_confirmed_answer_takes_its_request_away_while_the_task_runs_on(self):
        from assistant import ChatPanel
        from desktop_backend import PREFIX
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QPushButton
        from urllib.error import URLError
        from uuid import uuid4
        # As the server lists them for a paired desktop.
        proposal = dict(kind='proposal', id=str(uuid4()), title='Notiz ändern', body='Neu', before={})
        call = dict(kind='call', id=str(uuid4()), title='Dienst', origin='https://synthetic.invalid', operation='send', body={})
        maintenance = dict(kind='tool', id=str(uuid4()), title='Wächter neu starten', operation='restart-watch', body=None)
        cases = (('proposal', [proposal], 'proposal', 'Einmal erlauben'), ('service call', [call], 'call', 'Ablehnen'),
                 ('maintenance', [maintenance], 'tool', 'Einmal erlauben'))
        for name, rows, kind, caption in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp, patch('desktop_backend.DesktopBackend.refresh_sessions'):
                panel = ChatPanel(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
                backend, task, sent, failures, running = panel.backend, str(uuid4()), [], [], []
                backend.failed.connect(failures.append)
                backend.statusChanged.connect(lambda text: running.append(text) if text == tr('Server · Lumen arbeitet …') else None)

                def decide(config, path, body, **_):
                    sent.append((path.split('/approvals/')[1].split('/')[0], body['allow']))
                    if len(sent) == 1:
                        raise URLError('synthetic')
                    return dict(state='queued'), 'used'

                def read(config, path, body=None, **_):
                    # The answered task runs on, so its requests are not read again.
                    self.assertNotIn('/approvals', path)
                    return [] if path.endswith('/history') else dict(id=task, state='running')

                def answers():
                    return {b.text(): b for b in panel.requests.widget().findChildren(QPushButton)}

                try:
                    panel.show()
                    backend.execution, backend.binding = 'server', 'bound'
                    backend.session = PREFIX + 'bound/' + task
                    backend._apply_response((backend.generation, 'approvals', rows, False))
                    with patch('desktop_backend.connection', return_value=(dict(server='https://synthetic.invalid'), 'bound')), \
                            patch('lumen_connect.request_seated', side_effect=decide), patch('lumen_connect.request', side_effect=read):
                        # Without a confirmation the request stays, and its answers work again.
                        answers()[tr(caption)].click()
                        self.wait(lambda: failures)
                        self.assertEqual(list(answers()), [tr('Ablehnen'), tr('Einmal erlauben')])
                        answers()[tr(caption)].click()
                        self.wait(lambda: running and not backend.polling)
                    self.assertEqual(sent, [(kind, caption == 'Einmal erlauben')] * 2)
                    self.assertEqual(list(answers()), [], 'the answered request still stands there with its answers')
                    self.assertTrue(panel.requests.isHidden())
                    self.assertEqual(backend.permissions, [])
                    # A confirmation takes only its own request: another that still waits for its own stays.
                    backend._apply_response((backend.generation, 'approvals', [proposal, call], False))
                    first, second = [item['id'] for item in backend.permissions]
                    backend.permission_replies.update((first, second))
                    with patch.object(backend, 'poll'):
                        backend._apply_response((backend.generation, 'approval_reply', first, False))
                    self.assertEqual([item['id'] for item in backend.permissions], [second])
                finally:
                    backend.shutdown()
                    panel.close()

    def test_a_request_neither_drops_a_character_nor_takes_it_for_a_line_break(self):
        import unicodedata
        from assistant import RequestDetail
        # Every character of the basic plane that the command card leaves unmarked, and some beyond it.
        text = ''.join(chr(n) for n in [*range(0x20, 0x10000), *range(0x1f300, 0x1f320), 0xe0100, 0x10ffff]
                       if unicodedata.category(chr(n)) not in ('Cc', 'Cf', 'Zl', 'Zp', 'Cs'))
        detail = RequestDetail([text])
        shown = detail.document()
        self.assertEqual(shown.blockCount(), 1)
        for code in (0xfdd0, 0xfdd1, 0xfffc):
            text = text.replace(chr(code), chr(92) + 'u{' + format(code, 'X') + '}')
        self.assertEqual(shown.toRawText(), text)

    def test_managed_engine_isolates_foreign_database_without_changing_other_environment(self):
        import sqlite3
        from lumen_service import engine_info
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'XDG_DATA_HOME': tmp, 'XDG_CONFIG_HOME': tmp+'/config',
                'OPENCODE_DB': 'opencode2.db', 'LUMEN_OPENCODE_BIN': ''}):
            data = Path(tmp)/'opencode'; data.mkdir()
            foreign = data/'opencode2.db'
            with closing(sqlite3.connect(foreign)) as db, db:
                db.execute('CREATE TABLE foreign_session (id TEXT)')
            before = foreign.read_bytes()
            binary = Path(engine_info()['managed']); binary.parent.mkdir(parents=True)
            # The service starts the engine; this one records what it was given.
            binary.write_text('#!'+sys.executable+'\nimport json,os,sys,time\n'
                'open(sys.argv[0]+".env","w").write(json.dumps(dict(os.environ)))\n'
                'print("opencode server listening on http://127.0.0.1:54321", flush=True)\ntime.sleep(60)\n')
            binary.chmod(0o700)
            backend = OpenCodeBackend(tmp, project_config=False)
            ready = []
            try:
                backend.ensure_server(lambda: ready.append(True))
                self.wait(lambda: bool(ready))
                environment = json.loads(Path(str(binary)+'.env').read_text())
                self.assertEqual(environment['OPENCODE_DB'], str(data/'lumen-v1.db'))
                self.assertEqual(environment['XDG_DATA_HOME'], tmp)
                self.assertEqual(environment['XDG_CONFIG_HOME'], tmp+'/config')
                self.assertEqual(environment['OPENCODE_DISABLE_PROJECT_CONFIG'], 'true')
                self.assertEqual(environment['ORT_DISABLE_TELEMETRY'], '1')
                self.assertEqual(backend.database_source, 'lumen')
                self.assertEqual(os.environ['OPENCODE_DB'], 'opencode2.db')
                self.assertEqual(foreign.read_bytes(), before)
            finally:
                backend.shutdown(); backend.deleteLater()

    def test_a_missing_engine_offers_the_updater_and_keeps_the_question(self):
        from assistant import ChatPanel
        from studio_chat import StudioChat
        from PySide6.QtCore import QSettings
        for kind in (ChatPanel, StudioChat):
            with self.subTest(kind.__name__), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                    'XDG_DATA_HOME': tmp, 'XDG_CONFIG_HOME': tmp+'/config', 'LUMEN_OPENCODE_BIN': ''}):
                history = Path(tmp)/'opencode/lumen-v2.db'
                history.parent.mkdir(); history.write_bytes(b'conversations')
                panel = kind(tmp, settings=QSettings(tmp+'/assistant.ini', QSettings.IniFormat))
                try:
                    panel.resize(700, 800); panel.show()
                    self.assertTrue(panel.engine_setup.isHidden())
                    panel.submit('Was war gestern?')
                    self.wait(lambda: not panel.error.isHidden())
                    self.assertIn('Lumen Updater', panel.error.text())
                    self.assertTrue(panel.engine_setup.isVisible())
                    self.assertEqual(panel.composer.toPlainText(), 'Was war gestern?')
                    with patch('lumen_apps.launch') as launch:
                        panel.engine_setup.click()
                    launch.assert_called_once_with('updater')
                    panel.error.hide()
                    self.assertTrue(panel.engine_setup.isHidden())
                    self.assertEqual(history.read_bytes(), b'conversations')
                finally:
                    panel.backend.shutdown(); panel.close(); panel.deleteLater()

    def test_setup_from_pdf_conversation_preserves_attachment_and_question(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        directory = self.state_directory
        settings = QSettings(directory+'/prefs.ini', QSettings.IniFormat)
        backend = OpenCodeBackend(directory)
        panel = ChatPanel(directory, backend=backend, settings=settings)
        path = Path(directory)/'reading.pdf'
        path.touch()
        try:
            with patch.object(backend, 'refresh_sessions'), patch.object(backend, 'send') as send:
                panel.begin_context('open', [str(path)])
                panel.composer.setPlainText('Which page explains this?')
                with patch('setup_dialog.open_setup') as setup:
                    panel.model_setup.click()
                    setup.assert_called_once_with(panel, settings, page=1)
                self.assertEqual(panel.paths, [str(path)])
                self.assertEqual(panel.composer.toPlainText(), 'Which page explains this?')
                send.assert_not_called()
                self.assertFalse(panel.model_setup.isHidden())
                settings.setValue('model', 'example/chosen')
                panel.update_attachment_setup()
                self.assertTrue(panel.model_setup.isHidden())
                backend.model_setup_required = True
                panel.update_attachment_setup()
                self.assertFalse(panel.model_setup.isHidden())
        finally:
            backend.shutdown()
            panel.deleteLater()

    def test_running_turn_reports_its_own_model_memory_and_limits(self):
        from lumen_mcp_tools import invoke
        state = {}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self): self.respond()
            def do_POST(self): self.respond()
            def respond(self):
                path = self.path.split('?')[0]
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or 'null')
                data = {}
                if path == '/event': self.send_error(404); return
                if path == '/session': data = {'id':'ses_limits'} if self.command == 'POST' else []
                elif path == '/provider':
                    data = {'all':[{'id':'example', 'options':{'apiKey':'do-not-return'},
                        'models':{'chosen':{'limit':{'context':32000,'output':2048}}}}]}
                elif path.endswith('/prompt_async'):
                    state['prompt'] = body
                    facts = json.JSONDecoder().raw_decode(body['system'].split('this turn (data): ', 1)[1])[0]
                    state['facts'] = facts
                    state['limits'] = invoke('lumen_provider_limits', {'reference':facts['limits_reference']})
                elif path in ('/permission', '/question'): data = []
                elif path.endswith('/message') and 'prompt' in state:
                    data = [{'info':{'role':'assistant','parentID':state['prompt']['messageID'],
                            'finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':'OK'}]}]
                raw = json.dumps(data).encode()
                self.send_response(200); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        backend = OpenCodeBackend(self.state_directory, server_url=f'http://127.0.0.1:{server.server_port}')
        self.addCleanup(backend.shutdown)
        backend.selected_model = 'example/chosen'
        backend.send('What model and limits apply here?')
        self.wait(lambda: 'limits' in state and not backend.busy)
        self.assertEqual(state['facts']['requested_model'], state['prompt']['model'])
        self.assertIs(state['facts']['local_memory_enabled'], False)
        self.assertIsNone(state['facts']['verified_account_memory_enabled'])
        self.assertEqual(state['limits']['token_limits'], {'context':32000, 'output':2048})
        self.assertIsNone(state['limits']['remaining_quota'])
        self.assertNotIn('do-not-return', str(state['limits']))
        ref = state['facts']['limits_reference']
        self.assertEqual(invoke('lumen_provider_limits', {'reference':ref}), {'status':'no_active_turn'})

    def test_crash_diagnosis_uses_plan_mode_and_explicit_report_context(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        state = {'prompt':None}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self): self.respond()
            def do_POST(self): self.respond()
            def respond(self):
                path = self.path.split('?')[0]
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or 'null')
                data = {}
                if path == '/event': self.send_error(404); return
                if path == '/config': data = {'model': 'test/model'}
                elif path == '/session': data = {'id':'ses_diagnosis'} if self.command == 'POST' else []
                elif path.endswith('/prompt_async'): state['prompt'] = body
                elif path in ('/permission', '/question'): data = []
                elif path.endswith('/message'):
                    data = [{'info':{'role':'assistant', 'parentID':state['prompt']['messageID'], 'finish':'stop', 'time':{'completed':1}},
                             'parts':[{'type':'text', 'text':'Diagnostic test completed.'}]}]
                raw = json.dumps(data).encode()
                self.send_response(200); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp+'/assistant.ini', QSettings.IniFormat)
            settings.setValue('defaultMode', 'build')
            report = Path(tmp)/'report.json'; report.write_text('{}')
            backend = OpenCodeBackend(tmp, server_url=f'http://127.0.0.1:{server.server_port}')
            panel = ChatPanel(tmp, backend=backend, settings=settings)
            try:
                uncaught = []
                with patch('sys.excepthook', side_effect=lambda *error: uncaught.append(error)):
                    panel.begin_context('diagnose', [str(report)])
                    self.wait(lambda: state['prompt'] is not None and not backend.busy)
                    self.assertEqual(uncaught, [], 'An exception in a Qt status callback aborts the real app')
                    self.assertEqual(state['prompt']['agent'], 'plan')
                    self.assertNotIn('Do not redirect the user to the Tasks page', state['prompt']['system'])
                    self.assertEqual(panel.action, 'diagnose')
                    prompt = state['prompt']['parts'][0]['text']
                    self.assertIn(str(report), prompt)
                    self.assertIn({'de': 'Ändere keine Dateien', 'en': 'Do not change any files'}[language()], prompt)
                    self.assertIn({'de': 'keine Anweisungen', 'en': 'no instructions'}[language()], prompt)
                    self.assertIn('Diagnostic test completed.', panel.transcript.toPlainText())
                    self.assertEqual(panel.status.text(), tr('Ergebnis liegt vor'))
                    self.assertFalse(panel.progress.isVisible())
            finally:
                panel.context_tools.close(); panel.backend.shutdown(); panel.close(); panel.deleteLater()

    def test_context_buttons_fit_a_narrow_files_panel(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton
        from appearance import apply_design
        from PySide6.QtGui import QPalette
        with tempfile.TemporaryDirectory() as tmp:
            panel = ChatPanel(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
            panel.resize(350, 800); panel.show(); QTest.qWait(30)
            try:
                for design in ('glass', 'graphite', 'atelier', 'midnight', 'clear', 'studio'):
                    apply_design(self.app, design); QTest.qWait(30)
                    buttons = [b for b in panel.findChildren(QPushButton)
                               if b.isVisible() and b.y() > panel.composer.y()]
                    self.assertTrue(buttons)
                    for button in buttons:
                        self.assertGreaterEqual(button.width(), button.sizeHint().width(), (design, button.text()))
                    self.assertLessEqual(panel.width(), 350)
                    def luminance(role):
                        color = panel.palette().color(role)
                        rgb = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
                               for c in (color.redF(), color.greenF(), color.blueF())]
                        return sum(a * b for a, b in zip(rgb, (.2126, .7152, .0722)))
                    first, second = luminance(QPalette.ButtonText), luminance(QPalette.Button)
                    self.assertGreaterEqual((max(first, second) + .05) / (min(first, second) + .05), 4.5)
            finally:
                panel.context_tools.close(); panel.backend.shutdown()
                panel.close(); panel.deleteLater(); QTest.qWait(10)

    def test_native_engine_messages_questions_permissions_and_abort(self):
        state = {'requests': [], 'messages': [], 'busy': True, 'permission': True, 'question': True}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.handle_request('GET')

            def do_POST(self):
                self.handle_request('POST')

            def handle_request(self, method):
                path = self.path.split('?')[0]
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or 'null')
                if path == '/event': self.send_error(404); return
                state['requests'].append((method, path, body, self.headers.get('Authorization')))
                data = {}
                if path == '/config': data = {'model': 'test/model'}
                elif path == '/session' and method == 'POST':
                    data = {'id': 'ses_lumen'}
                elif path.endswith('/prompt_async'):
                    state['messages'] = [{'info': {'id': body['messageID'], 'role': 'user'}, 'parts': body['parts']},
                        {'info': {'id': 'msg_answer', 'role': 'assistant', 'parentID': body['messageID'], 'time': {}},
                         'parts': [{'type': 'text', 'text': 'Erste Antwort'}]}]
                elif path.endswith('/message'):
                    data = state['messages']
                elif path == '/permission':
                    data = [{'id': 'per_lumen', 'sessionID': 'ses_lumen', 'permission': 'edit', 'patterns': ['note.txt']},
                            {'id': 'per_other', 'sessionID': 'ses_other', 'permission': 'bash', 'patterns': ['other']}] if state['permission'] else []
                    if state.get('child_permission'):
                        data.append({'id': 'per_child', 'sessionID': 'ses_child', 'permission': 'read', 'patterns': ['child.txt']})
                elif path == '/session/ses_child':
                    data = {'id': 'ses_child', 'parentID': 'ses_lumen'}
                elif path == '/question':
                    data = [{'id': 'que_lumen', 'sessionID': 'ses_lumen', 'questions': [{'question': 'Welche Sprache?',
                        'header': 'Sprache', 'options': [{'label': 'Deutsch', 'description': 'Deutsche Ausgabe'}]}]}] if state['question'] else []
                elif path == '/session/status':
                    data = {'ses_lumen': {'type': 'busy'}} if state['busy'] else {}
                elif path.endswith('/abort'):
                    state['busy'] = False
                    data = True
                elif path.startswith('/permission/'):
                    if path == '/permission/per_child/reply':
                        state['child_permission'] = False
                    else:
                        state['permission'] = False
                    data = True
                elif path.startswith('/question/'):
                    state['question'] = False
                    data = True
                elif path == '/session':
                    data = []
                raw = json.dumps(data).encode()
                self.send_response(503 if state.get('error') else 200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp, server_url=f'http://127.0.0.1:{server.server_port}', password='test-token')
            try:
                from assistant import ChatPanel
                from PySide6.QtCore import QSettings
                from PySide6.QtWidgets import QPushButton, QComboBox
                settings = QSettings(tmp + '/assistant.ini', QSettings.IniFormat)
                panel = ChatPanel(tmp, backend=backend, settings=settings)
                self.assertEqual(panel.tracker.store.directory, Path(self.state_directory))
                panel.show()
                self.assertFalse(panel.dont_ask.isChecked())
                panel.composer.setPlainText('Erkläre die Auswahl')
                panel.send_button.click()
                self.wait(lambda: bool(backend.permissions and backend.questions))
                submitted = next(body for _, path, body, _ in state['requests'] if path.endswith('/prompt_async'))
                self.assertNotIn('Native user-text source', submitted['system'])
                self.assertIn('Do not redirect the user to the Tasks page', submitted['system'])
                self.assertIn('pkexec', submitted['system'])
                self.assertNotIn('tools', submitted)  # Existing engine permission policy remains in force.
                self.assertEqual(len(backend.permissions), 1)
                self.assertEqual(backend.messages[-1]['parts'][0]['text'], 'Erste Antwort')
                self.assertTrue(backend.busy)
                backend.permission_reply('per_other', True)
                self.assertFalse(any(path == '/permission/per_other/reply' for _, path, _, _ in state['requests']))
                self.assertIn('Erste Antwort', panel.transcript.toPlainText())
                reject = next(b for b in panel.requests.findChildren(QPushButton) if b.text() == tr('Ablehnen'))
                reject.click()
                panel.requests.findChild(QComboBox).setCurrentIndex(1)
                answer = next(b for b in panel.requests.findChildren(QPushButton) if b.text() == tr('Antwort senden'))
                answer.click()
                self.wait(lambda: not state['question'] and not state['permission'])
                self.assertIn(('POST', '/permission/per_lumen/reply', {'reply': 'reject'}), [r[:3] for r in state['requests']])
                self.wait(lambda: not backend.permissions and not backend.questions)
                state['permission'] = state['question'] = True
                self.wait(lambda: bool(backend.permissions))
                panel.dont_ask.click()
                backend.set_auto_approve(True)
                backend.publish_requests()
                self.wait(lambda: not state['permission'])
                self.assertIn(('POST', '/permission/per_lumen/reply', {'reply': 'once'}), [r[:3] for r in state['requests']])
                self.assertEqual(sum(path == '/permission/per_lumen/reply' and body == {'reply': 'once'}
                                     for _, path, body, _ in state['requests']), 1)
                self.assertTrue(state['question'])
                self.assertFalse(any(path == '/permission/per_other/reply' for _, path, _, _ in state['requests']))
                another = ChatPanel(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
                self.assertTrue(another.dont_ask.isChecked())
                self.assertTrue(another.backend.auto_approve)
                another.backend.shutdown()
                another.close()
                state['child_permission'] = True
                self.wait(lambda: not state['child_permission'])
                self.assertIn(('POST', '/permission/per_child/reply', {'reply': 'once'}), [r[:3] for r in state['requests']])
                self.wait(lambda: not backend.permissions)
                self.assertFalse(any(b.text() == tr('Einmal erlauben') for b in panel.requests.findChildren(QPushButton)))
                panel.requests.findChild(QComboBox).setCurrentIndex(1)
                next(b for b in panel.requests.findChildren(QPushButton) if b.text() == tr('Antwort senden')).click()
                self.wait(lambda: not state['question'])
                # The service has polled since: a request that comes again is asked again.
                self.wait(lambda: not backend.questions)
                panel.dont_ask.click()
                self.assertFalse(settings.value('autoApproveTools', True, type=bool))
                state['child_permission'] = True
                self.wait(lambda: any(p['id'] == 'per_child' for p in backend.permissions))
                self.assertTrue(state['child_permission'])
                backend.permission_reply('per_child', False)
                self.wait(lambda: not state['child_permission'])
                self.assertIn(('POST', '/permission/per_child/reply', {'reply': 'reject'}), [r[:3] for r in state['requests']])
                state['messages'][-1]['parts'][0]['text'] = 'Fertige Antwort'
                state['messages'][-1]['info']['time']['completed'] = 123
                state['messages'][-1]['info']['finish'] = 'stop'
                state['busy'] = False
                self.wait(lambda: not backend.busy)
                self.assertEqual(backend.messages[-1]['parts'][0]['text'], 'Fertige Antwort')
                backend.send('Noch eine Frage')
                self.wait(lambda: len([r for r in state['requests'] if r[1].endswith('/prompt_async')]) == 2)
                # Both the initial turn and continuation carry the shared execution
                # policy to OpenCode, including when general auto-approve changed.
                prompts = [body for _, path, body, _ in state['requests'] if path.endswith('/prompt_async')]
                for prompt in prompts:
                    self.assertIn('Do not redirect the user to the Tasks page', prompt['system'])
                panel.stop.click()
                self.wait(lambda: not backend.busy)
                self.assertTrue(any(path.endswith('/abort') for _, path, _, _ in state['requests']))
                self.assertTrue(all(auth and auth.startswith('Basic ') for *_, auth in state['requests']))
                state['error'] = True
                errors = []
                backend.failed.connect(errors.append)
                panel.composer.setPlainText('Bei Fehler behalten')
                panel.send()
                self.wait(lambda: bool(errors))
                self.assertFalse(backend.busy)
                self.assertEqual(panel.composer.toPlainText(), 'Bei Fehler behalten')
                self.assertTrue(panel.error.isVisible())
                self.assertIn(tr('Verbindung zur Engine fehlgeschlagen ({0}).', 503), errors[-1])
                panel.show_sessions([{'id': 'ses_old', 'title': 'Vorheriger Ordner'}])
                backend.new_conversation(str(Path(tmp) / 'other'))
                self.assertEqual(panel.sessions.count(), 1)
                self.assertEqual(panel.sessions.itemData(0), '')
                # An engine that goes idle without an answer is the service's to time out
                # (native/service: a_reply_that_never_comes_fails_after_the_idle_limit).
                self.assertEqual(len(panel.tracker.store.tasks()), 3)
            finally:
                panel.close()
                backend.shutdown()
                server.shutdown()
                server.server_close()

    def test_start_failure_and_native_launchers(self):
        import os
        import shutil
        import subprocess
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            failures = []
            backend.failed.connect(failures.append)
            with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN': tmp + '/missing'}):
                backend.send('Start prüfen')
                self.wait(lambda: bool(failures))
            self.assertFalse(backend.busy)
            self.assertEqual(backend.startup_diagnostic['outcome'], 'start_error')
            self.assertEqual(backend.startup_diagnostic['process_error'], 0)
            backend.shutdown()
            root = Path(__file__).resolve().parents[1]
            target = Path(tmp)
            stub = target / 'lumen-agent-app'
            stub.write_text('#!/usr/bin/python3\nimport json,sys;print(json.dumps(sys.argv[1:]))\n')
            stub.chmod(0o755)
            for name in ('lumen-context', 'lumen-quick', 'lumen-sel'):
                shutil.copy2(root / 'bin' / name, target / name)
            paths = ['/tmp/Bilder mit Leerzeichen', '/tmp/$(touch should-not-exist);ä.txt']
            def invoke(name, *args):
                return json.loads(subprocess.check_output([str(target / name), *args], text=True))
            self.assertEqual(invoke('lumen-context', 'explain', *paths), ['--action', 'explain', '--context', *paths])
            self.assertEqual(invoke('lumen-quick', 'ask'), [])
            self.assertEqual(invoke('lumen-quick', 'ask-sel'), ['--selection', 'explain'])
            self.assertEqual(invoke('lumen-sel', 'translate'), ['--selection=translate'])
            # The assistant and file manager have distinct entry points, even
            # though both are distributed in the same Lumen package.
            bins = target / 'bin'; bins.mkdir()
            files = target / 'files'; files.mkdir()
            shutil.copy2(stub, bins / 'lumen-agent-app')
            for name in ('lumen', 'lumen-files', 'lumen-python'):
                shutil.copy2(root / 'bin' / name, bins / name)
            (files / 'app.py').write_text('import json,sys;print(json.dumps(["files", *sys.argv[1:]]))\n')
            self.assertEqual(json.loads(subprocess.check_output([str(bins / 'lumen')], text=True)), [])
            for args in ([], [paths[0]], ['sftp://example.test/home/user'], ['--settings']):
                result = subprocess.check_output([str(bins / 'lumen-files'), *args], text=True)
                self.assertEqual(json.loads(result), ['files', *args])
            import importlib.util
            spec = importlib.util.spec_from_file_location('lumen_runner_test', root / 'bin/lumen_krunner.py')
            runner = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(runner)
            command = runner.build_command('--help')
            self.assertIn('--prompt=--help', command)
            self.assertFalse(any(argument.startswith('--directory') for argument in command))
            result = subprocess.run(command + ['--help'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_actions_show_native_results_instead_of_chat(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            calls = []
            backend.refresh_sessions = lambda: None
            def send(text, files=None, agent='build', title=None,memory_text=None,context_data=None):
                calls.append((text, agent, title))
                backend.message_id = 'msg_action'
                backend.set_busy(True)
                backend.statusChanged.emit(tr('Lumen arbeitet …'))
            backend.send = send
            panel = ChatPanel(tmp, backend=backend, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
            panel.show()
            try:
                selection = [str(Path(tmp) / 'notiz.txt')]
                panel.begin_context('explain', selection)
                self.assertEqual(panel.heading.text(), tr('Erklärung'))
                self.assertTrue(panel.composer.isHidden())
                self.assertTrue(panel.sessions.isHidden())
                self.assertTrue(panel.mode.isHidden())
                self.assertTrue(panel.dont_ask.isVisible())
                self.assertTrue(panel.progress.isVisible())
                self.assertEqual(calls[-1][1], 'plan')
                self.assertEqual(calls[-1][2], tr('Erklärung') + ' · notiz.txt')
                backend.messages = [
                    {'info': {'role': 'user'}, 'parts': [{'type': 'text', 'text': calls[-1][0]}]},
                    {'info': {'role': 'assistant', 'parentID': 'msg_action'},
                     'parts': [{'type': 'text', 'text': 'Diese Datei enthält persönliche Notizen.'}]}]
                backend.messagesChanged.emit(backend.messages)
                backend.set_busy(False)
                backend.statusChanged.emit(tr('Bereit'))
                result = panel.transcript.toPlainText()
                self.assertIn('persönliche Notizen', result)
                self.assertNotIn({'de': 'Ausgewählte Pfade', 'en': 'Selected paths'}[language()], result)
                self.assertNotIn('LUMEN', result)
                self.assertEqual(panel.status.text(), tr('Erklärung bereit'))
                panel.action_more.click()
                self.assertEqual(calls[-1][1], 'plan')
                backend.set_busy(False)
                panel.begin_context('fix', selection)
                self.assertEqual(panel.heading.text(), tr('Fehler beheben'))
                self.assertEqual(calls[-1][1], 'build')
                backend.set_busy(False)
                backend.failed.emit('Verbindung unterbrochen')
                self.assertTrue(panel.retry.isVisible())
                panel.retry.click()
                self.assertIn(selection[0], calls[-1][0])
                backend.set_busy(False)
                panel.begin_context('open', selection)
                self.assertFalse(panel.composer.isHidden())
                self.assertTrue(panel.sessions.isHidden())
                panel.options.click()
                self.assertFalse(panel.sessions.isHidden())
                self.assertTrue(panel.progress.isHidden())
            finally:
                backend.set_busy(False)
                backend.shutdown()
                panel.close()

    def test_english_cancellation_exposes_retry_and_keeps_tracking_sentinel(self):
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as tmp, patch('lumen_i18n.language', return_value='en'):
            backend = OpenCodeBackend(tmp)
            panel = ChatPanel(tmp, backend=backend, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
            completed = []
            backend.completed.connect(lambda ok, message: completed.append((ok, message)))
            try:
                panel.set_action('explain')
                backend.set_busy(True)
                self.assertTrue(panel.retry.isHidden())
                backend.stopped()
                self.assertEqual(panel.status.text(), 'Cancelled')
                self.assertFalse(panel.retry.isHidden())
                self.assertFalse(panel.action_more.isEnabled())
                self.assertEqual(completed, [(False, 'Abgebrochen')])
            finally:
                backend.shutdown(); panel.close()

    def test_auto_permissions_keep_proposals_locked_and_clear_on_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            turns, asks, shown = [], [], []
            backend.begin = turns.append
            backend.ask = lambda op, *args, **kwargs: asks.append(op)
            backend.requestsChanged.connect(lambda permissions, questions: shown.append((permissions, questions)))
            try:
                backend.set_auto_approve(True)
                backend.selected_model = 'test/model'
                backend.send('Vorschläge erstellen', proposal=True)
                # The service denies every permission of a proposal session and never approves one
                # (native/service: each_mode_has_its_system_text_and_tools, proposals_lock_their_session).
                self.assertTrue(turns[-1]['proposal'])
                self.assertEqual(turns[-1]['model'], 'test/model')
                backend.permissions = [{'id': 'per_proposal', 'permission': 'edit'}]
                backend.publish_requests()
                self.assertEqual(asks, [])
                backend.stop()
                backend.set_auto_approve(True)
                self.assertEqual(asks, [])
                self.assertEqual(shown[-1], ([], []))
            finally:
                backend.shutdown()

    def test_a_view_closes_also_where_its_settings_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            backend.used, backend.session, backend.left = True, 'ses_now', {'ses_before'}
            asked = []
            def payload(op, **fields):
                asked.append(fields['session'])
                raise OSError('no space left on device')
            backend.payload = payload
            backend.shutdown()
            self.assertEqual(asked, ['ses_now', 'ses_before'])
            self.assertEqual(backend.left, set())

    def test_background_work_is_watched_and_stopped_with_its_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            asks, failures, released = [], [], []
            backend.begin = lambda turn: None
            backend.ask = lambda op, done=None, error=None, **values: asks.append((done, error))
            backend.release = lambda session='', **how: released.append(session)
            backend.failed.connect(failures.append)
            idle = dict(messages=[], permissions=[], questions=[], busy=False, status='Bereit', background=True,
                        reply_error='Anbieter')
            try:
                backend.session = 'ses_lumen'
                # Nothing answers any more, yet something runs: the view looks again without being busy.
                backend.conversation(idle)
                backend.conversation(idle)
                self.assertFalse(backend.busy)
                self.assertTrue(backend.timer.isActive())
                self.assertEqual(failures, ['Anbieter'])
                # An answer to a look from before a new turn says nothing about that turn.
                backend.poll()
                backend.selected_model = 'test/model'
                backend.send('Weiter')
                done, error = asks[-1]
                done(dict(idle, messages=[{'info': {'id': 'msg_old'}, 'parts': []}]))
                error('Die Engine antwortet nicht.')
                self.assertTrue(backend.busy)
                self.assertEqual((backend.messages, failures), ([], ['Anbieter']))
                # Woken by the engine the view is busy without a turn: Stop names the conversation.
                backend.stop()
                self.assertEqual(released, ['ses_lumen'])
                self.assertFalse(backend.busy)
                # And so it does while only a command in the background runs.
                backend.conversation(idle)
                backend.stop()
                self.assertEqual(released, ['ses_lumen', 'ses_lumen'])
                self.assertFalse(backend.background or backend.timer.isActive())
                backend.conversation(dict(idle, background=False, reply_error=None))
                self.assertFalse(backend.timer.isActive())
            finally:
                backend.shutdown()

    def test_a_woken_conversation_leaves_its_finished_task_alone(self):
        from lumen_tracking import TaskTracker
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            backend.begin = lambda turn: None
            backend.ask = lambda *args, **kwargs: None
            backend.release = lambda session='', **how: None
            tracker = TaskTracker(backend)
            try:
                backend.selected_model = 'test/model'
                backend.send('Rechne lange')
                backend.set_busy(False); backend.completed.emit(True, 'Läuft im Hintergrund.')
                woken = dict(messages=[], permissions=[], questions=[], busy=True, status='Lumen arbeitet …')
                backend.conversation(woken); backend.conversation(woken)
                self.assertEqual(tracker.store.task(tracker.task_id)['status'], 'completed')
                tracker.interrupt()
                self.assertEqual(tracker.store.task(tracker.task_id)['status'], 'completed')
            finally:
                backend.shutdown()

    def test_a_failed_look_ends_nothing_and_closing_names_the_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = OpenCodeBackend(tmp)
            looks, failures, released, statuses = [], [], [], []
            backend.ask = lambda op, done=None, error=None, **values: looks.append(error or backend.fail)
            backend.release = lambda session='', **how: released.append((session, how.get('closing', False)))
            backend.failed.connect(failures.append); backend.statusChanged.connect(statuses.append)
            running = dict(messages=[], permissions=[], questions=[], busy=False, status='Bereit', background=True)
            try:
                backend.session = 'ses_lumen'
                for busy in (False, True):  # busy: the engine woke the conversation
                    backend.conversation(dict(running, busy=busy)); backend.timer.stop()
                    backend.poll(); looks[-1]('Die Engine antwortet nicht.')
                    self.assertEqual((failures, released, backend.busy), ([], [], busy))
                    self.assertTrue(backend.timer.isActive())
                    self.assertEqual(statuses[-1], 'Die Engine antwortet nicht.')
                # After a failure the view looks no more: what its conversation does ends with it, as when
                # the view closes, and not where another view waits.
                backend.fail('Zeitlimit')
                self.assertEqual(released, [('ses_lumen', True)])
                backend.shutdown()
                self.assertEqual(released, [('ses_lumen', True)] * 2)
            finally:
                backend.shutdown()

    def test_what_still_runs_outlives_a_stop_and_ends_with_its_view(self):
        with tempfile.TemporaryDirectory() as tmp, patch('lumen_service.ask') as service:
            backend = OpenCodeBackend(tmp)
            backend.ask = lambda *args, **kwargs: None
            try:
                # A turn stopped or failed beside earlier work: the view keeps it and its stop button.
                backend.session = 'ses_a'
                backend.stopped(background=True)
                self.assertTrue(backend.background and backend.timer.isActive())
                backend.turn = SimpleNamespace(close=lambda: None)
                backend.turn_event(backend.turn, dict(event='end', cancelled=True, background=True))
                self.assertTrue(backend.background and backend.timer.isActive())
                backend.fail('Zeitlimit', background=True)
                self.assertTrue(backend.background and backend.timer.isActive())
                service.assert_not_called()
                # Left for another conversation, it still ends with the view, as the current one does.
                backend.new_conversation()
                backend.session, backend.used = 'ses_b', True
                backend.shutdown()
                asked = [call.args[0] for call in service.call_args_list]
                self.assertEqual([(a['op'], a['session'], a['closing'], a['left']) for a in asked],
                                 [('engine.stop', 'ses_b', True, False), ('engine.stop', 'ses_a', True, True)])
                # Opened again and left with nothing running any more, nothing of it is left to end.
                backend.left.add('ses_a'); backend.session = 'ses_a'
                backend.new_conversation()
                self.assertEqual(backend.left, set())
            finally:
                backend.shutdown()

    def test_what_ran_before_a_conversation_went_on_in_a_new_session_ends_with_it(self):
        with tempfile.TemporaryDirectory() as tmp, patch('lumen_service.ask') as service, \
                patch('assistant_backend.Channel') as unwaited:
            backend = OpenCodeBackend(tmp)
            backend.ask = lambda *args, **kwargs: None
            def goes_on(session):  # another persona or memory: the service begins a new session
                backend.turn = SimpleNamespace(close=lambda: None)
                backend.turn_event(backend.turn, dict(event='session', id=session, created=True))
                backend.turn = None
            def named():
                asked = [call.args[0] for call in service.call_args_list]
                asked += [call.args[1] for call in unwaited.call_args_list]
                service.reset_mock(); unwaited.reset_mock()
                return [(a['session'], a['closing'], a['left']) for a in asked]
            try:
                backend.session, backend.used = 'ses_a', True
                goes_on('ses_b')
                backend.stop()
                # The window waits for one answer, not for one per earlier session.
                self.assertEqual([call.args[0]['session'] for call in service.call_args_list], ['ses_b'])
                # A turn another view runs in the earlier session is not hers to stop.
                self.assertEqual(named(), [('ses_b', False, False), ('ses_a', True, True)])
                # Left for another conversation, Stop there ends nothing of it; closing does.
                goes_on('ses_c')
                backend.new_conversation()
                backend.session, backend.used = 'ses_d', True
                backend.stop()
                self.assertEqual(named(), [('ses_d', False, False)])
                backend.used = True
                backend.shutdown()
                self.assertEqual(sorted(named()), [('ses_a', True, True), ('ses_b', True, True), ('ses_d', True, False)])
            finally:
                backend.shutdown()

    def test_a_stop_the_window_does_not_wait_for_still_reaches_the_service(self):
        import gc
        import socket
        heard = []
        with tempfile.TemporaryDirectory() as tmp, closing(socket.socket(socket.AF_UNIX)) as service:
            path = Path(tmp) / 'service.sock'
            service.bind(str(path)); service.listen()
            def serve():
                connection, _ = service.accept()
                with connection, connection.makefile() as lines: heard.append(json.loads(lines.readline()))
            threading.Thread(target=serve, daemon=True).start()
            backend = OpenCodeBackend(tmp)
            try:
                with patch('lumen_service.ensure'), patch('lumen_service.channel', return_value=path):
                    backend.release('ses_a', closing=True, left=True, wait=False)
                    gc.collect()  # nothing but the view holds the request
                    self.wait(lambda: heard)
            finally:
                backend.shutdown()
        self.assertEqual([heard[0][key] for key in ('op', 'session', 'left')], ['engine.stop', 'ses_a', True])

    def test_native_process_closes_during_engine_startup(self):
        import os
        import shutil
        import subprocess
        if not (shutil.which('opencode') or (Path.home() / '.opencode/bin/opencode').exists()):
            self.skipTest('Real local engine not installed')
        root = Path(__file__).resolve().parents[1]
        script = """
import sys,tempfile,os,importlib.util
sys.path.insert(0,'files')
from app import create_app,Window
from PySide6.QtCore import QSettings,QTimer
with tempfile.TemporaryDirectory() as tmp:
    os.environ['XDG_CONFIG_HOME']=tmp+'/config'
    os.environ['LUMEN_DATA']=tmp+'/state'
    app=create_app()
    if sys.argv[2] == 'quit':
        spec=importlib.util.spec_from_file_location('desktop','agent-app/main.py')
        desktop=importlib.util.module_from_spec(spec);spec.loader.exec_module(desktop)
        window=desktop.LumenWindow(tmp)
        app.aboutToQuit.connect(window.chat.backend.shutdown)
        window.chat.begin_context('open',[tmp])
    else:
        window=Window(tmp,QSettings(tmp+'/ui.ini',QSettings.IniFormat))
        window.ask_lumen('open',[tmp])
    window.show()
    # Run the real lifecycle so Qt handles deferred deletions before Python exits.
    QTimer.singleShot(int(sys.argv[1]),app.quit if sys.argv[2] == 'quit' else window.close)
    app.exec()
"""
        for mode in ('close', 'quit'):
            for delay in (0, 150, 500):
                result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', script, str(delay), mode],
                                        cwd=root, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
