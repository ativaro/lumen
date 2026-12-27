"""What Chat & Meet keeps over a restart of its window (`server_chat_keep.py`): real Qt, the service's own files, a local
synthetic endpoint. The text is the page's; this side keeps it as it is, for one account, and takes it away with the pairing."""
import json
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QMessageBox

import lumen_connect
import server_chat_keep
from server_app_session import Binding
from test_server_app_window import PrivateHostFixture, USER, DEVICE

TEXT = json.dumps(dict(v=1, owner=USER, local={'lumen:chat-draft:' + USER + ':chat': 'Grüße, bis gleich ✓'}, unsent=[]))


class ChatKeepTest(PrivateHostFixture):
    def chat(self):
        return self.import_window(drive=False, pilot=True, app='chat')

    def kept_folder(self):
        return lumen_connect.ROOT / 'chat-kept'

    def kept_file(self, binding=None):
        return self.kept_folder() / (server_chat_keep.scope(binding or Binding(self.origin, USER, DEVICE, 'chat')) + '.json')

    def call(self, window, expression):
        """What the page gets from `window.lumenKept`: its promise's value (Qt's `runJavaScript` does not wait for one)."""
        self.js(window, 'window.__kept=undefined;' + expression + ".then(v=>{window.__kept=v===undefined?null:v},()=>{window.__kept='rejected'});0")
        self.wait(lambda: self.js(window, 'window.__kept!==undefined'))
        return self.js(window, 'window.__kept')

    def get(self, window):
        return self.call(window, 'window.lumenKept.get()')

    def put(self, window, text):
        return self.call(window, 'window.lumenKept.set(' + json.dumps(text) + ')')

    def close(self, window, answer=QMessageBox.StandardButton.Discard):
        with patch.object(QMessageBox, 'question', return_value=answer) as question:
            window.close()
            self.wait(lambda: window._disposed or question.called)
        return question

    def test_the_page_gets_its_text_back_after_the_window_was_closed(self):
        window = self.chat()
        self.assertEqual(self.get(window), '', 'nothing kept yet')
        self.assertIs(self.put(window, TEXT), True)
        # The service wrote it into the user's own file beside the pairing, and nobody else can read it.
        self.assertEqual(self.kept_file().read_text(), TEXT)
        self.assertEqual((stat.S_IMODE(self.kept_file().stat().st_mode), stat.S_IMODE(self.kept_folder().stat().st_mode)), (0o600, 0o700))
        self.assertEqual([p.name for p in self.kept_folder().iterdir()], [self.kept_file().name], 'no temporary file is left')
        self.close(window)
        again = self.chat()
        self.assertEqual(self.get(again), TEXT)

    def test_nothing_left_to_keep_takes_the_file_away(self):
        window = self.chat()
        self.put(window, TEXT)
        self.assertTrue(self.kept_file().exists())
        self.assertIs(self.put(window, ''), True)
        self.assertFalse(self.kept_file().exists())
        self.assertEqual(self.get(window), '')

    def test_only_the_chat_window_has_the_store_and_no_other_page_reaches_it(self):
        compose = self.window(app='compose')
        self.assertEqual(self.js(compose, 'typeof window.lumenKept'), 'undefined')
        chat = self.chat()
        self.assertEqual(self.js(chat, 'typeof window.lumenKept'), 'object')
        # The page cannot name an account or a file: the window knows whose it is.
        self.assertEqual(self.js(chat, 'Object.keys(window.lumenKept).sort().join()'), 'get,set')
        self.assertEqual(self.js(chat, 'Object.isFrozen(window.lumenKept)'), True)
        # Another origin's page in this window (a link followed) gets nothing, even if it had the object.
        keep = chat._chat_keep
        with patch.object(type(chat.page), 'url', return_value=QUrl('https://elsewhere.invalid/')):
            self.assertEqual(keep.get(), '')
            self.assertIs(keep.set(TEXT), False)
        self.assertFalse(self.kept_folder().exists())

    def test_another_account_device_or_server_has_a_file_of_its_own(self):
        names = {server_chat_keep.scope(Binding(origin, account, device, 'chat'))
                 for origin in (self.origin, 'https://other.invalid') for account in (USER, USER[:-1] + '9') for device in (DEVICE, DEVICE[:-1] + '9')}
        self.assertEqual(len(names), 8)
        self.assertTrue(all(len(name) == 64 and name == name.lower() for name in names))

        def window_of(account):
            binding = Binding(self.origin, account, DEVICE, 'chat')
            return SimpleNamespace(_disposed=False, _live=True, _binding=binding, session=SimpleNamespace(usable=True, binding=binding),
                                   _disconnected=lambda: False, page=SimpleNamespace(url=lambda: QUrl(self.origin + '/?app=chat')))
        one, other = server_chat_keep.Keep(window_of(USER)), server_chat_keep.Keep(window_of(USER[:-1] + '9'))
        self.assertIs(one.set(TEXT), True)
        text = lambda keep: json.loads(keep.get())['text']
        self.assertEqual((text(one), text(other)), (TEXT, ''))
        self.assertIs(other.set('anderer'), True)
        self.assertEqual((text(one), text(other)), (TEXT, 'anderer'))
        self.assertEqual(len(list(self.kept_folder().iterdir())), 2)

    def test_words_written_while_the_server_is_away_are_kept(self):
        window = self.chat()
        type(self).gone = True
        window.timer.start(50)
        self.wait(lambda: window.session.state == 'offline' and window._worker is None)
        self.assertIs(self.put(window, TEXT), True)
        self.assertEqual(self.kept_file().read_text(), TEXT)
        self.assertEqual(self.get(window), TEXT)
        type(self).gone = False

    def test_closing_asks_for_what_only_the_page_holds_with_the_input_empty(self):
        """A recording or a file below the empty input: only the page's own question says that it would be lost."""
        for away in (False, True):
            with self.subTest(away=away):
                window = self.chat()
                self.put(window, TEXT)
                self.js(window, "addEventListener('beforeunload',e=>e.preventDefault());0")
                if away:
                    type(self).gone = True
                    window.timer.start(50)
                    self.wait(lambda: window.session.state == 'offline' and window._worker is None)
                question = self.close(window)
                self.assertTrue(question.called, 'closed without asking')
                self.assertEqual(question.call_args.args[2], window._chat_keep.question)
                type(self).gone = False
        self.assertFalse(self.close(self.chat()).called, 'nothing to lose, nothing asked')

    def test_a_window_that_cannot_keep_is_not_told_to_have_kept(self):
        window = self.chat()
        keep = window._chat_keep
        with patch.object(lumen_connect.lumen_service, 'ask', side_effect=OSError('no service')):
            self.assertEqual(keep.get(), '')
            self.assertIs(keep.set(TEXT), False)
        self.assertFalse(keep.kept)
        with patch.object(lumen_connect.lumen_service, 'ask', return_value={'v': 1, 'error': 'unknown_op'}):
            self.assertIs(keep.set(TEXT), False)
            self.assertEqual(keep.get(), '')
        self.assertIs(self.put(window, 'x' * (5 << 20)), False, 'more than the service takes')
        self.assertFalse(self.kept_folder().exists())

    def test_a_text_that_cannot_be_read_is_no_text_and_stays_where_it_is(self):
        window = self.chat()
        self.put(window, TEXT)
        # The page must not take a failure for "nothing kept": it would write over what is there.
        with patch.object(lumen_connect.lumen_service, 'ask', side_effect=OSError('no service')):
            self.assertEqual(self.get(window), 'rejected')
        self.kept_file().chmod(0o644)
        self.assertEqual(self.get(window), 'rejected', 'a file others could read is not read')
        self.assertEqual(self.kept_file().read_text(), TEXT)
        self.kept_file().chmod(0o600)
        self.assertEqual(self.get(window), TEXT)

    def test_what_the_page_hands_over_as_the_window_closes_is_kept(self):
        # The page hands over its last words at `beforeunload`, which the window sends before it closes (`_capture`).
        window = self.chat()
        self.get(window)
        self.js(window, "addEventListener('beforeunload',()=>{window.lumenKept.set(" + json.dumps(TEXT) + ")});0")
        self.close(window)
        self.wait(lambda: window._disposed)
        self.wait(lambda: self.kept_file().exists(), 3000)
        self.assertEqual(self.kept_file().read_text(), TEXT)

    def test_the_pairing_ending_takes_every_kept_text_along(self):
        window = self.chat()
        self.put(window, TEXT)
        self.assertTrue(self.kept_file().exists())
        with patch.object(lumen_connect, 'DEFAULT_CONFIG', lumen_connect.CONFIG), patch.object(lumen_connect, 'stop_computer'), \
                patch.object(lumen_connect, 'request', return_value=dict(ok=True, device_id=self.config['device_id'])):
            lumen_connect.disconnect(lumen_connect.read_config())
        self.assertFalse(self.kept_folder().exists())
        self.assertFalse(lumen_connect.CONFIG.exists())
        # The window is still open and the person is typing: nothing comes back, neither from the page nor from the service.
        keep = window._chat_keep
        self.assertIs(keep.set(TEXT), False)
        self.assertEqual(keep.get(), '')
        # Nor does the service keep a text for a pairing that is not there, whoever asks.
        answer = lumen_connect.lumen_service.ask(dict(op='kept.write', scope=server_chat_keep.scope(window._binding), text=TEXT))
        self.assertEqual(answer.get('failed'), 'unusable')
        self.assertFalse(self.kept_folder().exists())

    def test_a_profile_of_another_configuration_folder_leaves_the_texts_alone(self):
        window = self.chat()
        self.put(window, TEXT)
        with patch.object(lumen_connect, 'DEFAULT_CONFIG', lumen_connect.CONFIG.parent / 'other.json'):
            lumen_connect.forget_kept()
        self.assertEqual(self.kept_file().read_text(), TEXT)

    def draft(self, window):
        self.js(window, "document.body.innerHTML='<main><textarea></textarea></main>';document.querySelector('textarea').value='Entwurf';"
                        "window.addEventListener('beforeunload',e=>e.preventDefault());0")

    def test_closing_says_what_stays_only_when_the_page_used_the_store(self):
        window = self.chat()
        self.draft(window)
        self.put(window, TEXT)
        question = self.close(window)
        self.assertEqual(question.call_args.args[2], window._chat_keep.question)
        self.assertIn('Nicht gesendete Nachrichten und Entwürfe bleiben für das nächste Öffnen erhalten', question.call_args.args[2])
        # A page that never asked (an older server's) is not promised anything: the general question.
        old = self.chat()
        self.draft(old)
        question = self.close(old)
        self.assertEqual(question.call_args.args[2], 'Ungesendete Eingaben verwerfen und schließen? Ein Serverauftrag kann weiterlaufen.')

    def test_the_question_that_says_what_stays_speaks_the_language_of_the_desktop(self):
        """Both concerns of the question at once: it says what stays, and it says it in the language of the person."""
        for language, kept, general in (
                ('de', 'Datei oder Aufnahme verwerfen und schließen? Nicht gesendete Nachrichten und Entwürfe bleiben für das nächste Öffnen erhalten.',
                 'Ungesendete Eingaben verwerfen und schließen? Ein Serverauftrag kann weiterlaufen.'),
                ('en', 'Discard the file or recording and close? Unsent messages and drafts stay for the next time you open it.',
                 'Discard unsent entries and close? A server task may keep running.')):
            with self.subTest(language=language), patch('lumen_i18n.language', return_value=language):
                window = self.chat()
                self.draft(window)
                self.put(window, TEXT)
                self.assertEqual(self.close(window).call_args.args[2], kept)
                old = self.chat()
                self.draft(old)
                self.assertEqual(self.close(old).call_args.args[2], general)

    def test_cancelling_the_question_keeps_the_window_and_the_text(self):
        window = self.chat()
        self.draft(window)
        self.put(window, TEXT)
        self.close(window, QMessageBox.StandardButton.Cancel)
        self.assertFalse(window._disposed)
        self.assertEqual(self.kept_file().read_text(), TEXT)


if __name__ == '__main__':
    unittest.main()
