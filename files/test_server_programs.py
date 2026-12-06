"""The programs a person enters for Lumen: the local chooser, and the built service passing a server's requests
to a program (native/service/src/programs.rs) against a synthetic HTTPS server and a synthetic MCP program. A
throwaway home; no real server, service or program."""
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


@unittest.skipUnless(PROGRAM, 'lumen-service is not built (LUMEN_BIN_DIR)')
class PassThroughTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='lp-')))
        # An installation of its own: the program finds its chooser and interpreter beside itself.
        for folder in ('bin', 'files', 'home', 'run', 'config/lumen-server', 'ca'):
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
                        XDG_CONFIG_HOME=str(self.root / 'config'), XDG_RUNTIME_DIR=str(self.root / 'run'))
        self.asked = queue.Queue()
        self.replies = {}
        self.polls = []
        self.serve()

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
            def log_message(self, *_): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.headers['Authorization'] != 'Bearer ' + TOKEN:
                    self.send_error(401)
                    return
                if self.path == '/bridge/programs/poll':
                    test.polls.append(body)
                    try:
                        answer = dict(request=test.asked.get(timeout=2))
                    except queue.Empty:
                        answer = dict(request=None)
                else:
                    assert self.path == '/bridge/programs/reply', self.path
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

    def test_the_folder_chooser_talks_through_the_same_pipes(self):
        folders = dict(command='shared-folders', script='folder_grant_dialog.py')
        first, selected, removed = self.choose(dict(op='select', path=str(self.root / 'missing')),
                                               dict(op='revoke', id='unknown'), **folders)
        self.assertEqual((first, list(selected), removed), ([], ['error'], []))
        # Nothing can be confirmed that was not selected: the list ends the chooser.
        with self.assertRaises(subprocess.CalledProcessError):
            self.choose(dict(op='confirm'), **folders)

    def wait(self, condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, 'timed out')
            time.sleep(.02)

    def ask(self, identity, message, program=None):
        self.asked.put(dict(id=identity, program=program or self.entry, message=message))

    def answer(self, identity):
        self.wait(lambda: identity in self.replies)
        return self.replies.pop(identity)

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


if __name__ == '__main__':
    unittest.main()
