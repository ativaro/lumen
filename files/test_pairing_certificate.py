"""Connecting with a Server that issued its certificate itself: the link brings the certificate, Lumen Desktop
keeps it for this one connection. Real Lumen service, local HTTPS servers with throwaway authorities, no network."""
import base64
import gc
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import lumen_connect as client
import lumen_connect_gui as gui
import lumen_i18n

TOKEN = 'synthetic-device-token-0123456789-abcdefghi'
OWN_NOTE = ('Lumen Desktop vertraut ihm für diese Verbindung. Die KI-Engine auf diesem Rechner vertraut ihm, '
            'solange die Verbindung besteht, auch bei anderen Adressen.')
DRAFTS_GONE = 'Nicht gesendete Nachrichten und Entwürfe aus Chat & Meet auf diesem Desktop werden dabei gelöscht.'


def openssl(folder, *arguments):
    subprocess.run(['openssl', *arguments], cwd=folder, check=True, capture_output=True)


def authority(folder, name):
    """A certificate authority of its own and a certificate for 127.0.0.1 it signed."""
    (folder / 'ca.cnf').write_text('[req]\ndistinguished_name=dn\n[dn]\n[ca]\nbasicConstraints=critical,CA:TRUE\n'
                                   'keyUsage=critical,keyCertSign,cRLSign\n')
    (folder / 'leaf.ext').write_text('basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n'
                                     'subjectAltName=IP:127.0.0.1\n')
    key = ('-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes', '-config', 'ca.cnf')
    openssl(folder, 'req', '-x509', *key, '-days', '1', '-subj', '/CN=' + name, '-extensions', 'ca',
            '-keyout', name + '.key', '-out', name + '.pem')
    openssl(folder, 'req', '-new', *key, '-subj', '/CN=127.0.0.1', '-keyout', name + '-leaf.key', '-out', name + '.csr')
    openssl(folder, 'x509', '-req', '-days', '1', '-in', name + '.csr', '-CA', name + '.pem', '-CAkey', name + '.key',
            '-set_serial', '2', '-extfile', 'leaf.ext', '-out', name + '-leaf.pem')


def setUpModule():
    global FOLDER, CERTS
    FOLDER = tempfile.TemporaryDirectory()
    CERTS = Path(FOLDER.name)
    for name in ('own', 'new', 'public'):
        authority(CERTS, name)
    # What a computer whose clock is wrong sees: `own` signed it, but for other days than it takes today to be.
    openssl(CERTS, 'x509', '-req', '-not_before', '20000101000000Z', '-not_after', '20000102000000Z', '-in', 'own.csr',
            '-CA', 'own.pem', '-CAkey', 'own.key', '-set_serial', '3', '-extfile', 'leaf.ext', '-out', 'late-leaf.pem')
    shutil.copy(CERTS / 'own-leaf.key', CERTS / 'late-leaf.key')
    # What rustls reads as the system's certificates, for the service this file starts: `public` alone.
    os.environ['SSL_CERT_FILE'] = str(CERTS / 'public.pem')


def tearDownModule():
    FOLDER.cleanup()


