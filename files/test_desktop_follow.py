"""A conversation on a paired device, through the service and an offline HTTPS server."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import queue
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtWidgets import QApplication
from desktop_backend import DesktopBackend, PREFIX, _workers
from test_pairing_certificate import TOKEN, authority


class FollowTest(unittest.TestCase):
    def wait(self, ready):
        end = time.monotonic() + 8
        while not ready() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(ready(), self.paths[-12:])

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        authority(tmp, 'follow')
        self.root, self.other, self.card = [str(uuid4()) for _ in range(3)]
        self.rows, self.paths, self.decisions, self.streams = [], [], [], []
        self.cards = [dict(kind='proposal', id=self.card, title='A change')]
        self.turn('First', 'Pending')
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value):
                data = json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fixture.paths.append(self.path)
                if self.path.startswith('/bridge/events/stream'):
                    if fixture.no_notices:
                        self.send_error(403)
                        return
                    changes = queue.Queue()
                    fixture.streams.append(changes)
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    self.wfile.write(b'event: reset\ndata: {"reason":"initial"}\n\n')
                    while True:
                        try:
                            if not changes.get(timeout=15):
                                return
                            self.wfile.write(b'event: invalidate\ndata: {"area":"tasks","kind":"task.created"}\n\n')
                        except (queue.Empty, OSError):
                            return
                elif self.path == '/bridge/conversations':
                    self.reply(dict(items=[dict(id=fixture.other, conversation_id=fixture.other, title='Other')],
                                    next=fixture.other))
                elif self.path == '/bridge/conversations?before=' + fixture.other:
                    self.reply(dict(items=[fixture.rows[-1]], next=None))
                elif self.path.startswith('/bridge/tasks/'):
                    task = self.path.split('/')[3]
                    n = next(i for i, row in enumerate(fixture.rows) if row['id'] == task)
                    if self.path.endswith('/history'):
                        self.reply(fixture.rows[max(0, n-9):n+1])
                    elif self.path.endswith('/approvals'):
                        self.reply(fixture.cards if n == 0 else [])
                    else:
                        self.reply(fixture.rows[n])
                else:
                    self.reply(dict(items=[]))

            def do_POST(self):
                fixture.paths.append(self.path)
                fixture.decisions.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                fixture.cards.clear()
                self.reply({})

        self.no_notices = False
        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Handler))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp/'follow-leaf.pem', tmp/'follow-leaf.key')
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        cfg = dict(server='https://127.0.0.1:%d' % server.server_port, token=TOKEN, ca_file=str(tmp/'follow.pem'))
        self.pairing = self.enterContext(patch('lumen_connect.read_config', return_value=cfg))
        self.backend = DesktopBackend(str(tmp))
        self.assertTrue(self.backend.set_execution('server'))
        self.addCleanup(self.close_view)

    def close_view(self):
        self.backend.shutdown()
        for stream in self.streams:
            stream.put(False)
        self.wait(lambda: not _workers)

    def turn(self, prompt, result, **extra):
        self.rows.append(dict(id=str(uuid4()) if self.rows else self.root, title='Test',
                              conversation_id=self.root, parent_id=self.rows[-1]['id'] if self.rows else None,
                              prompt=prompt, result=result, state='completed' if result else 'running', **extra))

    def open(self):
        self.backend.select_session(PREFIX + self.backend.binding + '/' + self.root)
        self.wait(lambda: bool(self.backend.permissions))

    def test_decision_then_new_running_and_finished_turn_on_the_second_page(self):
        b = self.backend
        self.open()
        b.permission_reply('proposal:' + self.card, True)
        self.wait(lambda: self.decisions and not b.permissions)
        self.turn('Internal', '', engine_trace=dict(woken=True))
        if self.streams:
            self.streams[-1].put(True)
        self.wait(lambda: b.busy and b.message_id == self.rows[-1]['id'])
        self.rows[-1].update(state='completed', result='Continued')
        self.wait(lambda: not b.busy)
        self.assertEqual(self.decisions, [dict(allow=True)])
        self.assertEqual([m['parts'][0]['text'] for m in b.messages],
                         ['First', 'Pending', 'Automatisch fortgesetzt', 'Continued'])
        self.assertEqual(b.identity(), self.rows[-1]['id'])

    def test_restored_bar_follows_a_declined_decision_without_resending_the_draft(self):
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        from io import StringIO
        b = self.backend
        view = SearchController(b.directory, backend=b, applications=[])
        self.addCleanup(view.shutdown)
        pipe = ConversationPipe(view, StringIO())
        view.restore_recovery(dict(conversation=True, chat=dict(
            session=PREFIX + b.binding + '/' + self.root, execution='server', draft='Keep this')))
        self.wait(lambda: bool(b.permissions))
        b.permission_reply('proposal:' + self.card, False)
        self.wait(lambda: self.decisions and not b.permissions)
        self.turn('Call', 'Declined', engine_trace=dict(woken=True))
        self.wait(lambda: bool(self.streams))
        self.streams[-1].put(True)
        self.wait(lambda: b.message_id == self.rows[-1]['id'])
        self.assertEqual(self.decisions, [dict(allow=False)])
        self.assertEqual(pipe.snapshot()['messages'][-1]['text'], 'Declined')
        self.assertEqual(view.query, 'Keep this')

    def test_remote_turns_during_disconnect_and_duplicate_events(self):
        b = self.backend
        self.open()
        self.cards.clear()
        self.wait(lambda: bool(self.streams))
        self.streams[-1].put(False)
        for i in range(12):
            self.turn('Mobile %d' % i, 'Done %d' % i)
        self.wait(lambda: len(self.streams) > 1 and b.message_id == self.rows[-1]['id'])
        self.assertFalse(b.permissions)
        received = []
        b.messagesChanged.connect(received.append)
        self.streams[-1].put(True)
        self.streams[-1].put(True)
        self.wait(lambda: self.paths.count('/bridge/conversations?before=' + self.other) >= 2 and not _workers)
        self.assertEqual([r['id'] for r in b.history_rows], [r['id'] for r in self.rows])
        self.assertEqual(received, [])
        self.assertTrue(b.new_conversation())
        self.assertFalse(b.messages)

    def test_without_notices_the_server_list_still_supplies_the_latest_turn(self):
        self.no_notices = True
        self.turn('Browser', 'Done')
        b = self.backend
        b.select_session(PREFIX + b.binding + '/' + self.root)
        self.wait(lambda: b.message_id == self.rows[-1]['id'])
        self.assertEqual(b.messages[-1]['parts'][0]['text'], 'Done')

    def test_stop_releases_a_view_whose_server_no_longer_answers(self):
        b = self.backend
        b.session = PREFIX + b.binding + '/' + self.root
        b.remote_active = b.polling = True
        b.set_busy(True)
        b._received((b.generation, 'poll', 'retry', True))
        self.assertTrue(b.busy, 'without Stop a lost read is read again')
        b.polling = True
        b.stop()
        b._received((b.generation, 'poll', 'retry', True))
        # Stop goes out all the same; this Server says nothing of use to it, and the view is free.
        self.wait(lambda: not b.busy)
        self.assertEqual(self.paths.count('/bridge/tasks/' + self.root + '/cancel'), 1)
        self.assertFalse(b.timer.isActive())
        self.assertTrue(b.new_conversation())

    def test_the_out_of_reach_line_goes_once_the_server_answers_again(self):
        from PySide6.QtCore import QSettings
        from search_controller import SearchController
        from studio_chat import StudioChat
        self.cards.clear()
        b = self.backend
        chat = StudioChat(b.directory, backend=b, settings=QSettings(b.directory + '/view.ini', QSettings.IniFormat))
        self.addCleanup(chat.close)
        bar = SearchController(b.directory, backend=b, applications=[])
        self.addCleanup(bar.shutdown)
        self.rows[-1].update(state='running', result='')
        b.select_session(PREFIX + b.binding + '/' + self.root)
        self.wait(lambda: b.busy and self.streams and not _workers)
        # Stop while the Server is disturbed: it does not answer the request, and both views say so.
        b._received((b.generation, 'cancel', None, True))
        self.assertIn('Server nicht erreichbar', chat.error.text())
        self.assertFalse(chat.error.isHidden())
        self.assertIn('Server nicht erreichbar', bar.error)
        self.rows[-1].update(state='completed', result='Done')
        self.streams[-1].put(True)
        self.wait(lambda: chat.error.isHidden() and not bar.error)
        # Also an answer that only says the task never arrived: the Server answered.
        b._received((b.generation, 'cancel', None, True))
        self.assertFalse(chat.error.isHidden())
        b._received((b.generation, 'receipt', None, False))
        self.assertTrue(chat.error.isHidden())
        self.assertEqual(bar.error, '')
        # Only that line goes: another one stays although the Server answers.
        chat.show_error('Something else')
        b.poll()
        self.wait(lambda: not b.polling and not _workers)
        self.assertEqual((chat.error.isHidden(), chat.error.text()), (False, 'Something else'))

    def test_an_event_of_another_task_keeps_the_loaded_conversation_pages(self):
        self.cards.clear()
        b, sessions = self.backend, []
        b.sessionsChanged.connect(sessions.append)

        def settle():
            end = time.monotonic() + .7
            while time.monotonic() < end or _workers:
                self.app.processEvents()
                time.sleep(.01)

        b.select_session(PREFIX + b.binding + '/' + self.root)
        self.wait(lambda: b.history_rows and not b.busy and self.streams)
        settle()
        b.select_session(PREFIX + b.binding + '/more/' + self.other)
        settle()
        loaded = sessions[-1]
        self.assertEqual(len(loaded), 2, loaded)
        polls = self.paths.count('/bridge/tasks/' + self.root)
        self.streams[-1].put(True)
        self.wait(lambda: self.paths.count('/bridge/tasks/' + self.root) > polls)
        settle()
        self.assertEqual(sessions[-1], loaded)

    def test_a_list_that_is_not_there_yet_comes_with_the_next_read(self):
        """As after a restart: the restored messages are the Server's, so nothing changes and no run ends."""
        self.cards.clear()
        b, sessions = self.backend, []
        b.select_session(PREFIX + b.binding + '/' + self.root)
        self.wait(lambda: b.history_rows and not b.busy and self.streams and not _workers)
        b.server_sessions = []
        b.sessionsChanged.connect(sessions.append)
        self.streams[-1].put(True)
        self.wait(lambda: sessions)
        self.assertEqual(sessions[-1][0]['title'], 'Other')

    def test_a_restored_conversation_shows_its_name_although_the_list_was_there_before(self):
        from PySide6.QtCore import QSettings
        from studio_chat import StudioChat
        self.cards.clear()
        self.other = self.root  # the conversation stands on the first page, as "Other"
        b = self.backend
        view = StudioChat(b.directory, backend=b, settings=QSettings(b.directory + '/view.ini', QSettings.IniFormat))
        self.addCleanup(view.close)
        b.select_session(PREFIX + b.binding + '/' + self.root)
        self.wait(lambda: view.heading.text() == 'Other' and not b.busy and not _workers)
        state = view.recovery_state()
        b.new_conversation()
        view.update_title()
        self.assertNotEqual(view.heading.text(), 'Other')
        view.restore_recovery(state)
        self.wait(lambda: view.heading.text() == 'Other' and not _workers)

    def test_stop_during_a_handover_asks_at_once_and_then_waits(self):
        b = self.backend
        b.remote_key, b.cancel_requested = str(uuid4()), True
        later = dict(later=(b.binding, b.session, b.remote_key))
        b._received((b.generation, 'submit', dict(later), False))
        self.assertEqual(b.timer.interval(), 0)
        b._received((b.generation, 'receipt', dict(later), False))
        self.assertGreaterEqual(b.timer.interval(), 3000)
        b.timer.stop()
        b.remote_key = ''

    def test_a_changed_pairing_releases_the_old_stream_even_on_the_same_turn(self):
        self.open()
        self.wait(lambda: bool(self.streams) and not _workers)
        self.pairing.return_value = dict(self.pairing.return_value, token='new-pairing')
        self.streams[-1].put(True)
        self.wait(lambda: self.backend.events is None)
        self.assertFalse(self.backend.reconnect.isActive())
