""""Lumen may use this computer's AI model": the window's switch and address, and the built service carrying a
server's model requests to a model program on this computer and the answer back in parts (native/service/src/model.rs),
against the synthetic HTTPS server of test_server_programs and a synthetic model program on a free port. A throwaway
home; no real server, service or model."""
import base64
import hashlib
import json
import os
import queue
import select
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

import test_server_programs as base

DEFAULT = 'http://127.0.0.1:11434'
STREAM = b''.join(b'data: {"delta":"%d \xc3\xa4"}\n\n' % number for number in range(5)) + b'data: [DONE]\n\n'


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Model:
    """A stand-in for Ollama and its kind. A chat request says in `mode` how it is answered."""

    def __init__(self):
        self.requests = []  # method, path, headers, body, time
        self.closed = queue.Queue()  # when the desktop closed a connection it was still being answered on
        self.listed = [dict(id='synthetic:latest')]
        self.locked = False
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_): pass

            def note(self, body=b''):
                model.requests.append((self.command, self.path, dict(self.headers), body, time.monotonic()))

            def whole(self, status, value, **headers):
                raw = value if isinstance(value, bytes) else json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                for name, text in headers.items():
                    self.send_header(name.replace('_', '-'), text)
                self.end_headers()
                self.wfile.write(raw)

            def begin(self, kind='text/event-stream'):
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()

            def chunk(self, data):
                self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
                self.wfile.flush()

            def gone(self, seconds):
                """Whether the desktop closes the connection within `seconds`."""
                if not select.select([self.connection], [], [], seconds)[0]:
                    return False
                try:
                    left = not self.connection.recv(1, socket.MSG_PEEK)
                except OSError:
                    left = True
                if left:
                    model.closed.put(time.monotonic())
                    self.close_connection = True
                return left

            def do_GET(self):
                self.note()
                if self.path == '/v1/models':
                    if model.locked:
                        return self.whole(401, dict(error='key'))
                    return self.whole(200, dict(object='list', data=model.listed))
                self.whole(200, dict(path=self.path))

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                self.note(body)
                mode = json.loads(body).get('mode', 'stream')
                if mode == 'stream':
                    self.begin()
                    for start in range(0, len(STREAM), 37):
                        self.chunk(STREAM[start:start + 37])
                        time.sleep(.03)
                    self.chunk(b'')
                elif mode == 'loading':
                    if not self.gone(7):
                        self.whole(200, dict(done=True))
                elif mode == 'hang':
                    self.begin()
                    self.chunk(b'data: begun\n\n')
                    if not self.gone(30):
                        self.chunk(b'')
                elif mode == 'break':
                    self.begin()
                    self.chunk(b'data: begun\n\n')
                    time.sleep(.6)
                    self.close_connection = True
                elif mode == 'redirect':
                    self.send_response(307)
                    self.send_header('Location', '/elsewhere')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                elif mode == 'refused':
                    self.whole(404, dict(error=dict(message='no such model')), Retry_After='7')
                elif mode == 'big':
                    self.whole(200, bytes(range(256)) * 6144)  # 1.5 MiB
                elif mode == 'digest':
                    self.whole(200, dict(length=len(body), sha256=hashlib.sha256(body).hexdigest()))

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        server.handle_error = lambda *_: None  # the desktop closing mid-answer is what some tests do
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.05), daemon=True).start()
        self.server, self.port = server, server.server_port
        self.address = f'http://127.0.0.1:{server.server_port}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def asked(self, method='POST'):
        return [request for request in self.requests if request[0] == method]


