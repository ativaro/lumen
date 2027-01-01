"""The programs a person enters for Lumen and "Lumen may use this computer": the local windows, and the built
service passing a server's requests to a program or running its commands (native/service/src/programs.rs,
computer.rs) against a synthetic HTTPS server, a synthetic MCP program and a stand-in for the user's systemd. A
throwaway home; no real server, service, program or unit."""
import json
import os
from pathlib import Path
import queue
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import lumen_service

try:
    PROGRAM = lumen_service.program()
except ValueError:
    PROGRAM = None

DEVICE = 'a5c704e4-c826-479b-bcde-41b2c8dc8efb'
TOKEN = 'synthetic-device-token-0123456789-abcdefghi'
SEAT = 'synthetic-seat-key-0123456789-abcdefghijklmnop'

# A program speaking MCP over stdio. It records what reaches it.
FAKE = r'''
import json, os, sys, threading, time
lock = threading.Lock()
def say(value):
    with lock:
        print(json.dumps(value), flush=True)
def note(value):
    with open(os.environ['LOG'], 'a') as log:
        log.write(json.dumps(value) + '\n')
def read():
    line = sys.stdin.readline()
    if not line:
        os._exit(0)
    message = json.loads(line)
    note(message)
    return message
def result(identity, text):
    say(dict(jsonrpc='2.0', id=identity, result=dict(content=[dict(type='text', text=text)])))
def later(identity, arguments):
    time.sleep(arguments.get('wait', 0))
    result(identity, arguments['say'])
note(dict(started=os.getpid()))
print('a program that logs to stdout', flush=True)
while True:
    message = read()
    method, identity = message.get('method'), message.get('id')
    if method == 'initialize':
        say(dict(jsonrpc='2.0', id=identity, result=dict(protocolVersion='2025-11-25', capabilities=dict(tools={}),
                                                        serverInfo=dict(name='fake', version='1'))))
    elif method == 'tools/list':
        say(dict(jsonrpc='2.0', method='notifications/message', params={}))
        say(dict(jsonrpc='2.0', id=identity, result=dict(tools=[dict(name='echo', inputSchema=dict(type='object'))])))
    elif method == 'tools/call':
        name, arguments = message['params']['name'], message['params'].get('arguments', {})
        if name == 'echo':
            threading.Thread(target=later, args=(identity, arguments)).start()
        elif name == 'ask':
            say(dict(jsonrpc='2.0', id='p', method='ping'))
            first = read()
            say(dict(jsonrpc='2.0', id='r', method='roots/list'))
            result(identity, json.dumps([first, read()]))
        elif name == 'where':
            result(identity, json.dumps([os.environ.get('SECRET'), os.environ['PATH'].split(':')[0], os.getcwd()]))
        elif name == 'big':
            result(identity, 'x' * 1100000)
        elif name == 'die':
            os._exit(3)
'''

# Stands in for the packaged chooser: asks the real list what CHOOSE names and records the answers.
CHOOSER = r'''
import json, os, sys
answers = [json.loads(sys.stdin.readline())]
for request in json.loads(os.environ['CHOOSE']):
    print(json.dumps(request), flush=True)
    answers.append(json.loads(sys.stdin.readline()))
with open(os.environ['ANSWERS'], 'w') as out:
    json.dump(dict(script=sys.argv[1], answers=answers), out)
'''


# `systemd-run` and `systemctl` of a user manager that is not one: a unit is a process group of its own, begun with
# the environment a manager would give, and active as long as a process of it lives.
MANAGER = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
units = Path(os.environ['XDG_RUNTIME_DIR']) / 'units'
units.mkdir(exist_ok=True)
def members(group):
    found = []
    for stat in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = stat.read_text().rsplit(')', 1)[1].split()
        except OSError:
            continue
        if int(fields[2]) == group and fields[0] != 'Z':
            found.append(int(stat.parent.name))
    return found
args = sys.argv[1:]
assert args[0] == '--user', args
if Path(sys.argv[0]).name == 'systemd-run':
    unit = next(a.split('=', 1)[1] for a in args if a.startswith('--unit='))
    command = args[args.index('--') + 1:]
    home = os.environ['HOME']
    env = dict(HOME=home, PATH='/usr/local/bin:/usr/bin', SHELL=os.environ.get('MANAGER_SHELL', '/bin/bash'),
               XDG_RUNTIME_DIR=os.environ['XDG_RUNTIME_DIR'],
               **{key: os.environ[key] for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                                                  'XDG_STATE_HOME')},
               DBUS_SESSION_BUS_ADDRESS=os.environ['DBUS_SESSION_BUS_ADDRESS'])
    child = subprocess.Popen(command, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=(units / 'journal').open('a'), cwd='/')
    (units / unit).write_text(str(child.pid))
    with (units / 'started').open('a') as log:
        log.write(unit + '\n')
elif args[1] == 'list-units':
    if (units / 'listing-fails').exists():
        sys.exit(1)
    for unit in units.glob('*.service'):
        if members(int(unit.read_text())):
            print(unit.name, 'loaded active running Lumen')
else:
    assert args[1:3] == ['stop', '--'], args
    groups = [int((units / name).read_text()) for name in args[3:] if (units / name).exists()]
    for group in groups:  # as systemd does: the main process first, then the rest
        for pid in sorted(members(group), key=lambda pid: pid != group):
            os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + 5
    while any(members(group) for group in groups) and time.monotonic() < end:
        time.sleep(.02)
    for group in groups:
        for pid in members(group):
            os.kill(pid, signal.SIGKILL)
