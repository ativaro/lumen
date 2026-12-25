"""Answering a chat message from its notification.

The connector shows the notification through its child `lumen-service chat-notices` (native/service/src/notices.rs),
which owns the reply field, the key of each answer, the repeat and what an outcome means. Here an answer is carried to
the Server as the chat window of this desktop sends it: by the open window through its own session, without one through
a session of its own (a second chat session would end the window's, `server_app_session`). No new right: the session is
the one the chat window gets, with the same ticket and the person's own key where the service holds one."""
import hmac
import json
import logging
import os
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path
from uuid import UUID

import lumen_connect
import lumen_service
from lumen_i18n import tr
from server_app_session import AppSession, Binding, SessionError

# Why an answer did not go, by the name `notices.rs` gives it.
REASONS = {
    'offline': 'Keine Verbindung zum Lumen Server.',
    'unsure': 'Der Server hat nichts bestätigt. Die Antwort ist vielleicht nicht angekommen.',
    'revoked': 'Dieser Rechner ist nicht mehr mit deinem Server verbunden.',
    'changed': 'Die Serververbindung wurde inzwischen geändert.',
    'chat_right': 'Diesem Rechner fehlt die Erlaubnis „Chat & Meet“. Du gibst sie auf deinem Server unter '
                  'Einstellungen → Verbindungen und Geräte → Geräte → Serverdaten.',
    'ask_right': 'Lumen antwortet von diesem Rechner erst mit der Erlaubnis „Gespräche und Serveraufträge“. Du gibst sie '
                 'auf deinem Server unter Einstellungen → Verbindungen und Geräte → Geräte → Serverdaten.',
    'old_server': 'Dein Server nimmt @Lumen aus einer Mitteilung noch nicht an. Aktualisiere den Lumen Server oder '
                  'frage im Chat.',
    'gone': 'Diesen Chat gibt es für dich nicht mehr.',
    'long': 'Die Antwort ist zu lang (höchstens 8000 Zeichen).',
    'refused': 'Der Server hat die Antwort nicht angenommen.',
}
_lock = threading.Lock()
_child = None


def endpoint():
    """Where the open chat window takes answers: in the service's private runtime folder."""
    return lumen_service.channel().parent / 'chat-reply.sock'


def _quotable(place):
    """The message an answer quotes. A notice from an older Server names it by its number, which cannot be quoted."""
    try:
        return str(UUID(place))
    except ValueError:
        return None


def show(identity, target, title, body):
    """The notification of the chat message `target` (`chat:<account>/<chat>/<place>`); False where it cannot be shown
    this way."""
    try:
        config = lumen_connect.read_config()
        account, chat, place = target.removeprefix('chat:').split('/')
        return _tell(show=dict(
            id=identity, app='Lumen Server', title=title, body=body, open=tr('Öffnen'),
            plain=tr('Eine neue Meldung ist in Lumen Notification bereit.'), reply=tr('Antworten'),
            placeholder=tr('Antwort schreiben …'), lost=tr('Antwort nicht bestätigt'),
            chat=dict(server=config['server'], device=config['device_id'], account=account, chat=chat,
                      message=_quotable(place))))
    except (OSError, ValueError, KeyError):
        return False