class Server:
    """A Lumen Server's pairing answers, over TLS with `name`'s certificate."""

    def __init__(self, name, **extra):
        self.requests = []
        self.extra = extra
        self.refuse = set()
        self.device, user = str(uuid4()), str(uuid4())
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, body=None):
                fixture.requests.append((self.command, self.path, body))
                if self.path in fixture.refuse:
                    return self.send(403, {'detail': 'nein'})
                facts = dict(protocol=1, server=fixture.address, account='Synthetic', email='a@test.invalid',
                             name='Desktop', capabilities=['tasks'], pairing_features=['capabilities_v1'],
                             **fixture.extra)
                if self.path == '/bridge/pairings/preview':
                    return self.send(200, facts)
                if self.path == '/bridge/pairings/approve':
                    return self.send(200, dict(facts, device_id=fixture.device, token=TOKEN, backup_token='y' * 40))
                if self.path == '/bridge/me':
                    return self.send(200, dict(id=user, device_id=fixture.device, capabilities=['tasks']))
                if self.path == '/bridge/disconnect':
                    return self.send(200, dict(ok=True, device_id=fixture.device, capabilities=['tasks']))
                return self.send(200, dict(ok=True))

            def send(self, status, value):
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.answer()

            def do_POST(self):
                self.answer(json.loads(self.rfile.read(int(self.headers['Content-Length']))))

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, address):
                pass  # A client that refuses the certificate is what several cases are about.

        self.server = Quiet(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(CERTS / (name + '-leaf.pem'), CERTS / (name + '-leaf.key'))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.address = 'https://127.0.0.1:%d' % self.server.server_port
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()

    def paths(self):
        return [path for _, path, _ in self.requests]

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def link(self, ca=None):
        query = dict(server=self.address, id=str(uuid4()), code='c' * 43)
        if ca:
            query['ca'] = base64.b64encode(ssl.PEM_cert_to_DER_cert((CERTS / (ca + '.pem')).read_text())).decode()
        return 'lumen-server://pair?' + urlencode(query)


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Last of all, the windows of this case go, here on the main thread. They are reference cycles: left to the
        # collector they go whenever it runs, also on a later window's worker thread, and PySide then crashes.
        self.addCleanup(gc.collect)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / 'connection.json'
        for name, value in (('ROOT', self.root), ('CONFIG', self.config)):
            self.enterContext(patch.object(client, name, value))

    def serve(self, name, **extra):
        server = Server(name, **extra)
        self.addCleanup(server.close)
        return server

    def pair(self, link):
        real = subprocess.run

        def run(command, *args, **kwargs):
            if command[0] == 'systemctl':
                return subprocess.CompletedProcess(command, 0)
            return real(command, *args, **kwargs)

        with patch.object(gui.subprocess, 'run', side_effect=run):
            result = gui.accept_pairing(link, ['tasks'])
        self.assertEqual(result, dict(watching=True, sync_errors=[]))
        return json.loads(self.config.read_text())

    def certificates(self):
        return sorted(self.root.glob('ca-*.pem'))

    def wait(self, predicate):
        from PySide6.QtTest import QTest
        for _ in range(1000):
            self.app.processEvents()
            if predicate():
                self.app.processEvents()  # a worker's `finished` may still be on its way
                if predicate():
                    return
            QTest.qWait(10)
        self.fail('the window did not reach the expected state')


class LinkTest(Case):
    def test_the_certificate_of_the_link_is_kept_for_this_connection_alone(self):
        server = self.serve('own')
        config = self.pair(server.link('own'))
        kept, = self.certificates()
        self.assertEqual(config['ca_file'], str(kept))
        self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o600)
        self.assertEqual(ssl.PEM_cert_to_DER_cert(kept.read_text()),
                         ssl.PEM_cert_to_DER_cert((CERTS / 'own.pem').read_text()))
        self.assertEqual(server.paths()[:2], ['/bridge/pairings/approve', '/bridge/me'])
        # The connection works from then on, and only with that certificate.
        self.assertEqual(client.request(client.read_config(), '/bridge/me')['device_id'], server.device)
        with self.assertRaises(urllib.error.URLError):
            client.request(dict(config, ca_file=''), '/bridge/me')

    def test_without_the_certificate_nothing_is_sent_and_the_reason_is_named(self):
        server = self.serve('own')
        with self.assertRaises(client.Unverified):
            client.pairing_request(server.link(), 'preview')
        self.assertEqual((server.requests, self.certificates()), ([], []))

    def test_a_certificate_the_system_trusts_leaves_the_link_out(self):
        server = self.serve('public')
        for link in (server.link('own'), server.link()):
            self.assertNotIn('ca_file', client.pairing_request(link, 'preview'))
        config = self.pair(server.link('own'))
        self.assertNotIn('ca_file', config)
        self.assertEqual(self.certificates(), [])

    def test_a_wrong_certificate_in_the_link_sends_nothing(self):
        server = self.serve('own')
        with self.assertRaises(client.Unverified):
            client.pairing_request(server.link('new'), 'approve')
        self.assertEqual(server.requests, [])

    def test_the_answer_of_the_server_never_names_a_certificate_file(self):
        for name, ca in (('public', None), ('own', 'own')):
            with self.subTest(name):
                self.config.unlink(missing_ok=True)
                server = self.serve(name, ca_file=str(CERTS / 'new.pem'))
                config = self.pair(server.link(ca))
                self.assertEqual(config.get('ca_file'), None if ca is None else str(self.certificates()[0]))

    def test_a_refused_request_saves_no_connection(self):
        server = self.serve('own')
        client.pairing_request(server.link('own'), 'decline')
        self.assertEqual(server.paths(), ['/bridge/pairings/decline'])
        server.refuse.add('/bridge/pairings/approve')
        with self.assertRaises(urllib.error.HTTPError):
            gui.accept_pairing(server.link('own'), ['tasks'])
        self.assertFalse(self.config.exists())

    def test_a_malformed_certificate_is_no_link(self):
        link = self.serve('own').link()
        for wrong in ('&ca=not%20base64', '&ca=YWJj&ca=YWJj', '&cb=YWJj'):
            with self.subTest(wrong), self.assertRaises(ValueError):
                client.parse_pairing_uri(link + wrong)

    def test_backup_app_windows_and_notices_use_the_kept_certificate(self):
        config = self.pair(self.serve('own').link('own'))
        self.assertEqual(client._connection(config)['ca_file'], config['ca_file'])
        self.assertEqual(client.tls_context(config).cert_store_stats()['x509_ca'], 1)
        with patch.object(client.shutil, 'which', return_value='/usr/bin/restic'), \
                patch.object(client.subprocess, 'run') as run:
            client.restic(config, ['snapshots'])
        self.assertEqual(run.call_args.args[0], ['restic', '--cacert', config['ca_file'], 'snapshots'])


