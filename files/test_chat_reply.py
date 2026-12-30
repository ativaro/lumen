"""Answering a chat message from its notification: the real `lumen-service chat-notices` between a stand-in
notification service on the private bus and a stand-in Lumen Server."""
import html
import json
import os
import queue
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from gi.repository import Gio, GLib

import chat_reply
import lumen_connect
import lumen_notifications
from server_app_session import AppSession, Binding

NAME = 'org.freedesktop.Notifications'
PATH = '/org/freedesktop/Notifications'
XML = '''<node><interface name="org.freedesktop.Notifications">
<method name="GetCapabilities"><arg direction="out" type="as"/></method>
<method name="Notify"><arg direction="in" type="s"/><arg direction="in" type="u"/><arg direction="in" type="s"/>
<arg direction="in" type="s"/><arg direction="in" type="s"/><arg direction="in" type="as"/>
<arg direction="in" type="a{sv}"/><arg direction="in" type="i"/><arg direction="out" type="u"/></method>
<method name="CloseNotification"><arg direction="in" type="u"/></method></interface></node>'''


def bus():
    return Gio.DBusConnection.new_for_address_sync(
        os.environ['DBUS_SESSION_BUS_ADDRESS'],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


class Desktop:
    """The session's notification service: keeps what it is shown and answers as a person would."""

    def __init__(self):
        self.capabilities, self.shown, self.closed, self.last = [], queue.Queue(), [], 0
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        assert self.ready.wait(10)

    def _run(self):
        context = GLib.MainContext()
        context.push_thread_default()
        self.connection = bus()
        self.connection.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], self._call)
        # Takes the name over from an earlier one, as a restarted desktop does.
        self.connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                  'RequestName', GLib.Variant('(su)', (NAME, 1 | 2 | 4)), None, 0, 5000, None)
        self.loop = GLib.MainLoop(context)
        self.ready.set()
        self.loop.run()

    def _call(self, connection, sender, path, interface, method, parameters, invocation):
        if method == 'GetCapabilities':
            invocation.return_value(GLib.Variant('(as)', (self.capabilities,)))
        elif method == 'Notify':
            app, replaces, icon, summary, body, actions, hints, timeout = parameters.unpack()
            self.last += 0 if replaces else 1
            number = replaces or self.last
            shown = self.shown  # an ending program is gone once it has its answer, and the next test has its own queue
            invocation.return_value(GLib.Variant('(u)', (number,)))
            shown.put(SimpleNamespace(number=number, sender=sender, app=app, summary=summary, body=body,
                                      actions=actions, hints=hints, replaces=replaces))
        else:
            self.closed.append(parameters.unpack()[0])
            invocation.return_value(None)

    def signal(self, shown, member, text, connection=None):
        (connection or self.connection).emit_signal(shown.sender, PATH, NAME, member,
                                                    GLib.Variant('(us)', (shown.number, text)))
        (connection or self.connection).flush_sync(None)