@unittest.skipUnless(base.PROGRAM, 'lumen-service is not built (LUMEN_BIN_DIR)')
class ModelTest(base.Paired):
    def setUp(self):
        super().setUp()
        self.models = queue.Queue()
        self.model = Model()
        self.addCleanup(self.model.close)
        self.seat = self.root / 'config/lumen-server/seat.json'
        server = json.loads((self.root / 'config/lumen-server/connection.json').read_text())['server']
        self.seat.write_text(json.dumps(dict(server=server, device_id=base.DEVICE, seat_token=base.SEAT)))
        self.seat.chmod(0o600)
        manager = self.root / 'manager'
        manager.mkdir()
        for name in ('systemd-run', 'systemctl'):
            (manager / name).write_text('#!' + sys.executable + base.MANAGER)
            (manager / name).chmod(0o700)
        # Only the stand-ins and no session bus: nothing here reaches the user's systemd or power management.
        self.env['PATH'] = str(manager)
        self.env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + str(self.root / 'no-session-bus')
        self.switch = self.root / 'config/lumen-server/model.json'
        self.refused = self.root / 'config/lumen-server/model-refused.json'
        self.number = 0

    def pick(self, body, key):
        # As the Server: a model request goes only to a question with the person's key that offers the model.
        if key != base.SEAT or body.get('model') is not True:
            return super().pick(body, key)
        end = time.monotonic() + 2
        while time.monotonic() < end:
            for waiting in (self.models, self.asked):
                try:
                    return waiting.get_nowait()
                except queue.Empty:
                    pass
            time.sleep(.02)
        return None

    def window(self, *requests):
        return self.choose(*requests, command='computer', script='computer_dialog.py')

    def turn_on(self):
        view = self.window(dict(op='model_address', address=self.model.address), dict(op='model_on'))[-1]
        self.assertEqual(view['model'], dict(enabled=True, address=self.model.address, state='ok'))

    def polls_after(self, count):
        return [(key, body) for path, key, body, _ in self.seen[count:] if path == '/bridge/programs/poll']

    def parts(self, identity):
        return [(key, body['message'], port) for path, key, body, port in list(self.seen)
                if path == '/bridge/programs/reply' and body['id'] == identity]

    def messages(self, identity):
        return [message for _, message, _ in self.parts(identity)]

    def ask(self, call, body=None):
        self.number += 1
        identity = f'{self.number:032x}'
        model = dict(call=call)
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            model['body'] = base64.b64encode(raw).decode()
        self.models.put(dict(id=identity, model=model))
        return identity

    def finished(self, identity, seconds=20):
        """All parts of one answer, once its end or its error has arrived."""
        self.wait(lambda: any(m.get('end') or 'error' in m for m in self.messages(identity)), seconds)
        messages = self.messages(identity)
        self.assertEqual([m['n'] for m in messages], list(range(len(messages))), 'numbered without gaps')
        for message in messages:
            self.assertLessEqual(set(message), {'n', 'status', 'type', 'retry_after', 'data', 'end', 'error'})
            self.assertNotEqual(message.get('data'), '')
        return messages

    def data(self, messages):
        return b''.join(base64.b64decode(m.get('data', ''), validate=True) for m in messages)

    def test_the_window_keeps_the_switch_and_an_address_on_this_computer_only(self):
        first, = self.window()
        self.assertEqual(first['model'], dict(enabled=False, address=DEFAULT), 'off, and nothing is looked up')
        for foreign in ('http://192.0.2.20:11434', 'https://127.0.0.1:11434', 'http://model.example:11434',
                        'http://127.0.0.1.example:1', 'http://user@127.0.0.1:1', 'http://127.0.0.1:1/api',
                        'http://127.0.0.1:1?x=1', 'http://0.0.0.0:11434', 'file:///tmp/x', ''):
            _, refused = self.window(dict(op='model_address', address=foreign))
            self.assertEqual((refused.get('problem'), refused['model']['address']), ('address', DEFAULT), foreign)
        self.assertFalse(self.switch.exists())
        for given, kept in (('http://localhost:1234/v1/', 'http://127.0.0.1:1234'),
                            (' 127.0.0.1:8080 ', 'http://127.0.0.1:8080'), ('[::1]:8000/v1', 'http://[::1]:8000'),
                            ('http://127.0.0.2/', 'http://127.0.0.2:80')):
            _, view = self.window(dict(op='model_address', address=given))
            self.assertEqual((view.get('problem'), view['model']), (None, dict(enabled=False, address=kept)), given)

        closed = f'http://127.0.0.1:{free_port()}'
        _, _, view = self.window(dict(op='model_address', address=closed), dict(op='model_on'))
        self.assertEqual(view['model'], dict(enabled=True, address=closed, state='unreachable'))
        self.assertEqual(stat.S_IMODE(self.switch.stat().st_mode), 0o600)
        self.assertFalse((self.root / 'config/lumen-server/computer.json').exists(), 'the two switches are apart')
        _, view = self.window(dict(op='model_address', address=self.model.address))
        self.assertEqual(view['model']['state'], 'ok')
        self.model.listed = []
        self.assertEqual(self.window()[0]['model']['state'], 'empty')
        self.model.locked = True
        self.assertEqual(self.window()[0]['model']['state'], 'unreachable')
        self.seat.unlink()
        self.assertEqual(self.window()[0]['model']['state'], 'no_key')
        _, view = self.window(dict(op='model_off'))
        self.assertEqual(view['model'], dict(enabled=False, address=self.model.address), 'the address stays')

    def test_a_model_request_comes_back_in_parts_from_this_computer(self):
        self.runner()
        time.sleep(1)
        self.assertEqual(self.seen, [], 'switched off, nothing is asked and the key stays here')
        self.turn_on()
        self.wait(lambda: self.seen)
        self.assertEqual(self.seen[0][1:3], (base.SEAT, dict(programs=[], model=True)))

        body = b'{"mode": "stream",  "messages": [{"content": "gr\xc3\xbc\xc3\x9f"}]}'
        identity = self.ask('chat', body)
        messages = self.finished(identity)
        self.assertEqual(messages[0], dict(n=0))
        heads = [m for m in messages if 'status' in m]
        self.assertEqual([(m['status'], m['type']) for m in heads], [(200, 'text/event-stream')])
        self.assertLess(messages.index(heads[0]), next(i for i, m in enumerate(messages) if 'data' in m) + 1)
        self.assertEqual(self.data(messages), STREAM)
        self.assertEqual([m.get('end', False) for m in messages], [False] * (len(messages) - 1) + [True])
        self.assertEqual({key for key, _, _ in self.parts(identity)}, {base.SEAT})
        self.assertEqual(len({port for _, _, port in self.parts(identity)}), 1, 'one connection for one answer')
        (method, path, headers, sent, _), = self.model.asked()
        self.assertEqual((method, path, sent), ('POST', '/v1/chat/completions', body))
        headers = {name.lower(): value for name, value in headers.items()}
        self.assertEqual(headers['content-type'], 'application/json')
        self.assertEqual(headers['host'], self.model.address.removeprefix('http://'))
        self.assertNotIn('authorization', headers)

    def test_only_the_four_calls_reach_the_model_and_every_failure_is_named(self):
        self.turn_on()
        self.runner()
        for call, path in (('models', '/v1/models'), ('lmstudio', '/api/v1/models'), ('ollama', '/api/ps')):
            count = len(self.model.requests)
            messages = self.finished(self.ask(call))
            self.assertEqual(next(m['status'] for m in messages if 'status' in m), 200)
            self.assertIn(('GET', path), [request[:2] for request in self.model.requests[count:]])
            json.loads(self.data(messages))
        count = len(self.model.requests)
        for call in ('delete', 'chat/../api/delete'):
            self.assertEqual(self.finished(self.ask(call, {}))[-1], dict(n=1, error='broken'))
        self.assertEqual(len(self.model.requests), count, 'the Server chooses neither path nor method')

        self.assertEqual(self.finished(self.ask('chat', dict(mode='redirect')))[-1], dict(n=1, error='unreachable'))
        self.assertNotIn('/elsewhere', [request[1] for request in self.model.requests])
        refused = self.finished(self.ask('chat', dict(mode='refused')))
        head = next(m for m in refused if 'status' in m)
        self.assertEqual((head['status'], head['retry_after'], head['type']), (404, 7, 'application/json'))
        self.assertIn(b'no such model', self.data(refused))
        broken = self.finished(self.ask('chat', dict(mode='break')))
        self.assertEqual(broken[-1], dict(n=len(broken) - 1, error='broken'))
        self.window(dict(op='model_address', address=f'http://127.0.0.1:{free_port()}'))
        self.assertEqual(self.finished(self.ask('models'))[-1], dict(n=1, error='unreachable'))

    def test_a_model_that_is_still_loading_keeps_the_answer_alive(self):
        self.turn_on()
        self.runner()
        identity = self.ask('chat', dict(mode='loading'))
        self.wait(lambda: self.messages(identity))
        begun = time.monotonic()
        self.wait(lambda: len(self.messages(identity)) >= 2, 9)
        self.assertEqual(self.messages(identity)[1], dict(n=1), 'a sign of life')
        self.assertTrue(4 < time.monotonic() - begun < 6.5, time.monotonic() - begun)
        messages = self.finished(identity)
        self.assertEqual(json.loads(self.data(messages)), dict(done=True))

    def test_turning_the_switch_off_ends_a_running_answer_at_once(self):
        self.turn_on()
        self.runner()
        identity = self.ask('chat', dict(mode='hang'))
        self.wait(lambda: any('data' in m for m in self.messages(identity)))
        count = len(self.seen)
        self.window(dict(op='model_off'))
        off = time.monotonic()
        self.assertLess(self.model.closed.get(timeout=5) - off, 2, 'the model stops computing')
        messages = self.finished(identity)
        self.assertEqual(messages[-1], dict(n=len(messages) - 1, error='off'))
        # The Server learns it once, then nothing is asked.
        self.wait(lambda: any(body.get('model') is False for _, body in self.polls_after(count)), 30)
        count = len(self.seen)
        time.sleep(4)
        said = [(key, body) for key, body in self.polls_after(count) if 'model' in body]
        self.assertEqual(said, [])
        self.assertEqual([(key, body) for _, key, body, _ in self.seen if body.get('model') is False],
                         [(base.SEAT, dict(programs=[], model=False))])
        self.assertEqual(len(self.model.asked()), 1)

    def test_a_request_that_arrives_after_the_switch_is_off_never_reaches_the_model(self):
        self.turn_on()
        self.runner()
        self.wait(lambda: self.seen)
        self.window(dict(op='model_off'))
        # Handed out all the same, as to a question that still waited.
        identity = '0' * 32
        self.asked.put(dict(id=identity, model=dict(call='chat', body=base64.b64encode(b'{}').decode())))
        self.assertEqual(self.finished(identity), [dict(n=0, error='off')])
        self.assertEqual(self.model.asked(), [])

    def test_a_refused_part_closes_the_model_and_nothing_more_is_sent(self):
        self.turn_on()
        self.refuse = lambda body: 'data' in body.get('message', {})
        self.runner()
        identity = self.ask('chat', dict(mode='hang'))
        self.model.closed.get(timeout=15)
        count = len(self.messages(identity))
        time.sleep(6)
        self.assertEqual(len(self.messages(identity)), count, 'no retry, no sign of life')
        self.assertEqual(sum('data' in m for m in self.messages(identity)), 1)
        self.assertEqual(len(self.model.asked()), 1)

    def test_a_part_the_server_takes_late_does_not_end_the_answer(self):
        # The Server holds a part for up to 15 s while the run that reads the answer is busy.
        def late(body):
            if body['message'].get('status'):
                time.sleep(13)
            return False
        self.turn_on()
        self.refuse = late
        self.runner()
        # 1.5 MiB: several parts follow the one that is taken late.
        self.assertEqual(self.data(self.finished(self.ask('chat', dict(mode='big')), 30)), bytes(range(256)) * 6144)

    def test_the_switch_stops_the_model_while_a_part_still_waits_for_the_server(self):
        released = threading.Event()
        self.addCleanup(released.set)

        def held(body):
            if 'data' in body['message']:
                released.wait(30)
            return False
        self.turn_on()
        self.refuse = held
        self.runner()
        identity = self.ask('chat', dict(mode='hang'))
        self.wait(lambda: any('data' in m for m in self.messages(identity)))
        self.window(dict(op='model_off'))
        off = time.monotonic()
        self.assertLess(self.model.closed.get(timeout=25) - off, 2, 'the model stops computing')

    def test_large_requests_and_answers_pass_unchanged(self):
        self.turn_on()
        self.runner()
        body = json.dumps(dict(mode='digest', image='x' * (6 * 1024 * 1024))).encode()
        answer = json.loads(self.data(self.finished(self.ask('chat', body), 40)))
        self.assertEqual(answer, dict(length=len(body), sha256=hashlib.sha256(body).hexdigest()))
        messages = self.finished(self.ask('chat', dict(mode='big')), 40)
        self.assertEqual(self.data(messages), bytes(range(256)) * 6144)
        pieces = [len(base64.b64decode(m['data'])) for m in messages if 'data' in m]
        self.assertGreater(len(pieces), 2)
        self.assertLessEqual(max(pieces), 512 * 1024)
        self.assertEqual(sum('status' in m for m in messages), 1)

    def test_two_requests_are_answered_at_once(self):
        self.turn_on()
        self.runner()
        first, second = self.ask('chat', dict(mode='hang')), self.ask('chat', dict(mode='hang'))
        for identity in (first, second):
            self.wait(lambda: any('data' in m for m in self.messages(identity)))
        third = self.finished(self.ask('chat', dict(mode='stream')))
        self.assertEqual(self.data(third), STREAM)
        self.window(dict(op='model_off'))
        for identity in (first, second):
            self.assertEqual(self.finished(identity)[-1]['error'], 'off')

    def test_an_earlier_server_is_asked_without_the_model_and_keeps_the_rest(self):
        self.window(dict(op='on'))
        self.turn_on()
        text = json.dumps(dict(fake=dict(command=sys.executable, args=[str(self.fake)], env=dict(LOG=str(self.log)))))
        _, _, stored = self.choose(dict(op='preview', text=text), dict(op='confirm'))
        entry = stored['programs'][0]['id']
        self.seat_known = False  # it takes no seat key on this route: 401
        runner = self.runner()
        self.asked.put(dict(id='list', program=entry, message=dict(jsonrpc='2.0', id=1, method='tools/list', params={})))
        self.assertEqual(self.answer('list')['result']['tools'][0]['name'], 'echo')
        time.sleep(3)
        polls = self.polls_after(0)
        self.assertEqual([(key, 'model' in body) for key, body in polls if 'model' in body], [(base.SEAT, True)])
        without = [(key, body) for key, body in polls if 'model' not in body]
        self.assertTrue(without)
        self.assertTrue(all(key == base.TOKEN and 'computer' in body and body['programs'] for key, body in without),
                        'commands and programs go on as before')
        self.assertTrue((self.root / 'config/lumen-server/computer.json').exists())
        self.assertEqual(self.model.asked(), [])
        # The window says so, instead of "Reachable"; once the Server takes the offer, it is gone again.
        self.assertEqual(self.window()[0]['model']['state'], 'refused')
        self.assertEqual(stat.S_IMODE(self.refused.stat().st_mode), 0o600)
        runner.stdin.close()
        runner.wait(10)
        self.seat_known = True
        self.runner()
        self.wait(lambda: not self.refused.exists())
        self.assertEqual(self.window()[0]['model']['state'], 'ok')

    def test_disconnecting_turns_both_switches_off_and_the_window_only_the_commands(self):
        computer = self.root / 'config/lumen-server/computer.json'
        self.window(dict(op='on'))
        self.turn_on()
        _, view = self.window(dict(op='off'))
        self.assertEqual((view['enabled'], view['model']['enabled']), (False, True))
        self.window(dict(op='on'))
        self.refused.write_text('{}')
        subprocess.run([str(self.service), 'computer', 'off'], env=self.env, check=True, timeout=30,
                       capture_output=True)
        self.assertEqual((computer.exists(), self.switch.exists(), self.refused.exists()), (False, False, False))
        # Another pairing: an earlier choice counts for nothing.
        self.turn_on()
        saved = json.loads(self.switch.read_text())
        self.switch.write_text(json.dumps(dict(saved, device_id='11111111-1111-1111-1111-111111111111')))
        self.assertEqual(self.window()[0]['model'], dict(enabled=False, address=DEFAULT))

    @unittest.skipUnless(os.environ.get('DBUS_SESSION_BUS_ADDRESS'), 'no private bus (scripts/test-desktop.sh)')
    def test_the_computer_does_not_go_to_sleep_while_the_model_computes(self):
        self.env['DBUS_SESSION_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
        screen = self.root / 'screen-locked'
        power = subprocess.Popen([sys.executable, '-c', base.POWER, str(screen)], env=dict(os.environ, **self.env),
                                 stdout=subprocess.PIPE, text=True)
        self.addCleanup(power.stdout.close)
        self.addCleanup(power.wait, 10)
        self.addCleanup(power.kill)
        said = queue.Queue()
        threading.Thread(target=lambda: [said.put(line.strip()) for line in power.stdout], daemon=True).start()
        self.assertEqual(said.get(timeout=20), 'ready')
        self.turn_on()
        self.runner()
        time.sleep(1)
        self.assertTrue(said.empty(), 'the offer alone holds nothing')
        self.ask('chat', dict(mode='hang'))
        self.assertEqual([said.get(timeout=20) for _ in range(2)], ['held Lumen', 'screen asked'])
        time.sleep(1)
        self.assertTrue(said.empty(), 'held while the model answers')
        self.window(dict(op='model_off'))
        self.assertEqual([said.get(timeout=20) for _ in range(2)], ['screen asked', 'released'])


class DialogTest(unittest.TestCase):
    def test_the_window_shows_the_model_switch_its_address_and_what_is_there(self):
        import computer_dialog as ui
        app = QApplication.instance() or QApplication([])
        model = dict(enabled=False, address=DEFAULT)
        requests = []

        def exchange(operation, **fields):
            requests.append((operation, fields))
            answer = dict(enabled=False, commands=[])
            if operation == 'model_address':
                if 'example' in fields['address']:
                    answer['problem'] = 'address'
                else:
                    model['address'] = 'http://' + fields['address'].removeprefix('http://')
            elif operation in ('model_on', 'model_off'):
                model['enabled'] = operation == 'model_on'
                model.pop('state', None)
                if model['enabled']:
                    model['state'] = 'unreachable'
            answer['model'] = dict(model)
            return answer
        original, ui.exchange = ui.exchange, exchange
        self.addCleanup(setattr, ui, 'exchange', original)
        view = ui.Computer(dict(enabled=False, commands=[], model=dict(model)))
        self.addCleanup(view.close)
        view.show()
        said = ' '.join(label.text() for label in view.model.findChildren(QLabel))
        # What she is told before she ticks it: who gets the requests, and that it takes a moment to be offered.
        self.assertRegex(said, 'an das Programm, das unter dieser Adresse antwortet|to the program that answers at this address')
        self.assertRegex(said, 'eine Minute|a minute')
        # The commands' switch and its list belong together: the model comes after them.
        body = view.model.parentWidget().layout()
        self.assertGreater(body.indexOf(view.model), body.indexOf(view.list))
        self.assertFalse(view.model_switch.isChecked())
        self.assertTrue(view.model_switch.isVisibleTo(view))
        self.assertEqual(view.address.text(), DEFAULT)
        self.assertFalse(view.model_state.isVisibleTo(view))

        # A look at the service while the person types takes nothing from her; Enter only sends the address.
        view.address.setFocus()
        view.address.selectAll()
        QTest.keyClicks(view.address, 'model.example:1')
        view.show_state(exchange('list'))
        self.assertEqual(view.address.text(), 'model.example:1')
        requests.clear()
        QTest.keyClick(view.address, Qt.Key_Return)
        self.assertTrue(view.isVisible(), 'Enter does not close the window')
        self.assertEqual(requests, [('model_address', dict(address='model.example:1'))])
        # Said under the field, where she is, and it stays there while the field still holds what was refused.
        self.assertFalse(view.problem.isVisibleTo(view))
        view.show_state(exchange('list'))
        self.assertTrue(view.model_state.isVisibleTo(view))
        self.assertRegex(view.model_state.text(), 'auf diesem Rechner|on this computer')
        self.assertEqual(view.address.text(), 'model.example:1')
        # "Close" does not throw the typing away unseen.
        close = next(button for button in view.findChildren(QPushButton) if button.text() in ('Schließen', 'Close'))
        QTest.mouseClick(close, Qt.LeftButton)
        self.assertTrue(view.isVisible(), 'a refused address keeps the window open')
        # A wrong address turns nothing on.
        view.model_switch.click()
        self.assertFalse(view.model_switch.isChecked())
        self.assertNotIn('model_on', [operation for operation, _ in requests])

        view.address.selectAll()
        QTest.keyClicks(view.address, '127.0.0.1:1234')
        requests.clear()
        view.model_switch.click()
        self.assertEqual([operation for operation, _ in requests], ['model_address', 'model_on'])
        self.assertTrue(view.model_switch.isChecked())
        self.assertEqual(view.address.text(), 'http://127.0.0.1:1234')
        self.assertFalse(view.problem.isVisibleTo(view))
        self.assertTrue(view.model_state.isVisibleTo(view))
        self.assertRegex(view.model_state.text(), 'nichts erreichbar|Nothing can be reached')
        states = []
        for state in ('ok', 'empty', 'no_key', 'refused'):
            view.show_state(dict(enabled=False, commands=[], model=dict(model, state=state)))
            states.append(view.model_state.text())
        self.assertEqual(len(set(states)), 4)
        self.assertTrue(all(states))
        # Without her key: the way to it, and that the tick is to be set again.
        self.assertRegex(states[2], 'Verbindung wiederherstellen|Restore connection')
        self.assertRegex(states[2], 'Haken neu|tick the box again')
        requests.clear()
        view.model_switch.click()
        self.assertEqual(requests, [('model_off', {})])
        self.assertFalse(view.model_state.isVisibleTo(view))
        # "Close" with a good address still to be stored stores it and closes.
        view.address.setFocus()
        view.address.selectAll()
        QTest.keyClicks(view.address, '127.0.0.1:4321')
        QTest.mouseClick(close, Qt.LeftButton)
        self.assertFalse(view.isVisible())
        self.assertEqual(model['address'], 'http://127.0.0.1:4321')


if __name__ == '__main__':
    unittest.main()