'''


def alive(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except OSError:
        return False


class DialogTest(unittest.TestCase):
    def test_a_program_is_added_only_after_the_visible_confirmation(self):
        import program_dialog as ui
        app = QApplication.instance() or QApplication([])
        entry = dict(id='a' * 32, name='brave', command='/opt/node/bin/npx', args=['-y', 'a b'], env=['TOKEN'])
        requests = []

        def exchange(operation, **fields):
            requests.append((operation, fields))
            return dict(preview=dict(program=entry, replaces=False), confirm=dict(programs=[entry]),
                        remove=dict(programs=[]))[operation]
        original, ui.exchange = ui.exchange, exchange
        self.addCleanup(setattr, ui, 'exchange', original)
        view = ui.Programs(dict(programs=[]))
        self.assertFalse(view.add_button.isEnabled())
        self.assertFalse(view.remove_button.isEnabled())
        seen = []

        def decide(accept):
            box = app.activeModalWidget()
            seen.append((box.text(), box.informativeText(),
                         box.buttonRole(box.defaultButton()) == QMessageBox.RejectRole))
            next(b for b in box.buttons()
                 if box.buttonRole(b) == (QMessageBox.AcceptRole if accept else QMessageBox.RejectRole)).click()
        for accept in (False, True):
            view.entry.setPlainText('{"brave":{"command":"npx"}}')
            QTimer.singleShot(0, lambda a=accept: decide(a))
            view.add()
            self.assertEqual(view.list.count(), int(accept))
        self.assertEqual([operation for operation, _ in requests], ['preview', 'preview', 'confirm'])
        for text, notice, cancel_is_default in seen:
            self.assertIn("/opt/node/bin/npx -y 'a b'", text)
            self.assertIn('TOKEN', text)
            self.assertTrue('mit deinen Rechten' in notice or 'with your rights' in notice)
            self.assertTrue(cancel_is_default)
        self.assertEqual(view.entry.toPlainText(), '')
        view.list.setCurrentRow(0)
        view.remove()
        self.assertEqual(requests[-1], ('remove', dict(id=entry['id'])))
        self.assertEqual(view.list.count(), 0)
        view.close()

    def test_the_computer_window_only_asks_and_shows_what_the_service_says(self):
        import computer_dialog as ui
        app = QApplication.instance() or QApplication([])
        command = dict(id='b' * 32, command='<b>sleep</b> 600\nzwei\ndrei\nvier', started=1_800_000_000_000)
        requests = []

        def exchange(operation, **fields):
            requests.append((operation, fields))
            return dict(on=dict(enabled=True, commands=[command]), off=dict(enabled=False, commands=[]),
                        stop=dict(enabled=True, commands=[]), list=dict(enabled=True, commands=[command]))[operation]
        original, ui.exchange = ui.exchange, exchange
        self.addCleanup(setattr, ui, 'exchange', original)
        view = ui.Computer(dict(enabled=False, commands=[]))
        self.addCleanup(view.close)
        self.assertFalse(view.switch.isChecked())
        self.assertFalse(view.stop_button.isEnabled())
        self.assertIn(view.heading.text(), ('Gerade läuft kein Befehl.', 'No command is running.'))
        view.switch.click()
        self.assertTrue(view.switch.isChecked())
        self.assertTrue(view.list.item(0).text().startswith('<b>sleep</b> 600\nzwei\ndrei\n…\n'))
        view.list.setCurrentRow(0)
        view.show_state(exchange('list'))  # a refresh keeps the selection
        self.assertTrue(view.stop_button.isEnabled())
        view.stop_button.click()
        self.assertEqual(view.list.count(), 0)
        view.switch.click()
        self.assertEqual([operation for operation, _ in requests], ['on', 'list', 'stop', 'off'])
        self.assertEqual(requests[2][1], dict(id=command['id']))
        self.assertFalse(view.switch.isChecked())
        # A switch that could not be saved says why, here at the computer.
        ui.exchange = lambda *_, **__: dict(enabled=False, commands=[], problem='full')
        view.switch.click()
        self.assertFalse(view.switch.isChecked())
        self.assertTrue(view.problem.isVisibleTo(view))
        self.assertRegex(view.problem.text(), 'Festplatte ist voll|disk is full')


class Paired(unittest.TestCase):
    """A copy of the built service with a throwaway home, paired with a synthetic server."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='lp-')))
        # An installation of its own: the program finds its chooser and interpreter beside itself.
        for folder in ('bin', 'files', 'home', 'run', 'config/lumen-server', 'data', 'cache', 'state', 'ca'):
            (self.root / folder).mkdir(parents=True, mode=0o700)
        self.service = self.root / 'bin/lumen-service'
        shutil.copy2(PROGRAM, self.service)
        interpreter = self.root / 'bin/lumen-python'
        interpreter.write_text('#!' + sys.executable + CHOOSER)
        interpreter.chmod(0o700)
        self.fake = self.root / 'fake.py'
        self.fake.write_text(FAKE)
        self.log = self.root / 'program.log'
        self.env = dict(PATH=os.environ['PATH'], HOME=str(self.root / 'home'),
                        XDG_CONFIG_HOME=str(self.root / 'config'), XDG_RUNTIME_DIR=str(self.root / 'run'),
                        XDG_DATA_HOME=str(self.root / 'data'), XDG_CACHE_HOME=str(self.root / 'cache'),
                        XDG_STATE_HOME=str(self.root / 'state'))
        self.asked = queue.Queue()
        self.replies = {}
        self.polls = []
        self.stop = []
        self.old_server = False
        self.seat_known = True
        self.seen = []  # every request: path, bearer, body, the port it came from
        self.refuse = lambda body: False  # a reply the Server no longer expects
        self.serve()

    def pick(self, body, key):
        """The request this question gets, if one waits."""
        try:
            return self.asked.get(timeout=2)
        except queue.Empty:
            return None

    def serve(self):
        certificates = self.root / 'ca'
        (certificates / 'server.ext').write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,'
                                                'keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n')
        for command in (['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=Programs Fixture CA',
                         '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign',
                         '-keyout', 'ca.key', '-out', 'ca.pem'],
                        ['req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=127.0.0.1', '-keyout', 'server.key',
                         '-out', 'server.csr'],
                        ['x509', '-req', '-days', '1', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
                         '-set_serial', '2', '-extfile', 'server.ext', '-out', 'server.pem']):
            subprocess.run(['openssl', *command], cwd=certificates, check=True, capture_output=True, timeout=20)
        test = self

        class Server(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'  # as a real one: a connection serves the next request too

            def log_message(self, *_): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                key = self.headers['Authorization'].removeprefix('Bearer ')
                test.seen.append((self.path, key, body, self.client_address[1]))
                # The person's own key is taken like the device token; an earlier Server knows no keys.
                if key != TOKEN and (key != SEAT or not test.seat_known):
                    self.send_error(401)
                    return
                if self.path == '/bridge/programs/poll':
                    test.polls.append(body)
                    if test.old_server and 'computer' in body:
                        self.send_error(422)
                        return
                    answer = dict(request=test.pick(body, key))
                    running = body.get('computer', {}).get('running', [])
                    if stop := [job for job in test.stop if job in running]:
                        answer['stop'] = stop
                else:
                    assert self.path == '/bridge/programs/reply', self.path
                    if test.refuse(body):
                        self.send_error(409)
                        return
                    test.replies[body['id']] = body['message']
                    answer = dict(ok=True)
                raw = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificates / 'server.pem', certificates / 'server.key')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Server)
        server.daemon_threads = True
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.05), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        pairing = self.root / 'config/lumen-server/connection.json'
        pairing.write_text(json.dumps(dict(server='https://127.0.0.1:%d' % server.server_port, token=TOKEN,
                                           device_id=DEVICE, ca_file=str(certificates / 'ca.pem'))))
        pairing.chmod(0o600)

    def choose(self, *requests, command='server-programs', script='program_dialog.py'):
        answers = self.root / 'answers.json'
        subprocess.run([str(self.service), command], check=True, timeout=30, capture_output=True,
                       env=dict(self.env, CHOOSE=json.dumps(requests), ANSWERS=str(answers)))
        result = json.loads(answers.read_text())
        self.assertEqual(result['script'], str(self.root / 'files' / script))
        return result['answers']

    def wait(self, condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, 'timed out')
            time.sleep(.02)

    def answer(self, identity):
        self.wait(lambda: identity in self.replies)
        return self.replies.pop(identity)

    def runner(self, **kwargs):
        runner = subprocess.Popen([str(self.service), 'server-programs', 'run'], env=self.env, stdin=subprocess.PIPE,
                                  **kwargs)
        self.addCleanup(lambda: runner.poll() is None and runner.kill())
        self.addCleanup(runner.wait, 10)
        self.addCleanup(runner.stdin.close)
        return runner


@unittest.skipUnless(PROGRAM, 'lumen-service is not built (LUMEN_BIN_DIR)')
class PassThroughTest(Paired):
    def ask(self, identity, message, program=None):
        self.asked.put(dict(id=identity, program=program or self.entry, message=message))

    def call(self, identity, name, rpc=1, **arguments):
        self.ask(identity, dict(jsonrpc='2.0', id=rpc, method='tools/call',
                                params=dict(name=name, arguments=arguments)))

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def started(self):
        return [row['started'] for row in self.records() if 'started' in row]

    def test_requests_reach_one_kept_program_and_every_run_gets_its_own_answer(self):
        text = json.dumps(dict(fake=dict(command=sys.executable, args=[str(self.fake)],
                                         env=dict(LOG=str(self.log), SECRET='synthetic-secret'))))
        _, preview, stored = self.choose(dict(op='preview', text=text), dict(op='confirm'))
        self.assertNotIn('synthetic-secret', json.dumps([preview, stored]))
        self.entry = stored['programs'][0]['id']
        runner = subprocess.Popen([str(self.service), 'server-programs', 'run'], env=self.env, stdin=subprocess.PIPE)
        self.addCleanup(lambda: runner.poll() is None and runner.kill())
        self.wait(lambda: self.polls)
        self.assertEqual(self.polls[0], dict(programs=[dict(id=self.entry, name='fake')]))
        self.assertEqual(self.started(), [], 'a program starts with its first request')

        # Two runs shake hands under the same id; the program is greeted once.
        for run in ('a', 'b'):
            self.ask(run, dict(jsonrpc='2.0', id=0, method='initialize',
                               params=dict(protocolVersion='2025-11-25', capabilities=dict(roots={}),
                                           clientInfo=dict(name=run, version='1'))))
        for run in ('a', 'b'):
            greeting = self.answer(run)
            self.assertEqual((greeting['id'], greeting['result']['serverInfo']['name']), (0, 'fake'))
        methods = [row.get('method') for row in self.records()]
        self.assertEqual(methods.count('initialize'), 1)
        self.assertEqual(methods.count('notifications/initialized'), 1)
        self.assertEqual(next(r for r in self.records() if r.get('method') == 'initialize')['params']['capabilities'], {})
        self.ask('list', dict(jsonrpc='2.0', id='x-1', method='tools/list', params={}))
        listed = self.answer('list')
        self.assertEqual((listed['id'], listed['result']['tools'][0]['name']), ('x-1', 'echo'))

        # Two runs under one id, the first answered last: neither gets the other's answer.
        self.call('slow', 'echo', say='slow', wait=3)
        self.call('quick', 'echo', say='quick')
        self.assertEqual(self.answer('quick')['result']['content'][0]['text'], 'quick')
        self.assertNotIn('slow', self.replies)
        slow = self.answer('slow')
        self.assertEqual((slow['id'], slow['result']['content'][0]['text']), (1, 'slow'))

        self.call('ask', 'ask')
        ping, roots = json.loads(self.answer('ask')['result']['content'][0]['text'])
        self.assertEqual(ping, dict(jsonrpc='2.0', id='p', result={}))
        self.assertEqual((roots['id'], roots['error']['code']), ('r', -32601))

        self.call('where', 'where')
        secret, first, cwd = json.loads(self.answer('where')['result']['content'][0]['text'])
        self.assertEqual((secret, first, cwd),
                         ('synthetic-secret', str(Path(sys.executable).parent), self.env['HOME']))

        self.call('big', 'big')
        big = self.answer('big')
        self.assertTrue(big['result']['isError'])
        # An engine on the newer protocol drops a result that does not say it is complete.
        self.assertEqual(big['result']['resultType'], 'complete')
        self.assertIn('1 MiB', big['result']['content'][0]['text'])
        self.assertLess(len(json.dumps(big)), 2000)

        # A program that ends leaves an unclear call, which is not sent again; the next one starts it anew.
        self.call('die', 'die')
        died = self.answer('die')
        self.assertEqual((died['id'], died['error']['code']), (1, -32000))
        self.call('after', 'echo', say='again')
        self.assertEqual(self.answer('after')['result']['content'][0]['text'], 'again')
        self.assertEqual(len(self.started()), 2)
        calls = [r['params']['name'] for r in self.records() if r.get('method') == 'tools/call']
        self.assertEqual(calls.count('die'), 1)

        self.ask('foreign', dict(jsonrpc='2.0', id=7, method='tools/list'), program='f' * 32)
        foreign = self.answer('foreign')
        self.assertEqual((foreign['id'], foreign['error']['code']), (7, -32600))
        self.assertEqual(len(self.started()), 2)

        # Removing the entry ends the program, tells the server once and refuses what still arrives.
        running = self.started()[-1]
        self.assertTrue(alive(running))
        self.choose(dict(op='remove', id=self.entry))
        self.call('gone', 'echo', say='no')
        self.assertEqual(self.answer('gone')['error']['code'], -32600)
        self.wait(lambda: self.polls[-1] == dict(programs=[]))
        self.wait(lambda: not alive(running))
        count = len(self.polls)
        time.sleep(4)
        self.assertLessEqual(len(self.polls), count + 1)

        # The watcher's end ends the runner and its programs.
        _, _, stored = self.choose(dict(op='preview', text=text), dict(op='confirm'))
        self.entry = stored['programs'][0]['id']
        self.call('last', 'echo', say='back')
        self.answer('last')
        running = self.started()[-1]
        runner.stdin.close()
        runner.wait(timeout=10)
        self.wait(lambda: not alive(running))

    def test_a_program_that_cannot_start_is_a_clear_refusal(self):
        broken = self.root / 'broken'
        broken.write_text('#!/bin/sh\nexit 1\n')
        broken.chmod(0o700)
        _, _, stored = self.choose(dict(op='preview', text=json.dumps(dict(broken=dict(command=str(broken))))),
                                   dict(op='confirm'))
        self.entry = stored['programs'][0]['id']
        runner = subprocess.Popen([str(self.service), 'server-programs', 'run'], env=self.env, stdin=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: runner.poll() is None and runner.kill())
        self.addCleanup(runner.wait, 10)
        self.addCleanup(runner.stdin.close)
        for identity in ('one', 'two'):
            self.ask(identity, dict(jsonrpc='2.0', id=3, method='initialize', params={}))
            answer = self.answer(identity)
            self.assertEqual((answer['id'], answer['error']['code']), (3, -32600))
        self.assertIsNone(runner.poll())


CONVERSATION = '5b1f4c0e-8d3a-4b7e-9a59-0c1d2e3f4a5b'
OTHER = '7c2a5d1f-9e4b-4c8f-8b6a-1d2e3f4a5b6c'
OFF = ('„Lumen darf diesen Rechner benutzen“ ist an diesem Rechner ausgeschaltet. Nichts wurde ausgeführt.')


@unittest.skipUnless(PROGRAM, 'lumen-service is not built (LUMEN_BIN_DIR)')
class ComputerTest(Paired):
    def setUp(self):
        super().setUp()
        manager = self.root / 'manager'
        manager.mkdir()
        for name in ('systemd-run', 'systemctl'):
            (manager / name).write_text('#!' + sys.executable + MANAGER)
            (manager / name).chmod(0o700)
        # Only the stand-ins: no call can reach the user's real systemd.
        self.env['PATH'] = str(manager)
        # No command's unit reaches a real session bus and its power management.
        self.env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + str(self.root / 'no-session-bus')
        self.home = Path(self.env['HOME'])
        self.units = self.root / 'run/units'
        self.addCleanup(self.end_units)
        self.number = 0

    def end_units(self):
        names = [unit.name for unit in self.units.glob('*.service')]
        if names:
            subprocess.run([str(self.root / 'manager/systemctl'), '--user', 'stop', '--', *names], env=self.env, timeout=20)

    def window(self, *requests):
        return self.choose(*requests, command='computer', script='computer_dialog.py')

    def job(self):
        self.number += 1
        return f'{self.number:032x}'

    def send(self, op, job, conversation=CONVERSATION, **fields):
        self.number += 1
        identity = f'exchange-{self.number}'
        self.asked.put(dict(id=identity, computer=dict(op=op, conversation=conversation, job=job, **fields)))
        return identity

    def tell(self, op, job, **fields):
        return self.answer(self.send(op, job, **fields))

    def run_command(self, command, wait=20, **fields):
        job = self.job()
        return job, self.tell('run', job, command=command, wait=wait, **fields)

    def started(self):
        log = self.units / 'started'
        return log.read_text().split() if log.exists() else []

    def folder(self, job):
        return self.root / 'state/lumen/computer' / job

    def test_a_failed_command_listing_stays_unknown_until_a_successful_poll(self):
        self.window(dict(op='on'))
        self.runner()
        job, begun = self.run_command('echo ready; while [ ! -f finish ]; do sleep .05; done', wait=0)
        self.assertTrue(begun['running'])
        self.wait(lambda: any(job in poll.get('computer', {}).get('running', []) for poll in self.polls))
        group = int((self.units / f'lumen-computer-{job}.service').read_text())
        failure = self.units / 'listing-fails'

        def unknown_polls():
            first = len(self.polls)
            # Allow one question already in flight; the following two use the current state.
            self.wait(lambda: len(self.polls) >= first + 3)
            for poll in self.polls[first + 1:]:
                self.assertNotIn('computer', poll, 'an unknown list must not report that the command ended')

        failure.touch()
        self.addCleanup(failure.unlink, missing_ok=True)
        unknown_polls()
        self.assertTrue(alive(group), 'the command still runs while its state cannot be read')
        self.assertFalse((self.folder(job) / 'end.json').exists())

        failure.unlink()
        first = len(self.polls)
        self.wait(lambda: any(job in poll.get('computer', {}).get('running', []) for poll in self.polls[first:]))
        failure.touch()
        (self.home / 'finish').touch()
        self.wait(lambda: not alive(group) and (self.folder(job) / 'end.json').exists())
        unknown_polls()  # Even an ended command is unknown until the manager can be asked again.

        first = len(self.polls)
        failure.unlink()
        finished = dict(programs=[], computer=dict(running=[]))
        self.wait(lambda: self.polls[first:].count(finished) >= 2)
        self.assertEqual(json.loads((self.folder(job) / 'end.json').read_text()), dict(exit_code=0, stopped=False))
        self.assertEqual(len(self.started()), 1)

    def test_a_command_listing_that_cannot_start_is_not_an_empty_list(self):
        self.window(dict(op='on'))
        text = json.dumps(dict(fake=dict(command=sys.executable, args=[str(self.fake)], env=dict(LOG=str(self.log)))))
        _, _, stored = self.choose(dict(op='preview', text=text), dict(op='confirm'))
        entry = stored['programs'][0]['id']
        offered = [dict(id=entry, name='fake')]
        manager = self.root / 'manager/systemctl'
        manager.chmod(0o600)
        self.addCleanup(manager.chmod, 0o700)
        self.runner()
        self.wait(lambda: len(self.polls) >= 2)
        self.assertTrue(all(poll == dict(programs=offered) for poll in self.polls), self.polls)
        self.asked.put(dict(id='list', program=entry, message=dict(jsonrpc='2.0', id=1, method='tools/list', params={})))
        self.assertEqual(self.answer('list')['result']['tools'][0]['name'], 'echo')
        first = len(self.polls)
        manager.chmod(0o700)
        self.wait(lambda: dict(programs=offered, computer=dict(running=[])) in self.polls[first:])

    def test_the_switch_is_off_until_the_window_turns_it_on_and_off_again(self):
        first, on, off = self.window(dict(op='on'), dict(op='off'))
        self.assertEqual([first['enabled'], on['enabled'], off['enabled']], [False, True, False])
        self.assertFalse((self.root / 'config/lumen-server/computer.json').exists())
        grants = self.root / 'config/lumen-server/folder-grants.sqlite3'
        grants.write_bytes(b'earlier folder grants')
        self.runner()
        time.sleep(1)
        self.assertEqual(self.polls, [], 'switched off and without programs nothing is asked')
        self.assertFalse(grants.exists(), 'folder grants of earlier versions are discarded')
        self.window(dict(op='on'))
        self.wait(lambda: self.polls)
        self.assertEqual(self.polls[0], dict(programs=[], computer=dict(running=[])))
        self.window(dict(op='off'))
        refused = self.tell('run', self.job(), command='touch ran', wait=1)
        self.assertEqual(refused, dict(error=OFF))
        self.assertEqual(self.started(), [])
        self.assertFalse((self.home / 'ran').exists())
        # The Server learns it once, then nothing is asked.
        self.wait(lambda: self.polls[-1] == dict(programs=[]))
        count = len(self.polls)
        time.sleep(4)
        self.assertLessEqual(len(self.polls), count + 1)

    def test_a_command_runs_in_the_persons_shell_once_and_survives_the_connection(self):
        self.window(dict(op='on'))
        (self.home / '.local/bin').mkdir(parents=True)
        tool = self.home / '.local/bin/meins'
        tool.write_text('#!/bin/sh\necho mein-programm\n')
        tool.chmod(0o700)
        (self.home / 'eigene').mkdir()
        (self.home / '.bash_profile').write_text('export PATH="$HOME/eigene:$PATH"\n')
        runner = self.runner()
        job, done = self.run_command('cd /; cd; pwd; meins; echo "$PATH"; echo err >&2; cat; echo once >> count; exit 3')
        self.assertEqual((done['id'], done['exit_code'], done['running'], done['more']), (job, 3, False, False))
        home, tool_said, path, error = done['output'].splitlines()
        self.assertEqual((home, tool_said, error), (str(self.home), 'mein-programm', 'err'))
        self.assertIn(str(self.home / 'eigene'), path.split(':'))
        self.assertIn(str(self.home / '.local/bin'), path.split(':'))
        self.assertIn(str(self.root / 'bin'), path.split(':'), 'lumen-document beside the service is found')
        self.assertNotIn('interrupted', done)
        self.assertEqual(done['offset'], len(done['output'].encode()))
        # The same tool call again starts nothing and answers the same.
        self.assertEqual(self.tell('run', job, command='echo once >> count', wait=5), done)
        self.assertEqual((self.home / 'count').read_text(), 'once\n')
        self.assertEqual(len(self.started()), 1)

        # A long command: its wait holds up nothing else, and the poll names it.
        slow = self.job()
        waiting = self.send('run', slow, command='echo begun; sleep 2; echo ended', wait=20)
        _, quick = self.run_command('echo quick')
        self.assertEqual((quick['exit_code'], quick['output']), (0, 'quick\n'))
        self.assertNotIn(waiting, self.replies)
        self.wait(lambda: slow in self.polls[-1]['computer']['running'])
        self.assertEqual(self.answer(waiting)['output'], 'begun\nended\n')

        # The connection restarts while a command runs: it goes on and is not started again.
        long, begun = self.run_command('echo $$ > shell; sleep 30; echo late', wait=1)
        self.assertEqual((begun['exit_code'], begun['running']), (None, True))
        runner.stdin.close()
        runner.wait(timeout=10)
        self.assertTrue(alive(int((self.home / 'shell').read_text())))
        # The synthetic server holds the ended connection's question for two seconds more and would hand it
        # the next request.
        time.sleep(2.2)
        self.runner()
        again = self.tell('run', long, command='echo $$ > shell; sleep 30; echo late', wait=0)
        self.assertEqual((again['exit_code'], again['running']), (None, True))
        self.assertEqual(len(self.started()), 4)
        stopped = self.tell('stop', long)
        self.assertEqual((stopped['id'], stopped['stopped']), (long, True))
        self.assertNotEqual(stopped['exit_code'], 0)
        after = self.tell('status', long, offset=None, wait=0)
        self.assertNotEqual(after['exit_code'], 0)
        self.assertIn('gestoppt', after['interrupted'])
        self.assertFalse(after['running'])
        self.assertNotIn('late', after['output'])

        listed = self.tell('status', '', offset=None, wait=0)
        self.assertEqual([p['id'] for p in listed['processes']], [job, slow, quick['id'], long])
        self.assertEqual(listed['older_not_shown'], 0)
        self.assertIn('interrupted', listed['processes'][-1])
        # Another conversation sees none of it.
        self.assertEqual(self.answer(self.send('status', '', conversation=OTHER))['processes'], [])
        for op, fields in (('status', {}), ('stop', {}), ('run', dict(command='true', wait=0))):
            foreign = self.answer(self.send(op, long, conversation=OTHER, **fields))
            self.assertEqual(foreign, dict(error='Diesen Befehl kennt der Rechner nicht.'))
        self.assertEqual(self.tell('status', 'f' * 32), dict(error='Diesen Befehl kennt der Rechner nicht.'))
        self.assertIn('error', self.tell('run', '../escape', command='true'))

    def test_stopped_or_lost_commands_are_never_a_success(self):
        self.window(dict(op='on'))
        self.runner()
        trap = 'trap "exit 0" TERM; echo ready; sleep 30 & wait'
        # Stopped by the tool, although the command itself turns the stop into exit 0.
        job, begun = self.run_command(trap, wait=1)
        self.assertEqual(begun['running'], True)
        self.assertEqual(self.tell('stop', job), dict(id=job, stopped=True, exit_code=None))
        after = self.tell('status', job)
        self.assertEqual((after['exit_code'], after['running']), (None, False))
        self.assertIn('gestoppt', after['interrupted'])

        # Cancelled: the Server names it in the poll's answer.
        job, _ = self.run_command(trap, wait=1)
        self.stop.append(job)
        self.wait(lambda: (self.folder(job) / 'end.json').exists())
        after = self.tell('status', job, wait=5)
        self.assertIsNone(after['exit_code'])
        self.assertIn('abgebrochen', after['interrupted'])

        # Lost without a receipt, as after a power cut.
        job, _ = self.run_command('sleep 30', wait=1)
        group = int((self.units / f'lumen-computer-{job}.service').read_text())
        os.killpg(group, 9)
        after = self.tell('status', job, wait=5)
        self.assertEqual((after['exit_code'], after['running']), (None, False))
        self.assertIn('unbekannt', after['interrupted'])
        count = len(self.started())
        self.assertEqual(self.tell('run', job, command='sleep 30', wait=0)['exit_code'], None)
        self.assertEqual(len(self.started()), count, 'nothing starts again by itself')

        # What the command leaves running keeps the unit up; the shell's own end counts.
        job, done = self.run_command('sleep 30 & echo left', wait=10)
        self.assertEqual((done['exit_code'], done['running'], done['output']), (0, True, 'left\n'))

        # The window shows what runs and stops it; turning the switch off ends the rest at once.
        window_job, _ = self.run_command('sleep 30', wait=0)
        first, stopped = self.window(dict(op='stop', id=window_job))
        self.assertEqual([c['id'] for c in first['commands']], [job, window_job])
        self.assertEqual([c['id'] for c in stopped['commands']], [job])
        self.assertIn('am Rechner', self.tell('status', window_job)['interrupted'])
        switch_job, _ = self.run_command('echo begun; sleep 30; echo late', wait=1)
        pending = self.send('status', switch_job, wait=60)
        time.sleep(1)
        _, off = self.window(dict(op='off'))
        self.assertEqual((off['enabled'], off['commands']), (False, []))
        answer = self.answer(pending)
        self.assertEqual(answer['exit_code'] == 0, False)
        self.assertIn('ausgeschaltet', answer['interrupted'])
        self.assertEqual(self.tell('status', switch_job), dict(error=OFF))
        end = json.loads((self.folder(job) / 'end.json').read_text())
        self.assertEqual(end, dict(exit_code=0, stopped=False), 'an ended command keeps its receipt')

    @unittest.skipUnless(os.environ.get('DBUS_SESSION_BUS_ADDRESS'), 'no private bus (scripts/test-desktop.sh)')
    def test_the_computer_does_not_go_to_sleep_by_itself_while_a_command_runs(self):
        self.env['DBUS_SESSION_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
        screen = self.root / 'screen-locked'
        power = subprocess.Popen([sys.executable, '-c', POWER, str(screen)], env=dict(os.environ, **self.env),
                                 stdout=subprocess.PIPE, text=True)
        # Last in, first out: the stand-in ends before its output closes, which the reading thread holds.
        self.addCleanup(power.stdout.close)
        self.addCleanup(power.wait, 10)
        self.addCleanup(power.kill)
        said = queue.Queue()
        threading.Thread(target=lambda: [said.put(line.strip()) for line in power.stdout], daemon=True).start()
        self.assertEqual(said.get(timeout=20), 'ready')
        self.window(dict(op='on'))
        self.runner()
        time.sleep(1)
        self.assertTrue(said.empty(), 'the connection alone holds nothing')

        def next_said(count):
            return [said.get(timeout=20) for _ in range(count)]

        # The screen stays open: looked at before and after, nothing else is said to KDE.
        job, _ = self.run_command('sleep 3', wait=0)
        self.assertEqual(next_said(2), ['held Lumen', 'screen asked'])
        time.sleep(1)
        self.assertTrue(said.empty(), 'held while the command runs')
        self.assertEqual(next_said(2), ['screen asked', 'released'])
        self.assertEqual(self.tell('status', job, wait=5)['exit_code'], 0)

        # The screen locks while the command runs: the request is given back, then activity is reported once.
        self.run_command('sleep 3', wait=0)
        self.assertEqual(next_said(2), ['held Lumen', 'screen asked'])
        screen.touch()
        self.assertEqual(next_said(4), ['screen asked', 'given back 1', 'activity', 'released'])

        # Locked from the start: KDE starts the time to sleep anew by itself, so nothing lights the screen.
        self.run_command('sleep 1', wait=0)
        self.assertEqual(next_said(3), ['held Lumen', 'screen asked', 'released'])
        screen.unlink()

        # What the command leaves running counts as running: the hold stays until that ends too.
        job, done = self.run_command('sleep 30 & ls -l /proc/self/fd', wait=10)
        self.assertEqual(done['running'], True)
        self.assertEqual(next_said(2), ['held Lumen', 'screen asked'])
        time.sleep(1)
        self.assertTrue(said.empty())
        self.assertTrue(self.tell('stop', job)['stopped'])
        self.assertEqual(next_said(2), ['screen asked', 'released'])

    def test_old_finished_commands_go_with_the_next_one(self):
        self.window(dict(op='on'))
        self.runner()
        old, _ = self.run_command('echo old')
        running, _ = self.run_command('sleep 30', wait=0)
        fresh, _ = self.run_command('echo fresh')
        long_ago = time.time() - 31 * 24 * 3600
        for job in (old, running):
            for path in (*self.folder(job).iterdir(), self.folder(job)):
                os.utime(path, (long_ago, long_ago))
        # Looking and listing remove nothing.
        self.assertEqual(self.tell('status', old)['output'], 'old\n')
        self.assertTrue(self.folder(old).exists())
        self.run_command('true')
        self.assertFalse(self.folder(old).exists())
        self.assertTrue(self.folder(running).exists() and self.folder(fresh).exists())
        self.assertEqual(self.tell('status', old), dict(error='Diesen Befehl kennt der Rechner nicht.'))
        self.assertTrue(self.tell('stop', running)['stopped'])

    def test_a_full_disk_still_runs_commands_and_says_why_the_switch_stays_off(self):
        # Folders that take nothing new stand in for the full disk; what is there stays readable.
        config, jobs = self.root / 'config/lumen-server', self.root / 'state/lumen/computer'
        self.addCleanup(config.chmod, 0o700)
        config.chmod(0o500)
        _, refused = self.window(dict(op='on'))
        self.assertEqual((refused['enabled'], refused['problem']), (False, 'unsaved'))
        config.chmod(0o700)
        self.window(dict(op='on'))
        jobs.mkdir(parents=True, exist_ok=True)
        self.addCleanup(jobs.chmod, 0o700)
        jobs.chmod(0o500)
        self.runner()
        job, done = self.run_command('echo once >> count; echo freed')
        self.assertEqual((done.get('exit_code'), done.get('output')), (0, 'freed\n'), done)
        self.assertEqual(self.tell('run', job, command='echo once >> count; echo freed', wait=5), done)
        self.assertEqual((self.home / 'count').read_text(), 'once\n')
        self.assertTrue((self.root / 'run/lumen/computer' / job / 'end.json').exists())
        long, _ = self.run_command('sleep 30', wait=1)
        _, listed = self.window(dict(op='list'))
        self.assertEqual([(c['id'], c['command']) for c in listed['commands']], [(long, 'sleep 30')])
        self.assertTrue(self.tell('stop', long)['stopped'])
        self.assertIn('gestoppt', self.tell('status', long)['interrupted'])
        self.assertEqual([p['id'] for p in self.tell('status', '')['processes']], [job, long])

    def test_an_earlier_server_keeps_the_programs_and_is_not_asked_about_the_computer(self):
        self.old_server = True
        self.window(dict(op='on'))
        text = json.dumps(dict(fake=dict(command=sys.executable, args=[str(self.fake)], env=dict(LOG=str(self.log)))))
        _, _, stored = self.choose(dict(op='preview', text=text), dict(op='confirm'))
        entry = stored['programs'][0]['id']
        self.runner()
        self.asked.put(dict(id='list', program=entry, message=dict(jsonrpc='2.0', id=1, method='tools/list', params={})))
        self.assertEqual(self.answer('list')['result']['tools'][0]['name'], 'echo')
        self.assertEqual(sum('computer' in poll for poll in self.polls), 1)
        self.assertEqual(self.polls[1], dict(programs=[dict(id=entry, name='fake')]))


# Stands in for KDE's power management and screen locker on a private bus: says who asked what, and when that one left.
# The screen counts as locked while the file named as argument exists.
POWER = r'''
import os, sys
from gi.repository import Gio, GLib
NAME, SCREEN = 'org.freedesktop.PowerManagement.Inhibit', 'org.freedesktop.ScreenSaver'
def node(name, *methods):
    inside = ''.join('<method name="%s">%s</method>' % (method, ''.join(
        '<arg type="%s" direction="%s"/>' % (kind, way) for way, kind in args)) for method, args in methods)
    return Gio.DBusNodeInfo.new_for_xml('<node><interface name="%s">%s</interface></node>' % (name, inside)).interfaces[0]
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def called(connection, sender, path, interface, method, parameters, invocation):
    answer = None
    if method == 'Inhibit':
        print('held', parameters.unpack()[0], flush=True)
        def left(*signal):
            if signal[5].unpack()[2] == '':
                print('released', flush=True)
                bus.signal_unsubscribe(watch[0])
        watch = [bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', None, sender,
                                      Gio.DBusSignalFlags.NONE, left)]
        answer = GLib.Variant('(u)', (1,))
    elif method == 'UnInhibit':
        print('given back', parameters.unpack()[0], flush=True)
    elif method == 'GetActive':
        print('screen asked', flush=True)
        answer = GLib.Variant('(b)', (os.path.exists(sys.argv[1]),))
    else:
        print('activity', flush=True)
    invocation.return_value(answer)
