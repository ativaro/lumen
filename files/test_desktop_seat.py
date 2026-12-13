"""The person's own key of the desktop conversation: asked for when she connects, kept apart, used for her task only."""
import base64
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import lumen_connect as client

SERVER = 'https://server.test'
KEY = 'synthetic-seat-key-0123456789-abcdefghijklmnop'
TOKEN = 'synthetic-device-token-0123456789-abcdefghi'


def pairing(**more):
    return dict(server=SERVER, device_id=str(uuid4()), token=TOKEN, backup_token='y' * 40, account='A', email='a@test.invalid',
                name='Desktop', protocol=1, capabilities=['tasks'], **more)


def answer(value, **more):
    return dict(status=200, reason='OK', headers=[], body=base64.b64encode(json.dumps(value).encode()).decode(), **more)


def uri():
    return 'lumen-server://pair?' + urlencode(dict(server=SERVER, id=str(uuid4()), code='c' * 43))


class Folder(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, value in (('ROOT', self.root), ('CONFIG', self.root / 'connection.json')):
            patcher = patch.object(client, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class PairingKeepsTheKeyApartTest(Folder):
    def test_the_pairing_asks_for_the_key_and_refuses_an_unusable_one(self):
        sent = []
        for key, usable in ((KEY, True), (None, True), ('short', False), ('a key with blanks in it, long enough to pass', False), (7, False)):
            result = pairing(**({} if key is None else dict(seat_token=key)))
            with patch.object(client, 'request', side_effect=lambda config, path, body=None: sent.append((path, body)) or result):
                if usable:
                    self.assertEqual(client.pairing_request(uri(), 'approve').get('seat_token'), key)
                else:
                    with self.assertRaises(ValueError):
                        client.pairing_request(uri(), 'approve')
        approvals = [body for path, body in sent if path.endswith('/approve')]
        self.assertTrue(approvals and all(body['seat'] is True for body in approvals))
        # A preview or a decline asks for nothing.
        with patch.object(client, 'request', side_effect=lambda config, path, body=None: sent.append((path, body)) or pairing()):
            client.pairing_request(uri(), 'preview')
        self.assertNotIn('seat', sent[-1][1])

    def accept(self, **more):
        import lumen_connect_gui as gui
        config = pairing(**more)
        with patch.object(client, 'pairing_request', return_value=config), patch.object(client, 'request', return_value=dict(device_id=config['device_id'])), \
                patch('sync_settings.prepare_connection', return_value=config), patch.object(gui.subprocess, 'run') as service:
            service.return_value.returncode = 0
            self.assertEqual(gui.accept_pairing('synthetic', ['tasks']), dict(watching=True, sync_errors=[]))
        return config

    def test_the_key_goes_to_a_private_file_of_its_own_and_never_into_the_connection(self):
        config = self.accept(seat_token=KEY)
        connection, seat = self.root / 'connection.json', self.root / 'seat.json'
        self.assertNotIn(KEY, connection.read_text())
        self.assertNotIn('seat_token', json.loads(connection.read_text()))
        self.assertEqual(json.loads(seat.read_text()), dict(server=SERVER, device_id=config['device_id'], seat_token=KEY))
        self.assertEqual(stat.S_IMODE(seat.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(connection.stat().st_mode), 0o600)
        # Nothing else in the folder carries it.
        self.assertEqual([p.name for p in self.root.iterdir() if KEY in p.read_text(errors='replace')], ['seat.json'])

    def test_a_pairing_without_a_key_removes_the_key_of_an_earlier_one(self):
        (self.root / 'seat.json').write_text(json.dumps(dict(server=SERVER, device_id=str(uuid4()), seat_token=KEY)))
        self.accept()
        self.assertFalse((self.root / 'seat.json').exists())

    def test_disconnecting_takes_the_key_along_and_the_kept_copy_never_holds_it(self):
        config = self.accept(seat_token=KEY)
        stored = json.loads((self.root / 'connection.json').read_text())
        with patch.object(client, 'read_config', return_value=stored), patch.object(client, 'request', return_value=dict(ok=True, device_id=config['device_id'])):
            client.disconnect(stored)
        self.assertFalse((self.root / 'seat.json').exists())
        self.assertFalse((self.root / 'connection.json').exists())
        self.assertTrue(all(KEY not in p.read_text() for p in self.root.glob('*.json')))

    def test_neither_mcp_config_nor_the_exported_connection_gets_the_key(self):
        self.accept(seat_token=KEY)
        stored = json.loads((self.root / 'connection.json').read_text())
        with patch.object(client, 'read_config', return_value=stored), patch.object(sys, 'argv', ['lumen_connect.py', '--config-dir', str(self.root), 'mcp-config']):
            client.main()
        made = (self.root / 'opencode-mcp.json').read_text()
        self.assertIn(TOKEN, made)
        self.assertNotIn(KEY, made)

    def test_a_connection_made_by_exported_key_has_no_conversation_key_and_clears_an_earlier_one(self):
        """`pair --file`: nobody confirms it in a browser, so the Server issues no key; the conversation then shows
        its one calm line (`DesktopBackend.seat_notice`)."""
        (self.root / 'seat.json').write_text(json.dumps(dict(server=SERVER, device_id=str(uuid4()), seat_token=KEY)))
        exported = self.root / 'exported.json'
        device = str(uuid4())
        exported.write_text(json.dumps(dict(server=SERVER, device_id=device, token=TOKEN, backup_token='y' * 40)))
        with patch.object(client, 'request', return_value=dict(device_id=device, capabilities=[])), \
                patch.object(sys, 'argv', ['lumen_connect.py', '--config-dir', str(self.root), 'pair', '--file', str(exported)]):
            client.main()
        self.assertTrue((self.root / 'connection.json').exists())
        self.assertFalse((self.root / 'seat.json').exists())
        with patch.object(client.lumen_service, 'ask', return_value={'seat': False}):
            self.assertIs(client.has_seat(json.loads((self.root / 'connection.json').read_text())), False)

    def test_only_the_service_says_whether_there_is_a_key_and_never_what_it_is(self):
        self.accept(seat_token=KEY)
        asked = []
        for reply, expected in (({'seat': True}, True), ({'seat': False}, False), ({'error': 'unknown_op'}, False)):
            with patch.object(client.lumen_service, 'ask', side_effect=lambda request, **kw: asked.append(request) or reply):
                self.assertIs(client.has_seat(json.loads((self.root / 'connection.json').read_text())), expected)
        for request in asked:
            self.assertEqual(request['op'], 'bridge.seat')
            # It names the server it means; the service finds the key in its own folder, not where it is told.
            self.assertEqual(set(request), {'op', 'server'})
            self.assertNotIn(KEY, json.dumps(request))


class TheKeyGoesOnlyWithTheRequestsOfTheServicesOwnPairingTest(Folder):
    def test_a_request_for_the_key_carries_the_proof_and_names_neither_file_nor_target(self):
        config = dict(server=SERVER, device_id=str(uuid4()), token=TOKEN)
        asked = []

        def ask(request, **kw):
            asked.append(request)
            return answer(dict(id='t'), seat='used') if request.get('seat') else answer(dict(ok=True))

        with patch.object(client.lumen_service, 'ask', side_effect=ask), patch.object(client.lumen_service, 'seat_proof', return_value='proof-of-this-run'):
            self.assertEqual(client.request_task(config, dict(prompt='x', idempotency_key='k')), (dict(id='t'), 'used'))
            client.request(config, '/bridge/me')
            client.request(config, '/bridge/tasks/x/cancel', {})
            client.request(config, '/bridge/tasks', dict(prompt='from the command line', idempotency_key='k'))
        task, *others = asked
        self.assertEqual((task['op'], task['path'], task['seat'], task['proof']), ('bridge.request', '/bridge/tasks', True, 'proof-of-this-run'))
        # No file, no device: the service reads its own folder. The key is never in a request.
        self.assertFalse({'device_id', 'file', 'seat_path'} & set(task) or any(str(self.root) in str(value) for value in task.values()))
        self.assertNotIn(KEY, json.dumps(asked))
        self.assertTrue(others and all('seat' not in request and 'proof' not in request for request in others))

    def test_the_first_request_after_the_service_started_reads_the_proof_again(self):
        """Review 01.12.2026, K1: `ask` starts or replaces the service, whose proof is new at every start. A proof read
        before that is the old one's or none: a service that holds a key answers `seat: "stale"` (an answer, not an
        `error`, which `lumen_service.decode` would raise) and sends nothing; the request goes once more with the new one."""
        config = dict(server=SERVER, device_id=str(uuid4()), token=TOKEN)
        proofs = iter(['', 'proof-of-this-run', 'a-third-one'])
        asked = []

        def ask(request, **kw):
            asked.append(request)
            if not request.get('seat'):
                return answer(dict(id='t'))
            return answer(dict(id='t'), seat='used') if request['proof'] == 'proof-of-this-run' else dict(seat='stale')

        with patch.object(client.lumen_service, 'ask', side_effect=ask), patch.object(client.lumen_service, 'seat_proof', side_effect=lambda: next(proofs)):
            self.assertEqual(client.request_task(config, dict(prompt='x', idempotency_key='k')), (dict(id='t'), 'used'))
        self.assertEqual([request['proof'] for request in asked], ['', 'proof-of-this-run'])
        # A service that refuses the proof twice gets the request as an ordinary one, with the device token and no
        # proof, once: nothing is lost, and the answer says the key was not used. A request without the key never repeats.
        asked.clear()
        with patch.object(client.lumen_service, 'ask', side_effect=ask), patch.object(client.lumen_service, 'seat_proof', return_value='stale'):
            self.assertEqual(client.request_task(config, dict(prompt='x', idempotency_key='k')), (dict(id='t'), 'missing'))
            self.assertEqual([('seat' in request, 'proof' in request) for request in asked], [(True, True), (True, True), (False, False)])
            self.assertEqual(asked[-1]['token'], TOKEN)
            asked.clear()
            client.request(config, '/bridge/me')
            self.assertEqual(len(asked), 1)

    def test_the_answer_says_what_the_service_did_and_an_older_service_says_nothing(self):
        config = dict(server=SERVER, device_id=str(uuid4()), token=TOKEN)
        for state, expected in (('used', 'used'), ('missing', 'missing'), ('rejected', 'rejected'), (None, 'missing')):
            with patch.object(client.lumen_service, 'ask', return_value=answer(dict(id='t'), **({} if state is None else dict(seat=state)))):
                self.assertEqual(client.request_task(config, dict(prompt='x')), (dict(id='t'), expected))
                ticket = client.request(config, '/bridge/apps/session-ticket', dict(app='notes'), seat=True)
                self.assertEqual((dict(ticket), ticket.seat), (dict(id='t'), expected))
        # Without `seat` the answer is the plain JSON, as before.
        with patch.object(client.lumen_service, 'ask', return_value=answer(dict(id='t'), seat='used')):
            self.assertIsNone(getattr(client.request(config, '/bridge/me'), 'seat', None))

    def test_the_proof_is_the_runtime_folders_private_file_of_this_user_and_nothing_else(self):
        import lumen_service
        runtime = self.root / 'run'
        (runtime / 'lumen').mkdir(parents=True, mode=0o700)
        proof = runtime / 'lumen' / 'seat-proof'
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(runtime)):
            self.assertEqual(lumen_service.seat_proof(), '')
            proof.write_text('proof-of-this-run\n'); proof.chmod(0o600)
            self.assertEqual(lumen_service.seat_proof(), 'proof-of-this-run')
            proof.chmod(0o644)
            self.assertEqual(lumen_service.seat_proof(), '')
            proof.unlink(); (runtime / 'real').write_text('stolen'); (runtime / 'real').chmod(0o600)
            proof.symlink_to(runtime / 'real')
            self.assertEqual(lumen_service.seat_proof(), '')

    def test_the_command_line_task_sends_the_device_token_only(self):
        sent = []
        stored = dict(server=SERVER, device_id=str(uuid4()), token=TOKEN)
        with patch.object(client, 'read_config', return_value=stored), patch.object(client.lumen_service, 'ask', side_effect=lambda request, **kw: sent.append(request) or answer(dict(id='t'))), \
                patch.object(sys, 'argv', ['lumen_connect.py', '--config-dir', str(self.root), 'task', 'Hallo', '--idempotency-key', 'k']):
            client.main()
        self.assertEqual([request['path'] for request in sent], ['/bridge/tasks'])
        self.assertNotIn('seat', sent[0])
        self.assertNotIn('proof', sent[0])


class TheConversationTellsWhenItHasNoKeyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, predicate):
        until = time.monotonic() + 5
        while not predicate() and time.monotonic() < until:
            self.app.processEvents(); time.sleep(.01)
        self.assertTrue(predicate())

    def backend(self, seat, requests=None):
        """A server conversation of a synthetic pairing; nothing reaches a service or a server."""
        from PySide6.QtCore import QSettings
        from desktop_backend import DesktopBackend, _workers
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = dict(server=SERVER, token=TOKEN, device_id=str(uuid4()))
        calls = [] if requests is None else requests

        def request(cfg, path, body=None, **_):
            calls.append(('request', path))
            return dict(items=[], id=str(uuid4()), version=1)

        for target, replacement in (('lumen_connect.read_config', dict(return_value=config)), ('lumen_connect.has_seat', dict(return_value=seat)),
                                    ('lumen_connect.request', dict(side_effect=request))):
            patcher = patch(target, **replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.dict(os.environ, LUMEN_DATA=tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        backend = DesktopBackend(tmp.name)
        backend.settings = QSettings(tmp.name + '/state.ini', QSettings.IniFormat)
        self.assertTrue(backend.set_execution('server'))
        self.wait(lambda: not _workers)
        self.addCleanup(lambda: (backend.set_busy(False), backend.shutdown(), self.wait(lambda: not _workers)))
        return backend, calls

    def test_one_calm_line_while_the_key_is_missing_and_none_when_it_is_there(self):
        without, _ = self.backend(False)
        notice = without.seat_notice()
        self.assertIn('Vorschlag', notice)
        self.assertIn('Einstellungen → Verbindungen und Geräte → Serververbindung', notice)
        self.assertIn('Verbindung wiederherstellen', notice)
        self.assertIn('Gespräch', notice)
        without.execution = 'local'
        self.assertEqual(without.seat_notice(), '')
        held, _ = self.backend(True)
        self.assertEqual(held.seat_notice(), '')

    def test_not_yet_connected_once_more_and_the_key_refused_say_different_things(self):
        import seat_notice
        missing, rejected, window = seat_notice.text('missing'), seat_notice.text('rejected'), seat_notice.text('missing', window=True)
        self.assertEqual(seat_notice.text('used'), '')
        self.assertEqual(seat_notice.text(None), '')
        self.assertNotEqual(missing, rejected)
        self.assertIn('kennt den Schlüssel dieser Anwendung nicht mehr', rejected)
        self.assertNotIn('nicht mehr', missing)
        for text in (missing, rejected, window, seat_notice.text('rejected', window=True)):
            self.assertIn('Verbindung wiederherstellen', text)
            self.assertIn('Einstellungen → Verbindungen und Geräte → Serververbindung', text)
        # The apps' windows speak of the window, the conversation of the conversation.
        self.assertIn('in diesem Fenster', window)
        self.assertNotIn('in diesem Gespräch', window)

    def test_a_task_answer_says_what_happened_to_the_key_and_the_line_follows_it(self):
        backend, _ = self.backend(True)
        changes = []
        backend.seatChanged.connect(lambda: changes.append(backend.seat))
        shown = []
        with patch.object(backend, 'poll'):
            for state in ('missing', 'missing', 'rejected', 'used'):
                backend.remote_key = str(uuid4()); backend.submitting = True
                backend._apply_response((backend.generation, 'submit', dict(id=str(uuid4()), seat=state), False))
                shown.append(backend.seat_notice())
        self.assertEqual(changes, ['missing', 'rejected', 'used'])
        self.assertTrue(shown[0] and shown[0] == shown[1] and shown[2] and shown[2] != shown[0] and shown[3] == '')
        # A failure is not "the key is missing": the line stays what it was, and the error says it failed.
        failures = []
        backend.failed.connect(failures.append)
        with patch.object(backend, 'poll'):
            backend.remote_key = str(uuid4()); backend.submitting = True
            backend._apply_response((backend.generation, 'submit', None, True))
        self.assertEqual(backend.seat, 'used')
        self.assertEqual(backend.seat_notice(), '')
        self.assertTrue(failures)

    def test_her_task_and_her_decision_are_the_calls_with_the_key_and_the_rest_keeps_the_device_token(self):
        from desktop_backend import _workers
        backend, calls = self.backend(True)
        del calls[:]

        def request_seated(cfg, path, body, **kw):
            calls.append(('seated', path))
            return dict(id=str(uuid4())), 'used'

        with patch('lumen_connect.request_seated', side_effect=request_seated), patch.object(backend, 'poll'):
            self.assertTrue(backend.send('Hallo Lumen'))
            self.wait(lambda: not _workers and not backend.submitting)
            backend.session = backend.session or 'lumen-server/' + backend.binding + '/' + str(uuid4())
            backend.permissions = [dict(id='proposal:' + str(uuid4()))]
            backend.permission_reply(backend.permissions[0]['id'], True)
            self.wait(lambda: not _workers)
        self.assertEqual([path for kind, path in calls if kind == 'seated'][0], '/bridge/tasks')
        decisions = [path for kind, path in calls if kind == 'seated' and '/approvals/proposal/' in path]
        self.assertEqual(len(decisions), 1)
        self.assertTrue(all('/approvals' not in path and path != '/bridge/tasks' for kind, path in calls if kind == 'request'))
        self.assertEqual(backend.seat, 'used')

    def test_a_decision_without_the_key_says_why_it_was_not_confirmed(self):
        from desktop_backend import _workers
        backend, _ = self.backend(False)
        failures = []
        backend.failed.connect(failures.append)
        backend.permission_replies.add('proposal:x')
        backend._apply_response((backend.generation, 'approval_reply', None, True))
        self.assertTrue(failures and 'Schlüssel der Person' in failures[0] and 'Verbindung' in failures[0], failures)
        held, _ = self.backend(True)
        again = []
        held.failed.connect(again.append)
        held._apply_response((held.generation, 'approval_reply', None, True))
        self.assertTrue(again and 'Schlüssel' not in again[0], again)


class EveryAppWindowTellsTest(unittest.TestCase):
    """Review 01.12.2026, Fund 3: the windows of Code, Projects, Inbox and the rest say it as the conversation does."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_the_line_follows_what_the_ticket_said_and_is_gone_when_the_key_was_used(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QLabel
        import server_app_window as module
        import seat_notice
        label = QLabel()
        self.addCleanup(label.close)
        window = SimpleNamespace(session=SimpleNamespace(seat=None), seat_hint=label)
        for state, expected in ((None, ''), ('used', ''), ('missing', seat_notice.text('missing', window=True)),
                                ('rejected', seat_notice.text('rejected', window=True)), ('used', '')):
            window.session.seat = state
            module.ServerAppWindow._show_seat_hint(window)
            self.assertEqual(label.text(), expected, state)
            self.assertEqual(label.isHidden(), not expected, state)
        self.assertIn('Verbindung wiederherstellen', label.text() or seat_notice.text('missing', window=True))

    def test_the_hint_is_a_muted_label_in_the_palettes_placeholder_colour_above_the_app(self):
        source = (Path(__file__).parent / 'server_app_window.py').read_text()
        # The same muted label and palette role the desktop's other widgets use; no private colour, size or bar.
        self.assertIn("self.seat_hint.setObjectName('muted')", source)
        self.assertIn('setForegroundRole(QPalette.ColorRole.PlaceholderText)', source)
        self.assertIn('frame.addWidget(self.seat_hint);frame.addWidget(self.stack,1)', source)
        self.assertNotIn('setStyleSheet', source[source.index('self.seat_hint = QLabel()'):source.index('self.setCentralWidget(container)')])


if __name__ == '__main__':
    unittest.main()