class WindowTest(Case):
    def dialog(self, link):
        dialog = gui.PairingDialog(link)
        self.addCleanup(dialog.close)
        dialog.show()
        self.wait(lambda: dialog.worker and not dialog.worker.isRunning() and dialog.decline.isEnabled())
        self.app.processEvents()
        return dialog

    def texts(self, dialog):
        from PySide6.QtWidgets import QLabel
        labels = [label for label in dialog.findChildren(QLabel) if label.isVisible() and label.text()]
        cut = [label.text() for label in labels if label.wordWrap() and label.height() < label.heightForWidth(label.width())]
        self.assertEqual(cut, [])
        return '\n'.join(label.text() for label in labels)

    def test_the_confirmation_says_whose_certificate_counts(self):
        for name, own in (('own', True), ('public', False)):
            with self.subTest(name):
                text = self.texts(self.dialog(self.serve(name).link('own')))
                self.assertIn('Erlaube die Verbindung nur, wenn du den Link gerade selbst auf deinem Server erstellt hast.', text)
                self.assertEqual(OWN_NOTE in text, own)

    def test_a_low_screen_cuts_nothing_off(self):
        dialog = self.dialog(self.serve('own').link('own'))
        dialog.preview(dict(account='Synthetic', email='a@test.invalid', name='Desktop', protocol=1, ca_file='/kept',
                            pairing_features=['capabilities_v1']))  # every choice a Server can offer
        dialog.resize(580, 700)  # what a screen 768 high leaves
        self.app.processEvents()
        self.assertEqual(dialog.height(), 700)
        self.assertIn(OWN_NOTE, self.texts(dialog))
        self.assertTrue(dialog.approve.isVisible() and dialog.rect().contains(dialog.approve.geometry()))

    def test_a_refusal_stays_in_sight_on_a_low_screen(self):
        server = self.serve('own')
        dialog = self.dialog(server.link('own'))
        dialog.preview(dict(account='Synthetic', email='a@test.invalid', name='Desktop', protocol=1, ca_file='/kept',
                            pairing_features=['capabilities_v1']))
        dialog.resize(580, 700)
        self.app.processEvents()
        server.refuse.add('/bridge/pairings/approve')
        dialog.approve.click()
        self.wait(lambda: not dialog.worker.isRunning() and dialog.decline.isEnabled())
        self.assertTrue(dialog.status.text())
        self.assertEqual(dialog.status.visibleRegion().boundingRect(), dialog.status.rect())
        self.texts(dialog)

    def test_a_link_without_the_certificate_says_how_to_go_on(self):
        dialog = self.dialog(self.serve('own').link())
        self.assertFalse(dialog.approve.isEnabled())
        self.assertIn('Lumen Desktop kann das Zertifikat deines Servers nicht prüfen. Lade die Seite deines Servers neu '
                      'und erstelle einen neuen Link. Hilft das nicht, aktualisiere Lumen Server. Prüfe auch Datum und Uhrzeit '
                      'dieses Rechners.', self.texts(dialog))
        self.assertNotIn('Anfrage wird geprüft', self.texts(dialog))
        self.assertEqual(dialog.body.verticalScrollBar().maximum(), 0)  # The window grew to the whole of it.

    def test_a_wrong_date_is_named_with_the_certificate_of_the_link_too(self):
        for language, said in (
                ('de', 'Lumen Desktop kann das Zertifikat deines Servers nicht prüfen. Lade die Seite deines Servers neu '
                       'und erstelle einen neuen Link. Hilft das nicht, aktualisiere Lumen Server. Prüfe auch Datum und '
                       'Uhrzeit dieses Rechners.'),
                ('en', 'Lumen Desktop cannot verify your server’s certificate. Reload your server’s page and create a new '
                       'link. If that does not help, update Lumen Server. Also check this computer’s date and time.')):
            with self.subTest(language), patch.object(lumen_i18n, 'language', return_value=language):
                server = self.serve('late')
                dialog = self.dialog(server.link('own'))
                self.assertFalse(dialog.approve.isEnabled())
                self.assertIn(said, self.texts(dialog))
                self.assertEqual(server.requests, [])

    def test_every_other_failure_keeps_the_general_sentence(self):
        server = self.serve('own')
        link = server.link('own')
        server.close()
        dialog = self.dialog(link)
        self.assertIn('Prüfe Serveradresse, Zertifikat und Netzwerk.', self.texts(dialog))

    def test_a_server_that_is_not_ready_says_to_try_again(self):
        ready = 'Der Server ist gerade nicht bereit. Versuche es gleich noch einmal.'
        for code, said in ((502, ready), (503, ready), (403, 'Der Server hat die Anfrage abgelehnt.'),
                           (410, 'Die Anfrage ist abgelaufen. Bitte im Server erneut starten.')):
            with self.subTest(code):
                def refused():
                    raise urllib.error.HTTPError('https://lumen.invalid', code, '', None, None)
                worker = gui.Worker(refused, None)
                worker.run()
                self.assertEqual(worker.error, said)

    def test_an_existing_connection_stays(self):
        server = self.serve('own')
        self.config.write_text('{}')
        dialog = gui.PairingDialog(server.link('own'))
        self.addCleanup(dialog.close)
        self.assertIn('bereits verbunden', dialog.status.text())
        self.assertIn('Zum neu Verbinden zuerst in Lumen Desktop die Verbindung trennen und dann einen neuen Link erstellen.',
                      dialog.status.text())
        with self.assertRaises(ValueError):
            gui.accept_pairing(server.link('own'), ['tasks'])
        self.assertEqual((self.config.read_text(), server.requests, self.certificates()), ('{}', [], []))