def _start():
    child = subprocess.Popen([lumen_service.program(), 'chat-notices'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             bufsize=0)
    if not (select.select([child.stdout], [], [], 5)[0] and child.stdout.readline() == b'{"ready":true}\n'):
        child.kill()
        child.wait()
        raise OSError('lumen-service chat-notices did not start')
    threading.Thread(target=_follow, args=(child,), daemon=True).start()
    return child


def _write(child, line):
    data = memoryview(json.dumps(line).encode() + b'\n')
    while data:
        data = data[child.stdin.write(data):]


def _tell(**line):
    global _child
    with _lock:
        if _child is None or _child.poll() is not None:
            _child = _start()
        _write(_child, line)
    return True


def close(identity):
    """Takes the notification of a chat message back once it was read. Only the running child has any up: none is
    started for this. those of an earlier run of the connector stay, as ordinary notifications."""
    with _lock:
        if _child is not None and _child.poll() is None:
            try:
                _write(_child, dict(close=identity))
            except OSError:
                pass  # it ended just now, and takes its reply fields back itself


def _follow(child):
    # one after the other, so a slow send delays the next line; a thread each once that is felt.
    pending = b''
    while chunk := child.stdout.read(65536):
        pending += chunk
        *lines, pending = pending.split(b'\n')
        for line in lines:
            try:
                _handle(child, json.loads(line))
            except Exception:  # a single notification must not end the reading of the others
                logging.getLogger(__name__).warning('Lumen chat notification: a step failed', exc_info=True)
    child.wait()


def _handle(child, line):
    if 'send' in line:
        send = line['send']
        try:
            answer = deliver(send)
        except Exception:
            logging.getLogger(__name__).warning('Lumen chat answer failed', exc_info=True)
            answer = {'error': 'unavailable'}
        with _lock:  # the one that asked; a new one would not know this answer
            _write(child, dict(sent=dict(answer, n=send['n'])))
    elif 'open' in line:
        _open(line['open']['id'])
    elif 'failed' in line:
        _failed(line['failed'])


def _open(identity):
    """What "Öffnen" in the popup does."""
    lumen_service.window([sys.executable, str(Path(__file__).with_name('lumen_panel.py')),
                          '--notification-action', 'open', '--notification-id', identity])


def _failed(failed):
    """A card that stays, with the reason and the words, and its notification."""
    from interop_data import Registry
    from lumen_notifications import publish, toast
    chat = failed['chat']
    title = tr('Antwort nicht gesendet')
    body = tr(REASONS.get(failed['reason'], REASONS['refused'])) + '\n\n' + failed['text']
    identity = ''
    try:
        target = Registry().register(dict(version=2, app='chat', id=chat['chat'], title='Lumen Chat & Meet',
                                          locator=dict(server=chat['server'], account=chat['account'])))
        identity = publish('Lumen Chat & Meet', 'unsent:' + failed['key'], title, body, target=target,
                           kind='problem', attention=True, popup=False)
    finally:
        # The words are shown even where they could not be stored.
        try:
            _tell(show=dict(id=identity, app='Lumen Chat & Meet', title=title, body=body, open=tr('Öffnen'), chat=chat))
        except OSError:
            if identity:
                toast('Lumen Chat & Meet', identity)


def deliver(send):
    """One try of one answer: {"status": the Server's} (0: it went out and nothing came back) or {"error": why it never
    went out}."""
    chat = send['chat']
    # The answer quotes the notice's message, so the Server puts it where that was asked, a thread included. Not with
    # `ask_alone`: what asks Lumen alone may quote nothing.
    body = dict(text=send['text'], reply_to=None if send['ask_alone'] else chat.get('message'), key=send['key'])
    if send['ask_alone']:
        body['ask_alone'] = True
    try:
        config = lumen_connect.read_config()
    except FileNotFoundError:
        return {'error': 'revoked'}
    except (OSError, ValueError):
        return {'error': 'offline'}
    if (config['server'], config['device_id']) != (chat['server'], chat['device']):
        return {'error': 'changed'}
    # Before anything is sent: whether this device may write in chats at all. It also makes sure the service runs,
    # whose proof the open window asks for.
    problem = _problem(config)
    if problem:
        return problem
    request = dict(chat, body=body)
    answer = _ask_window(request) or _send_alone(config, request)
    if answer.get('status') == 401:
        # The device is fine: it was that session that had ended.
        return _problem(config) or {'error': 'offline'}
    if answer.get('status') == 403:
        return _problem(config) or answer
    return answer


def _problem(config):
    """Why this device cannot write in chats right now, as the Server says it; None when it can."""
    try:
        me = lumen_connect.request(config, '/bridge/me', timeout=10)
    except urllib.error.HTTPError as error:
        error.close()
        return {'error': 'revoked' if error.code == 401 else 'offline'}
    except (OSError, ValueError):
        return {'error': 'offline'}
    if me.get('device_id') != config['device_id']:
        return {'error': 'changed'}
    if 'chat' not in me.get('capabilities', []):
        return {'error': 'chat_right'}
    return None


def _send_alone(config, request):
    session = None
    try:
        session = AppSession(config, Binding(request['server'], request['account'], request['device'], 'chat'))
        session.connect()
        return session.post_keyed(f"/api/chats/{UUID(request['chat'])}/messages", request['body'])
    except SessionError as error:
        return {'error': {'revoked': 'revoked', 'identity': 'changed'}.get(error.kind, 'offline')}
    finally:
        if session:
            session.close()


def _ask_window(request):
    """The answer of the open chat window; None when there is none that could send."""
    client = socket.socket(socket.AF_UNIX)
    with client:
        try:
            client.settimeout(2)
            client.connect(str(endpoint()))
        except OSError:
            return None
        try:
            client.settimeout(40)
            client.sendall(json.dumps(dict(request, proof=lumen_service.seat_proof())).encode() + b'\n')
            answer = json.loads(client.makefile('rb').readline(65536))
        except (OSError, ValueError):
            return {'status': 0}  # it has the words; whether they went out is not known
    return None if answer.get('error') == 'closed' else answer


def listen(window):
    """In the chat window: sends the answers of notifications through this window's session."""
    path = endpoint()
    server = socket.socket(socket.AF_UNIX)
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.unlink(missing_ok=True)
        server.bind(str(path))
        os.chmod(path, 0o600)
        server.listen(4)
    except OSError:
        # The chat works without it; an answer from a notification then opens a session beside this one.
        logging.getLogger(__name__).warning('Lumen chat: answers from notifications cannot reach this window')
        server.close()
        return None

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=_answer, args=(window, client), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return server


def _answer(window, client):
    """One request of the connector. It carries the proof of the running service, as every request for the person's own
    key does: a program that only reaches the socket sends nothing."""
    with client:
        try:
            client.settimeout(5)
            request = json.loads(client.makefile('rb').readline(1 << 18))
            proof = lumen_service.seat_proof()
            if not proof or not hmac.compare_digest(str(request.get('proof', '')).encode(), proof.encode()):
                return
            client.sendall(json.dumps(_through(window, request)).encode() + b'\n')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return


def _through(window, request):
    """Sends with the window's session, which stays as it is. "closed": this window cannot, and holds no session that a
    new one could end."""
    end = time.monotonic() + 15  # a window that just started is still signing in
    while not window._disposed:
        session = window.session
        binding = session.binding
        if (binding.origin, binding.account, binding.device) != (
                request['server'], request['account'], request['device']):
            break
        if session.has_cookie:
            return session.post_keyed(f"/api/chats/{UUID(request['chat'])}/messages", request['body'])
        if session.state == 'revoked':
            return {'error': 'revoked'}
        if time.monotonic() > end:
            break
        time.sleep(.1)
    return {'error': 'closed'}
