"""A paired desktop runs its conversations through the Lumen Server; this device answers only when the server is out of reach."""
import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from lumen_i18n import tr

SERVER = 'https://synthetic.invalid'
LINE = 'Der Lumen Server ist nicht erreichbar. Dieses Gerät antwortet.'


def fails_at_the_first_question(error):
    def route(path, body):
        if path == '/bridge/me':
            raise error
    return route


def refused(status, detail=None):
    """The task route judged the request itself. The Server says why (`detail`); a proxy in front of it sends a page."""
    body = json.dumps(dict(detail=detail)).encode() if detail else b'<html>Payload Too Large</html>'
    return HTTPError(SERVER + '/bridge/tasks', status, 'Refused', {}, io.BytesIO(body))


class Pairing:
    """A synthetic pairing (or none) for the tests of a paired desktop; mixed into a TestCase."""
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, predicate):
        until = time.monotonic() + 5
        while not predicate() and time.monotonic() < until:
            self.app.processEvents(); time.sleep(.01)
        self.assertTrue(predicate())

    def pairing(self, paired=True, route=None):
        """A synthetic pairing (or none). Nothing reaches a service or a server: `route(path, body)` answers a request or
        returns None for the usual answer, `self.local` is what this device would have been asked."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        file = folder / 'connection.json'
        if paired:
            file.write_text('{}')
        self.calls = []
        config = dict(server=SERVER, token='synthetic-token', device_id=str(uuid4()))

        def request(cfg, path, body=None, timeout=15):
            self.calls.append((path, timeout))
            answer = route(path, body) if route else None
            if answer is not None:
                return answer
            return {'/bridge/me': dict(id=str(uuid4())), '/bridge/models': dict(items=[]),
                    '/bridge/conversations': dict(items=[]), '/bridge/tasks': dict(id=str(uuid4()))}[path]

        for target, options in (('lumen_connect.CONFIG', dict(new=file)), ('lumen_connect.read_config', dict(return_value=config)),
                                ('lumen_connect.has_seat', dict(return_value=True)), ('lumen_connect.request', dict(side_effect=request)),
                                ('lumen_connect.request_seated', dict(side_effect=lambda cfg, path, body, **_: (request(cfg, path, body), 'used'))),
                                ('assistant_backend.OpenCodeBackend.refresh_sessions', {}),
                                ('assistant_backend.OpenCodeBackend.send', {})):
            patcher = patch(target, **options)
            mock = patcher.start()
            self.addCleanup(patcher.stop)
            if target.endswith('OpenCodeBackend.send'):
                self.local = mock
        patcher = patch.dict(os.environ, LUMEN_DATA=folder.as_posix())
        patcher.start()
        self.addCleanup(patcher.stop)
        return folder

    def desk(self, **options):
        from desktop_backend import DesktopBackend, _workers
        folder = self.pairing(**options)
        backend = DesktopBackend(folder.as_posix())
        backend.settings = QSettings(folder.as_posix() + '/state.ini', QSettings.IniFormat)
        self.addCleanup(lambda: (backend.set_busy(False), backend.shutdown(), self.wait(lambda: not _workers)))
        self.wait(lambda: not _workers)
        self.failures = []
        backend.failed.connect(self.failures.append)
        return backend

    def paths(self):
        return [path for path, _ in self.calls]


class ServerFirstTest(Pairing, unittest.TestCase):
    def test_a_paired_desktop_begins_every_conversation_on_the_server(self):
        backend = self.desk()
        self.assertEqual((backend.execution, backend.server_origin), ('server', SERVER))
        self.assertEqual(backend.notice(), '')
        self.assertTrue(backend.set_execution('local'))
        self.assertEqual(backend.execution, 'local')
        # What she chose holds for that conversation; the next one she begins is the server's again.
        self.assertTrue(backend.start_conversation())
        self.assertEqual(backend.execution, 'server')
        self.assertFalse(self.failures)

    def test_an_unpaired_desktop_stays_local_and_asks_for_nothing(self):
        backend = self.desk(paired=False)
        self.assertEqual(backend.execution, 'local')
        with patch('lumen_connect.read_config', side_effect=AssertionError('an unpaired desktop asks nobody')):
            self.assertTrue(backend.start_conversation())
        self.assertEqual((backend.execution, backend.notice()), ('local', ''))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.failures)
        backend.send('Hallo Lumen')
        self.local.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_a_chosen_local_conversation_never_asks_the_server(self):
        backend = self.desk()
        backend.set_execution('local')
        del self.calls[:]
        backend.send('Nur hier')
        self.local.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_out_of_reach_before_the_post_this_device_answers_and_says_so(self):
        from desktop_backend import PROBE_SECONDS, _workers
        for failure in (URLError(OSError('refused')), TimeoutError('timed out'), http.client.RemoteDisconnected('closed'),
                        HTTPError(SERVER + '/bridge/me', 503, 'Service Unavailable', {}, None)):
            with self.subTest(failure=type(failure).__name__):
                backend = self.desk(route=fails_at_the_first_question(failure))
                self.assertEqual(backend.execution, 'server')
                del self.calls[:]
                self.local.reset_mock()
                shown = []
                backend.messagesChanged.connect(lambda rows: shown.append(list(rows)))
                self.assertTrue(backend.send('Hallo Lumen'))
                self.wait(lambda: backend.fell_back and not _workers)
                self.local.assert_called_once()
                self.assertEqual(self.local.call_args.args[0], 'Hallo Lumen')
                self.assertEqual((backend.execution, backend.notice()), ('local', tr(LINE)))
                # It asked once, within a few seconds, and sent nothing: no task, no context file.
                self.assertEqual(self.calls, [('/bridge/me', PROBE_SECONDS)])
                self.assertEqual(backend.messages, [])
                # The line she had typed was shown while the server was asked, and is not shown twice when this device answers.
                self.assertEqual((len(shown[0]), shown[-1]), (1, []))
                self.assertEqual((backend.remote_key, backend.remote_active, backend.pending()), ('', False, []))
                self.assertFalse(backend.busy)
                self.assertFalse(self.failures)
                # The next conversation she begins asks the server again.
                self.assertTrue(backend.start_conversation())
                self.assertEqual((backend.execution, backend.notice()), ('server', ''))

    def test_the_line_is_the_catalogue_text_and_only_while_this_device_answers(self):
        from lumen_i18n import catalog
        self.assertIn(LINE, catalog())
        backend = self.desk()
        backend.fell_back = True
        self.assertEqual(backend.notice(), tr(LINE))
        backend.new_conversation()
        self.assertEqual(backend.notice(), '')

    def test_an_answer_too_large_for_this_device_is_not_read_as_out_of_reach(self):
        from desktop_backend import _workers
        from lumen_connect import TooLarge

        def route(path, body):
            if path == '/bridge/tasks':
                raise TooLarge('Serverantwort ist zu groß.')
        backend = self.desk(route=route)
        self.assertTrue(backend.send('Ein sehr langer Auftrag'))
        self.wait(lambda: self.failures and not _workers)
        self.assertEqual(self.failures, [tr('Der Lumen Server hat geantwortet, aber die Antwort ist für dieses Gerät zu groß. '
                                            'Das Gespräch steht im Browser.')])
        self.assertEqual(backend.execution, 'server')

    def test_an_order_too_large_to_be_handed_over_is_not_read_as_out_of_reach(self):
        from desktop_backend import _workers

        def route(path, body):
            if path == '/bridge/tasks':
                raise OverflowError('Lumen service request too large')
        backend = self.desk(route=route)
        self.assertTrue(backend.send('Ein sehr langer Auftrag'))
        self.wait(lambda: self.failures and not _workers)
        self.assertEqual(self.failures, [tr('Der Auftrag überschreitet das Serverlimit. Bitte den Text kürzen oder weniger Quellen auswählen.')])
        self.assertFalse(backend.remote_active)

    def test_a_refusal_by_the_server_is_not_out_of_reach(self):
        from desktop_backend import _workers
        for status in (401, 403, 404):
            with self.subTest(status=status):
                error = HTTPError(SERVER + '/bridge/me', status, 'Refused', {}, None)
                backend = self.desk(route=fails_at_the_first_question(error))
                self.local.reset_mock()
                self.assertTrue(backend.send('Hallo Lumen'))
                self.wait(lambda: not backend.busy and not _workers)
                self.local.assert_not_called()
                self.assertEqual((backend.execution, backend.fell_back, backend.notice()), ('server', False, ''))
                self.assertEqual(self.failures, [tr('Server nicht erreichbar oder Zugriff nicht erlaubt. Verbindung prüfen; der Auftrag wurde nicht erneut gesendet.')])
                self.assertNotIn('/bridge/tasks', self.paths())

    def test_after_the_post_nothing_falls_back_even_when_its_outcome_is_unknown(self):
        from desktop_backend import _workers

        def route(path, body):
            if path == '/bridge/tasks':
                raise URLError(OSError('Response lost after commit'))
        backend = self.desk(route=route)
        self.local.reset_mock()
        self.assertTrue(backend.send('Hallo Lumen'))
        self.wait(lambda: not backend.busy and not _workers)
        self.local.assert_not_called()
        self.assertEqual(self.paths().count('/bridge/tasks'), 1)
        self.assertEqual((backend.execution, backend.fell_back), ('server', False))
        # The receipt is kept, so that the task is neither answered twice nor lost.
        self.assertTrue(backend.remote_active)
        self.assertIn(backend.remote_key, backend.pending())
        self.assertEqual(len(self.failures), 1)

    def test_in_the_middle_of_a_conversation_nothing_switches_by_itself(self):
        from desktop_backend import PREFIX, _workers
        backend = self.desk(route=fails_at_the_first_question(URLError(OSError('refused'))))
        backend.session = PREFIX + backend.binding + '/' + str(uuid4())
        del self.calls[:]
        self.local.reset_mock()
        self.assertTrue(backend.send('Und weiter'))
        self.wait(lambda: not backend.busy and not _workers)
        self.local.assert_not_called()
        self.assertEqual((backend.execution, backend.fell_back), ('server', False))
        # The ordinary question, with the ordinary frame, and the ordinary error.
        self.assertEqual(self.calls, [('/bridge/me', 15)])
        self.assertEqual(len(self.failures), 1)

    def test_a_note_or_a_drive_file_does_not_fall_back_to_a_device_that_cannot_read_them(self):
        from desktop_backend import _workers
        account = str(uuid4())
        note = dict(reference=dict(version=2, app='note', id=str(uuid4()), title='Workshop',
                                   locator=dict(server=SERVER, account=account)), revision=4)
        backend = self.desk(route=fails_at_the_first_question(URLError(OSError('refused'))))
        self.local.reset_mock()
        self.assertTrue(backend.send('Zusammenfassen', context_data=dict(note_reference=note)))
        self.wait(lambda: not backend.busy and not _workers)
        self.local.assert_not_called()
        self.assertEqual((backend.execution, backend.fell_back), ('server', False))
        self.assertEqual(len(self.failures), 1)

    def test_what_the_server_conversation_cannot_do_yet_names_the_way_out(self):
        backend = self.desk()
        for paths in (['/private/Bild.png'], ['/private/Ordner']):
            with self.subTest(paths=paths):
                del self.failures[:]
                self.assertFalse(backend.preflight(paths))
                self.assertEqual(len(self.failures), 1)
                self.assertIn('„Ausführung“ „Dieses Gerät“', self.failures[0])
        del self.failures[:]
        self.assertFalse(backend.send('Hallo', project_task='x'))
        self.assertIn('„Ausführung“ „Dieses Gerät“', self.failures[0])
        self.assertFalse(backend.send('Hallo', screen_image=b'png'))
        self.assertIn('„Ausführung“ „Dieses Gerät“', self.failures[1])
        # A server note in a conversation that runs here is refused, and the way is the other choice.
        backend.set_execution('local')
        del self.failures[:]
        self.assertFalse(backend.send('Zusammenfassen', context_data=dict(note_reference=dict(id='x'))))
        self.assertIn('„Ausführung“ „Lumen Server · Textgespräch“', self.failures[0])
        self.local.assert_not_called()

    def test_a_long_text_goes_to_the_server_as_it_is(self):
        # How much a question may hold is the chosen model's, and the server says so.
        posted = []
        backend = self.desk(route=lambda path, body: posted.append(body) if path == '/bridge/tasks' else None)
        self.assertTrue(backend.send('x' * 300_000))
        self.wait(lambda: posted)
        self.assertEqual(posted[0]['prompt'], 'x' * 300_000)
        self.assertFalse(self.failures)

    def test_a_refused_task_gives_back_the_words_and_says_why(self):
        from desktop_backend import _workers
        from search_controller import SearchController
        from studio_chat import StudioChat
        words = ('Ein langer Text. ' * 20_000).strip()  # far beyond what any field or the desktop cut before
        page = tr('Der Auftrag überschreitet das Serverlimit. Bitte den Text kürzen oder weniger Quellen auswählen.')
        for status, detail in ((422, 'Bitte prüfe deine Eingaben.'), (400, 'Die Datei ist nicht lesbar.'), (413, None)):
            for surface in ('studio', 'search'):
                with self.subTest(status=status, surface=surface):
                    pending, posted = [refused(status, detail)], []

                    def route(path, body):
                        if path == '/bridge/tasks':
                            posted.append(body['prompt'])
                            if pending:
                                raise pending.pop()
                    folder = self.pairing(route=route)
                    if surface == 'studio':
                        view = StudioChat(folder.as_posix())
                        send = lambda text: (view.composer.setPlainText(text), view.send())
                        field, said = view.composer.toPlainText, view.error.text
                        self.addCleanup(view.backend.shutdown)
                    else:
                        view = SearchController(folder.as_posix(), applications=[])
                        view.show_conversation()
                        send = lambda text: (view.set_query(text), view.submit(True))
                        field, said = lambda: view.query, lambda: view.error
                        self.addCleanup(view.shutdown)
                    backend = view.backend
                    self.wait(lambda: not _workers)
                    send(words)
                    self.wait(lambda: posted and not backend.busy and not _workers)
                    self.assertEqual(posted, [words])
                    self.assertEqual(field(), words)
                    self.assertEqual(said(), detail or page)
                    # Surely not taken: nothing is left to check, and a shorter text goes out at once.
                    self.assertEqual((backend.remote_key, backend.remote_active, backend.pending()), ('', False, []))
                    send('Kürzer')
                    self.wait(lambda: len(posted) == 2 and not _workers)
                    self.assertEqual(posted[1], 'Kürzer')
                    backend.set_busy(False)
                    self.wait(lambda: not _workers)

    def test_the_models_of_the_server_arrive_although_a_new_conversation_began_meanwhile(self):
        from desktop_backend import DesktopBackend, _workers
        release = threading.Event()

        def route(path, body):
            if path == '/bridge/models':
                release.wait(5)
                return dict(items=[dict(id='m1', name='Modell 1')])
        folder = self.pairing(route=route)
        backend = DesktopBackend(folder.as_posix())
        backend.settings = QSettings(folder.as_posix() + '/state.ini', QSettings.IniFormat)
        self.addCleanup(lambda: (release.set(), backend.shutdown(), self.wait(lambda: not _workers)))
        shown = []
        backend.serverModelsChanged.connect(shown.append)
        # What a restored conversation does before the answer is there.
        self.assertTrue(backend.new_conversation())
        release.set()
        self.wait(lambda: shown)
        self.assertEqual(shown[-1], [dict(id='m1', name='Modell 1')])


if __name__ == '__main__':
    unittest.main()