class Server:
    """The part of Lumen Server a chat window uses, with its rule of one session per device and app."""

    def __init__(self, root):
        cert, key, leaf = root / 'ca.pem', root / 'key.pem', root / 'leaf.pem'
        (root / 'leaf.ext').write_text('basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n'
                                       'extendedKeyUsage=serverAuth\nauthorityKeyIdentifier=keyid\n')
        for command in (['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=Fixture CA', '-days', '1',
                         '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign',
                         '-out', str(cert), '-keyout', str(root / 'ca.key')],
                        ['req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
                         '-out', str(root / 'leaf.csr'), '-keyout', str(key)],
                        ['x509', '-req', '-days', '1', '-in', str(root / 'leaf.csr'), '-CA', str(cert), '-CAkey',
                         str(root / 'ca.key'), '-set_serial', '2', '-extfile', str(root / 'leaf.ext'), '-out', str(leaf)]):
            subprocess.run(['openssl', *command], check=True, capture_output=True)
        self.ca = str(cert)
        self.account, self.device, self.chat = str(uuid4()), str(uuid4()), str(uuid4())
        self.reset()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.handle(self)

            do_POST = do_GET

        self.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(leaf, key)
        self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.origin = f'https://127.0.0.1:{self.http.server_port}'
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def reset(self):
        self.rights, self.answers, self.old, self.down = ['chat', 'notifications'], [], False, 0
        self.release = threading.Event()
        self.posts, self.sessions, self.cookie = [], 0, ''

    def handle(self, request):
        body = json.loads(request.rfile.read(int(request.headers.get('Content-Length', '0'))) or b'{}')
        status, data, cookie = 200, {}, ''
        current = self.cookie and f'lumen_session={self.cookie}' in request.headers.get('Cookie', '')
        if request.path == '/bridge/me':
            status = self.down or 200
            data = dict(id=self.account, device_id=self.device, capabilities=self.rights)
        elif request.path == '/bridge/apps/session-ticket':
            data = dict(ticket='t' * 43, expires=(datetime.now(timezone.utc) + timedelta(seconds=29)).isoformat())
        elif request.path == '/api/auth/desktop/exchange':
            self.sessions += 1
            cookie = self.cookie = str(self.sessions).rjust(43, 'c')
            data = dict(user_id=self.account, device_id=self.device, app='chat', access='read_write', csrf=cookie,
                        expires=(datetime.now(timezone.utc) + timedelta(seconds=899)).isoformat())
        elif request.path == '/api/me':
            status = 200 if current else 401
            data = dict(user=dict(id=self.account, device_id=self.device, desktop_app='chat', device_kind='desktop',
                                  capabilities=self.rights, admin=False, csrf=self.cookie))
        elif request.path == f'/api/chats/{self.chat}/messages':
            self.posts.append(dict(body=body, session=request.headers.get('Cookie', '').rsplit('=', 1)[-1]))
            answer = self.answers.pop(0) if self.answers else 200
            if answer == 'hold':
                self.release.wait(30)
                answer = 200
            if not current:
                status = 401
            elif answer == 'drop':
                request.close_connection = True
                return
            elif self.old and 'ask_alone' in body:
                status = 422  # an unknown field refuses the whole request
            else:
                status = answer
            data = dict(task='t') if body.get('ask_alone') else dict(seq=len(self.posts))
        else:
            status = 404
        raw = json.dumps(data).encode()
        request.send_response(status)
        request.send_header('Content-Type', 'application/json')
        request.send_header('Content-Length', str(len(raw)))
        if cookie:
            request.send_header('Set-Cookie',
                                f'lumen_session={cookie}; Path=/; Max-Age=900; Secure; HttpOnly; SameSite=Strict')
        request.end_headers()
        request.wfile.write(raw)


class ChatReplyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Never beside a desktop: only in a throwaway profile on a private bus, with programs built for the tests.
        if not os.environ.get('LUMEN_BIN_DIR') or '/run/user/' in os.environ.get('DBUS_SESSION_BUS_ADDRESS', '/run/user/'):
            raise unittest.SkipTest('Needs the throwaway profile of scripts/test-desktop.sh')
        owned = bus().call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'NameHasOwner',
                                GLib.Variant('(s)', (NAME,)), None, 0, 5000, None).unpack()[0]
        if owned:
            raise unittest.SkipTest('Needs a private session bus')
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.server = Server(Path(temp.name))
        cls.addClassCleanup(cls.server.http.shutdown)
        cls.desktop = Desktop()
        cls.addClassCleanup(cls.desktop.loop.quit)

    def setUp(self):
        self.server.reset()
        self.desktop.capabilities = ['actions', 'body', 'body-markup', 'inline-reply']
        self.desktop.shown, self.desktop.closed = queue.Queue(), []
        self.config = dict(server=self.server.origin, device_id=self.server.device, token='native-only-fixture',
                           ca_file=self.server.ca)
        self.pairing = patch('lumen_connect.read_config', lambda path=None: dict(self.config))
        self.pairing.start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self.end_child)

    def end_child(self):
        child, chat_reply._child = chat_reply._child, None
        if child:
            child.stdin.close()
            child.wait(timeout=10)

    def show(self, identity='a' * 64, title='Neue Nachricht von Mira', body='', place='7'):
        target = f'chat:{self.server.account}/{self.server.chat}/{place}'
        self.assertTrue(chat_reply.show(identity, target, title, body))
        return self.next_shown()

    def next_shown(self):
        return self.desktop.shown.get(timeout=15)

    def reply(self, shown, text):
        self.desktop.signal(shown, 'NotificationReplied', text)

    def posted(self, count, seconds=20):
        end = time.monotonic() + seconds
        while len(self.server.posts) < count and time.monotonic() < end:
            time.sleep(.02)
        self.assertEqual(len(self.server.posts), count, self.server.posts)
        return self.server.posts

    def quiet(self, count):
        """Nothing more goes out and no further notification appears."""
        time.sleep(1.5)
        self.assertEqual(len(self.server.posts), count, self.server.posts)
        self.assertTrue(self.desktop.shown.empty(), 'a notification appeared')

    def test_the_field_is_offered_only_where_the_service_has_one(self):
        shown = self.show(title='Mira hat dich in „A & B“ erwähnt', body='Von <Mira>')
        self.assertEqual(shown.actions, ['default', 'Öffnen', 'inline-reply', 'Antworten'])
        self.assertEqual((shown.app, shown.summary), ('Lumen Server', 'Mira hat dich in „A & B“ erwähnt'))
        self.assertEqual(shown.body, 'Von &lt;Mira&gt;')
        self.assertEqual(shown.hints['x-lumen-id'], 'a' * 64)
        self.assertEqual(shown.hints['x-kde-reply-placeholder-text'], 'Antwort schreiben …')
        again = self.show()  # the chat's next message takes the place of the earlier notification
        self.assertEqual(again.replaces, shown.number)
        self.desktop.capabilities = ['actions', 'body']
        plain = self.show(identity='b' * 64, body='Von Mira')
        self.assertEqual(plain.actions, ['default', 'Öffnen'])
        # Without a field it says no more than any other Lumen notification.
        self.assertEqual((plain.summary, plain.body),
                         ('Lumen Server', 'Eine neue Meldung ist in Lumen Notification bereit.'))
        self.reply(plain, 'ungefragt')
        self.quiet(0)
        # Opening goes the popup's way, from a unit as a unit of its own (with the user manager's display).
        for unit in (False, True):
            with patch.object(chat_reply.lumen_service, 'unit', return_value=unit), \
                    patch.object(chat_reply.lumen_service.shutil, 'which', return_value='/usr/bin/systemd-run'), \
                    patch.object(chat_reply.subprocess, 'Popen') as popen:
                self.desktop.signal(plain, 'ActionInvoked', 'default')
                end = time.monotonic() + 10
                while not popen.called and time.monotonic() < end:
                    time.sleep(.02)
                command = popen.call_args.args[0]
            self.assertEqual(command[0] == 'systemd-run', unit)
            self.assertEqual(command[-4:], ['--notification-action', 'open', '--notification-id', 'b' * 64])
            self.assertTrue(Path(command[-5]).is_file())

    def test_a_reply_goes_into_its_chat_once(self):
        shown = self.show()
        forged = bus()
        self.desktop.signal(shown, 'NotificationReplied', 'von anderswo', forged)
        self.quiet(0)
        self.reply(shown, '  ok \n')
        first = self.posted(1)[0]['body']
        self.assertEqual(sorted(first), ['key', 'reply_to', 'text'])
        self.assertEqual((first['text'], first['reply_to']), ('ok', None))
        self.reply(shown, 'ok')  # delivered twice: the same key, so the Server keeps one message
        self.assertEqual(self.posted(2)[1]['body'], first)
        self.reply(self.show(), 'ok')  # the same words under the next notification are another message
        self.assertNotEqual(self.posted(3)[2]['body']['key'], first['key'])
        self.quiet(3)

    def test_a_reply_quotes_the_message_it_answers(self):
        """So it lands where it was asked: the Server keeps what answers a message of a thread in that thread. A question
        for Lumen alone may quote nothing."""
        asked = str(uuid4())
        self.reply(self.show(place=asked), 'ja')
        self.assertEqual(self.posted(1)[0]['body']['reply_to'], asked)
        self.reply(self.show(place=asked), '@Lumen wann?')
        self.assertIsNone(self.posted(2)[1]['body']['reply_to'])
        self.quiet(2)

    def failure(self, text, reason):
        """The notification that says why, with the words; and the card that keeps them."""
        card = self.next_shown()
        self.assertEqual(card.summary, 'Antwort nicht gesendet')
        body = html.unescape(card.body)  # the service of this test takes markup, so the words come escaped
        self.assertIn(reason, body)
        self.assertIn(text, body)
        self.assertNotIn('inline-reply', card.actions)
        kept = [row for row in lumen_notifications.snapshot(wake=False)['items'] if row['id'] == card.hints['x-lumen-id']]
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0]['title'], kept[0]['kind']), ('Antwort nicht gesendet', 'problem'))
        self.assertIn(text, kept[0]['body'])
        self.assertTrue(kept[0]['target'].startswith('lumen:'))
        return card

    def test_lumen_is_asked_alone_and_an_old_server_never_takes_it_for_everyone(self):
        self.reply(self.show(), '@Lumen wann?')
        self.assertIs(self.posted(1)[0]['body']['ask_alone'], True)
        self.quiet(1)
        self.server.old = True
        self.reply(self.show(), '@lumen und morgen?')
        self.posted(2)
        self.failure('@lumen und morgen?', 'Aktualisiere den Lumen Server')
        self.quiet(2)
        self.assertTrue(all(post['body']['ask_alone'] for post in self.server.posts))
        self.reply(self.show(), 'Bis gleich')  # an ordinary reply needs nothing new of the Server
        self.assertNotIn('ask_alone', self.posted(3)[2]['body'])
        self.quiet(3)

    def test_a_missing_right_is_named_and_nothing_is_lost(self):
        shown = self.show()
        self.server.rights = ['notifications']
        self.reply(shown, 'ohne Recht')
        self.failure('ohne Recht', 'Erlaubnis „Chat & Meet“')
        self.assertEqual((self.server.posts, self.server.sessions), ([], 0))
        self.server.rights = ['chat']
        self.server.answers = [403]
        self.reply(self.show(), '@Lumen und?')
        self.failure('@Lumen und?', 'Erlaubnis „Gespräche und Serveraufträge“')
        self.quiet(1)

    def test_an_unclear_send_goes_once_more_and_then_says_so(self):
        self.server.answers = ['drop']
        self.reply(self.show(), 'eins')
        posts = self.posted(2)
        self.assertEqual(posts[0]['body'], posts[1]['body'])
        self.quiet(2)
        self.server.answers = [500, 500]
        self.reply(self.show(), 'zwei')
        posts = self.posted(4)
        self.assertEqual(posts[2]['body'], posts[3]['body'])
        self.failure('zwei', 'nichts bestätigt')
        self.quiet(4)

    def test_a_send_that_cannot_start_keeps_the_words(self):
        shown = self.show()
        self.server.down = 503
        self.reply(shown, 'ohne Netz')
        self.failure('ohne Netz', 'Keine Verbindung')
        self.server.down = 401
        self.reply(self.show(), 'abgemeldet')
        self.failure('abgemeldet', 'nicht mehr mit deinem Server verbunden')
        self.server.down = 0
        unpaired = self.show()
        self.pairing.stop()  # the real reading, in a profile that holds no pairing
        self.assertRaises(FileNotFoundError, lumen_connect.read_config)
        long = 'lang ' * 1599 + 'Ende.'
        self.assertEqual(len(long), 8000)
        self.reply(unpaired, long)
        self.failure(long, 'nicht mehr mit deinem Server verbunden')
        self.pairing.start()
        other = self.show()
        self.config['device_id'] = str(uuid4())
        self.reply(other, 'an wen?')
        self.failure('an wen?', 'inzwischen geändert')
        self.assertEqual(self.server.posts, [])

    def test_an_open_chat_window_sends_with_its_own_session_and_keeps_it(self):
        session = AppSession(self.config, Binding(self.server.origin, self.server.account, self.server.device, 'chat'))
        session.connect()
        window = SimpleNamespace(session=session, _disposed=False)
        listener = chat_reply.listen(window)
        self.addCleanup(listener.close)
        self.reply(self.show(), 'aus der Mitteilung')
        self.assertEqual(self.posted(1)[0]['session'], self.server.cookie)
        self.assertEqual(self.server.sessions, 1)
        # A refusal or a lost connection of this write leaves the window as it was.
        self.server.answers = [403]
        self.reply(self.show(), '@Lumen abgelehnt')
        self.failure('@Lumen abgelehnt', 'Erlaubnis „Gespräche und Serveraufträge“')
        self.server.answers = ['drop', 'drop']
        self.reply(self.show(), 'abgerissen')
        self.posted(4)
        self.failure('abgerissen', 'nichts bestätigt')
        self.assertEqual((session.state, session.uncertain, session.has_cookie, self.server.sessions),
                         ('ready', False, True, 1))
        # Another program reaching the socket, without the service's proof, sends nothing.
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(chat_reply.endpoint()))
            client.settimeout(5)
            client.sendall(json.dumps(dict(server=self.server.origin, account=self.server.account,
                                           device=self.server.device, chat=self.server.chat, proof='0' * 64,
                                           body=dict(text='x', reply_to=None, key=str(uuid4())))).encode() + b'\n')
            self.assertEqual(client.recv(100), b'')
        self.assertEqual(len(self.server.posts), 4)
        # A window on its way out holds nothing; a session of the connector's own takes over.
        window._disposed = True
        self.reply(self.show(), 'danach')
        self.assertEqual(self.posted(5)[4]['session'], self.server.cookie)
        self.assertEqual(self.server.sessions, 2)

    def test_a_stopping_unit_still_lets_it_say_what_is_left(self):
        """A unit that stops sends TERM to all of its processes; the input ends right after."""
        for held in (False, True):
            shown = self.show()
            child = chat_reply._child
            if held:
                self.server.answers = ['hold']
                self.addCleanup(time.sleep, 1)
                self.addCleanup(self.server.release.set)
                self.reply(shown, 'unterwegs')
                self.posted(1)
            child.send_signal(signal.SIGTERM)
            time.sleep(.5)
            self.assertIsNone(child.poll(), 'TERM ended it before it could say anything')
            chat_reply._child = None
            child.stdin.close()
            if held:
                lost = self.next_shown()
                self.assertEqual((lost.summary, html.unescape(lost.body)), ('Antwort nicht bestätigt', 'unterwegs'))
            self.assertEqual(self.next_shown().actions, ['default', 'Öffnen'])
            self.assertEqual(child.wait(timeout=10), 0)

    def test_a_restarted_desktop_gets_no_number_of_the_one_before(self):
        shown = self.show()
        old = self.desktop
        type(self).desktop = Desktop()
        self.addCleanup(old.loop.quit)
        self.desktop.capabilities = old.capabilities
        again = self.show()
        self.assertEqual(again.replaces, 0, 'the new service would replace somebody else\'s notification')
        self.assertIn('inline-reply', again.actions)
        self.assertEqual(old.last, shown.number)

    def test_the_connector_ending_leaves_no_field_nobody_hears(self):
        shown = self.show()
        self.end_child()
        plain = self.next_shown()
        self.assertEqual((plain.replaces, plain.actions), (shown.number, ['default', 'Öffnen']))
        # One whose time is over is not brought back: it is closed.
        over = self.show(identity='c' * 64)
        self.desktop.connection.emit_signal(over.sender, PATH, NAME, 'NotificationClosed',
                                            GLib.Variant('(uu)', (over.number, 1)))
        self.desktop.connection.flush_sync(None)
        time.sleep(.5)
        self.end_child()
        end = time.monotonic() + 10
        while over.number not in self.desktop.closed and time.monotonic() < end:
            time.sleep(.02)
        self.assertEqual(self.desktop.closed, [over.number])
        self.assertTrue(self.desktop.shown.empty())

    def test_a_message_read_elsewhere_takes_its_notification_back(self):
        chat_reply.close('a' * 64)
        self.assertIsNone(chat_reply._child, 'nothing is up, so nothing is started')
        shown, other = self.show(), self.show(identity='b' * 64)
        chat_reply.close('a' * 64)
        end = time.monotonic() + 10
        while not self.desktop.closed and time.monotonic() < end:
            time.sleep(.02)
        self.assertEqual(self.desktop.closed, [shown.number])
        # What is closed is answered no more; the other one still is.
        self.reply(shown, 'zu spät')
        self.quiet(0)
        self.reply(other, 'Ja')
        self.posted(1)

    def test_a_reply_from_the_history_still_goes(self):
        shown = self.show()
        self.desktop.connection.emit_signal(shown.sender, PATH, NAME, 'NotificationClosed',
                                            GLib.Variant('(uu)', (shown.number, 1)))
        self.reply(shown, 'spät')
        self.assertEqual(self.posted(1)[0]['body']['text'], 'spät')


if __name__ == '__main__':
    unittest.main()