class OnlyHereTest(Case):
    """The Server cannot confirm a disconnection: silent, or with an authority the connection does not know."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(client, 'system_access_allowed', return_value=False))

    def panel(self):
        panel = gui.ConnectionPanel(None)
        self.addCleanup(panel.close)
        panel.refresh()
        # The window's own state: `busy()` is already false before the answer of its thread has reached it.
        self.wait(panel.disconnect_button.isEnabled)
        return panel

    def disconnect(self, panel, choice):
        from PySide6.QtWidgets import QMessageBox
        shown = []

        def clicked(box):
            shown.append(box.informativeText())
            return next(b for b in box.buttons() if b.text() == choice)

        with patch.object(QMessageBox, 'exec', return_value=0), patch.object(QMessageBox, 'clickedButton', clicked):
            panel.disconnect_button.click()
            gone = choice == 'Nur auf diesem Desktop trennen'
            self.wait(lambda: shown and (panel.identity.text() == 'Verbindung getrennt' if gone
                                         else panel.disconnect_button.isEnabled()))
        return shown

    def connected(self):
        server = self.serve('own')
        config = self.pair(server.link('own'))
        (self.root / 'seat.json').write_text('{}')
        return server, config

    def check(self, config):
        panel = self.panel()
        said = ('Der Server hat die Trennung nicht bestätigt. Kennt er dieses Gerät noch, behält es dort seinen Zugang, '
                'bis du es unter Geräte entfernst.\n\n„Befehle auf diesem Rechner“ wird ausgeschaltet und laufende Befehle enden. Auch das '
                'KI-Modell dieses Rechners benutzt Lumen dann nicht mehr. ' + DRAFTS_GONE)
        self.assertEqual(self.disconnect(panel, 'Abbrechen'), [said])
        self.assertEqual(json.loads(self.config.read_text()), config)
        self.assertEqual(self.disconnect(panel, 'Nur auf diesem Desktop trennen'), [said])
        self.assertFalse(self.config.exists())
        self.assertFalse((self.root / 'seat.json').exists())
        archive = self.root / ('disconnected-' + config['device_id'] + '.json')
        self.assertEqual(json.loads(archive.read_text()), config)
        self.assertEqual(panel.identity.text(), 'Verbindung getrennt')
        self.assertEqual(panel.status.text(), 'Auf diesem Desktop getrennt. Kennt der Server dieses Gerät noch, entferne '
                                              'es dort unter Einstellungen → Verbindungen und Geräte → Geräte.')

    def test_a_confirmed_disconnection_names_the_drafts_that_go(self):
        server, config = self.connected()
        panel = self.panel()
        said, = self.disconnect(panel, 'Abbrechen')
        self.assertIn(DRAFTS_GONE, said)
        self.assertEqual(json.loads(self.config.read_text()), config)

    def test_a_silent_server_can_be_left_and_joined_again(self):
        server, config = self.connected()
        server.close()
        self.check(config)
        again = self.serve('own')
        self.assertEqual(self.pair(again.link('own'))['ca_file'], config['ca_file'])

    def test_a_server_that_refuses_is_not_called_silent(self):
        server, config = self.connected()
        server.refuse.add('/bridge/disconnect')
        self.check(config)

    def test_a_server_with_a_new_authority_can_be_left_and_joined_again(self):
        server, config = self.connected()
        server.close()
        fresh = self.serve('new')
        config = dict(config, server=fresh.address)
        client.save_private(self.config, json.dumps(config))
        with self.assertRaises(urllib.error.URLError):
            client.disconnect(config)
        self.assertEqual(fresh.requests, [])
        self.check(config)
        paired = self.pair(fresh.link('new'))
        self.assertNotEqual(paired['ca_file'], config['ca_file'])
        self.assertEqual(client.request(client.read_config(), '/bridge/me')['device_id'], fresh.device)


if __name__ == '__main__':
    unittest.main()