bus.register_object('/org/freedesktop/PowerManagement/Inhibit', node(
    NAME, ('Inhibit', [('in', 's'), ('in', 's'), ('out', 'u')]), ('UnInhibit', [('in', 'u')])), called, None, None)
bus.register_object('/ScreenSaver', node(
    SCREEN, ('GetActive', [('out', 'b')]), ('SimulateUserActivity', [])), called, None, None)
owned = []
def own(*_):
    owned.append(True)
    if len(owned) == 2:
        print('ready', flush=True)
for name in (NAME, SCREEN):
    Gio.bus_own_name_on_connection(bus, name, Gio.BusNameOwnerFlags.NONE, own, None)
GLib.MainLoop().run()
'''


class WatcherTest(unittest.TestCase):
    def test_the_connection_watcher_keeps_one_runner(self):
        from unittest.mock import patch
        import lumen_connect as client
        child = type('Child', (), dict(poll=lambda self: None))()
        with patch.object(client.lumen_service, 'program', return_value='/synthetic/lumen-service'), \
                patch.object(client.subprocess, 'Popen', return_value=child) as start:
            running = client.serve_programs(None)
            self.assertIs(client.serve_programs(running), child)
        self.assertEqual(start.call_count, 1)
        self.assertEqual(start.call_args.args[0], ['/synthetic/lumen-service', 'server-programs', 'run'])
        self.assertEqual(start.call_args.kwargs['stdin'], subprocess.PIPE)

    def test_watch_ends_quietly_when_the_pairing_goes_away(self):
        from unittest.mock import patch
        import lumen_connect as client
        for present in (False, True):
            with self.subTest(present=present), patch.object(sys, 'argv', ['lumen-connect', 'watch']), \
                    patch.object(client, 'sync_data') as sync, patch.object(client, 'serve_programs'), \
                    patch.object(client, 'report_inventory'), patch.object(client, 'watch_notices'), \
                    patch.object(client, 'desktop_requests') as requests, patch('sys.stderr') as err, \
                    patch.object(client.time, 'sleep', side_effect=AssertionError('retry after disconnect')), \
                    patch.object(client.lumen_service, 'ask') as read, patch.object(client, 'synchronize') as synchronize:
                read.return_value = dict(pairing='{}' if present else None)
                synchronize.side_effect = lambda _: read.return_value.update(pairing=None)
                client.main()
                self.assertEqual(sync.call_count, int(present))
                requests.assert_not_called()
                err.write.assert_not_called()

    def test_a_full_disk_keeps_the_connection_and_a_revoked_pairing_turns_the_computer_off(self):
        import sqlite3
        import urllib.error
        from unittest.mock import patch
        import lumen_connect as client
        full = sqlite3.OperationalError('database or disk is full')
        revoked = urllib.error.HTTPError('https://lumen.example.test', 401, 'revoked', None, None)
        self.addCleanup(revoked.close)
        with patch.object(sys, 'argv', ['lumen-connect', 'watch']), patch.object(client, 'read_config', return_value={}), \
                patch.object(client, 'sync_data'), patch.object(client, 'serve_programs'), \
                patch.object(client, 'report_inventory'), patch.object(client.time, 'sleep'), \
                patch.object(client, 'synchronize', side_effect=[full, revoked]) as synchronize, \
                patch.object(client, 'desktop_requests', side_effect=full), \
                patch.object(client, 'stop_computer') as stop:
            client.main()
        self.assertEqual(synchronize.call_count, 2, 'the full disk did not end the watcher')
        stop.assert_called_once_with()

    def test_a_refused_synchronization_turns_the_computer_off_before_the_pairing_goes(self):
        import urllib.error
        from unittest.mock import patch
        import lumen_connect as client
        config = dict(server='https://lumen.example.test', device_id=DEVICE, token=TOKEN)
        revoked = urllib.error.HTTPError(config['server'], 401, 'revoked', None, None)
        self.addCleanup(revoked.close)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'connection.json'
            stopped = []
            with patch.object(client, 'ROOT', Path(temp)), patch.object(client, 'CONFIG', path), \
                    patch.object(client, 'DEFAULT_CONFIG', path), patch.object(client, 'request', side_effect=revoked), \
                    patch.object(client, 'read_config', lambda: json.loads(path.read_text())), \
                    patch.object(client, 'stop_computer', lambda: stopped.append(path.exists())):
                client.save_private(path, json.dumps(config))
                with self.assertRaises(urllib.error.HTTPError):
                    client.synchronize(config)
                self.assertEqual((stopped, path.exists()), ([True], False))
                # A connector profile of its own is another pairing: the computer is not its to turn off.
                client.save_private(path, json.dumps(config))
                with patch.object(client, 'DEFAULT_CONFIG', Path(temp) / 'other.json'), \
                        self.assertRaises(urllib.error.HTTPError):
                    client.synchronize(config)
                self.assertEqual(stopped, [True])


if __name__ == '__main__':
    unittest.main()
