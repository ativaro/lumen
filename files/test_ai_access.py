"""The AI connection on the settings page "KI und Modelle" and in the setup assistant. The provider work
itself is the service's (native/service/src/connect.rs, tested there against a stand-in provider)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QSettings
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit

from app import create_app
from lumen_i18n import language
from lumen_store import Store

SECRET = 'sk-example-key-that-stays-in-the-field'


class Request:
    """One `engine.connect` as the view sends it; the test answers like the service."""
    made = []

    def __init__(self, parent, request, line, closed):
        self.request, self.line, self.closed = request, line, closed
        self.sent, self.given_up = [], False
        Request.made.append(self)

    def send(self, value): self.sent.append(value)
    def close(self): self.given_up = True
    def end(self, **event):
        self.line(dict(event='end', **event)); self.closed()


def said(german, english):
    return {'de': german, 'en': english}[language()]


class AiAccessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or create_app()

    def setUp(self):
        from settings_dialog import SettingsDialog
        from ai_access import AiAccess
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'LUMEN_DATA': self.tmp.name + '/state'}); env.start(); self.addCleanup(env.stop)
        Request.made = []
        for name, value in [('ai_access.Channel', Request), ('lumen_conversation_binding.has_pairing', lambda: False)]:
            p = patch(name, value); p.start(); self.addCleanup(p.stop)
        p = patch.object(AiAccess, 'load'); self.load = p.start(); self.addCleanup(p.stop)
        self.settings = QSettings(self.tmp.name + '/assistant.ini', QSettings.IniFormat)
        self.settings.setValue('model', 'anthropic/before')
        Store().set_setting('modelPolicy', {'model': 'anthropic/before', 'local_model': '', 'timeout_seconds': 900})
        self.dialog = SettingsDialog(assistant_settings=self.settings,
            files_settings=QSettings(self.tmp.name + '/files.ini', QSettings.IniFormat), load_system=False)
        self.addCleanup(self.dialog.deleteLater); self.addCleanup(self.dialog.reject)
        self.view = self.dialog.ai

    def choose(self, provider):
        self.view.provider.setCurrentIndex(self.view.provider.findData(provider))

    def shown(self):
        return '\n'.join(label.text() for label in self.dialog.findChildren(QLabel))

    def saved(self):
        self.settings.sync()
        return (self.settings.value('model'), Store().setting('modelPolicy', {}).get('model'))

    def test_one_button_saves_the_tested_model_in_both_places_and_it_stays(self):
        self.choose('openai')
        self.assertEqual(self.view.key.echoMode(), QLineEdit.Password)
        self.assertEqual(self.view.model.currentData(), '')  # Lumen chooses
        self.view.key.setText(' ' + SECRET + ' ')
        self.view.apply.click()
        request = Request.made[-1]
        self.assertEqual({k: request.request[k] for k in ('op', 'provider', 'key', 'model', 'method', 'address')},
            dict(op='engine.connect', provider='openai', key=SECRET, model='', method='', address=''))
        self.assertFalse(self.view.apply.isEnabled())
        self.assertFalse(self.view.cancel.isHidden())
        request.line({'event': 'testing'})
        request.end(ok=True, model='openai/chosen', name='Chosen')
        self.assertEqual(self.saved(), ('openai/chosen', 'openai/chosen'))
        self.assertEqual(self.view.key.text(), '')
        self.assertIn('Chosen', self.view.status.text())
        self.assertIn(said('Er hat beim Test geantwortet.', 'It answered when it was tested.'),
                      self.view.state.text())
        self.assertEqual(self.dialog.model.currentData(), 'openai/chosen')
        self.assertEqual(self.dialog.resource_pages.model_controls['model'].currentText(), 'openai/chosen')
        # A later change on "Modelle & Ressourcen" must not write the previous model back.
        self.dialog.resource_pages.gpu.setValue(55); self.dialog.resource_pages.autosave()
        self.assertEqual(Store().setting('modelPolicy', {})['gpu_limit'], 55)
        self.assertEqual(self.saved(), ('openai/chosen', 'openai/chosen'))
        everything = self.shown() + json.dumps(Store().setting('aiConnection', {})) \
            + json.dumps(Store().setting('modelPolicy', {})) \
            + ''.join(str(self.settings.value(key)) for key in self.settings.allKeys())
        self.assertNotIn(SECRET, everything)

    def test_a_refused_key_changes_nothing_and_says_why(self):
        self.choose('openai'); self.view.key.setText(SECRET); self.view.apply.click()
        Request.made[-1].end(ok=False, message='Der Anbieter hat den Schlüssel nicht angenommen.')
        self.assertEqual(self.saved(), ('anthropic/before', 'anthropic/before'))
        self.assertEqual(self.view.status.text(), 'Der Anbieter hat den Schlüssel nicht angenommen.')
        self.assertEqual(self.view.key.text(), SECRET)  # to be corrected, not typed again
        self.assertTrue(self.view.apply.isEnabled())
        self.assertTrue(self.view.cancel.isHidden())
        self.assertNotIn(SECRET, self.shown())
        # A service that ends without an answer is said, too.
        self.view.apply.click(); Request.made[-1].closed()
        self.assertIn(said('antwortet nicht', 'not responding'), self.view.status.text())

    def test_a_saved_access_that_stops_answering_is_no_longer_called_tested(self):
        answered = said('Er hat beim Test geantwortet.', 'It answered when it was tested.')
        self.choose('openai'); self.view.apply.click()
        Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen')
        # A new key that is refused is taken back: what answered before still counts.
        self.view.key.setText(SECRET); self.view.apply.click()
        Request.made[-1].end(ok=False, message='Nein.')
        self.assertIn(answered, self.view.state.text())
        # The line speaks of the saved access, not of the test that just failed below it.
        self.assertIn(said('Gespeicherter Zugang:', 'Saved access:'), self.view.state.text())
        # Nothing was asked: what was tested stays tested.
        self.view.key.clear(); self.view.apply.click()
        Request.made[-1].end(ok=False, message='Diese Adresse stimmt nicht.', asked=False, provider='openai')
        self.assertIn(answered, self.view.state.text())
        self.view.apply.click()
        Request.made[-1].end(ok=False, message='Kein Guthaben.', asked=True, provider='openai')
        self.assertNotIn(answered, self.view.state.text())
        self.assertIn(said('nicht geantwortet', 'did not answer'), self.view.state.text())

    def test_cancel_and_closing_give_the_running_test_up(self):
        self.choose('openai'); self.view.key.setText(SECRET); self.view.apply.click()
        self.view.cancel.click()
        self.assertEqual(Request.made[-1].sent, [{'op': 'cancel'}])
        Request.made[-1].end(ok=False, cancelled=True)
        self.assertIn(said('Abgebrochen', 'Cancelled'), self.view.status.text())
        self.view.apply.click()
        self.dialog.reject()
        self.assertTrue(Request.made[-1].given_up)
        self.assertEqual(self.view.key.text(), '')
        self.assertEqual(self.saved(), ('anthropic/before', 'anthropic/before'))

    def test_a_program_of_her_own_is_reached_by_address_and_becomes_the_local_model(self):
        self.choose('lumen-local')
        self.assertFalse(self.view.address.isHidden())
        self.view.address.setText('localhost:11434'); self.view.apply.click()
        self.assertEqual(Request.made[-1].request['address'], 'localhost:11434')
        server = {'url': 'http://127.0.0.1:11434/v1', 'models': ['small']}
        Request.made[-1].end(ok=True, model='lumen-local-ab/small', name='small', server=server, loopback=True)
        policy = Store().setting('modelPolicy', {})
        self.assertEqual((policy['model'], policy['local_model'], policy['local_server']),
                         ('lumen-local-ab/small', 'lumen-local-ab/small', server))
        self.assertEqual(self.dialog.resource_pages.model_controls['local_model'].currentText(), 'lumen-local-ab/small')
        # The engine's name per address is one entry of the list, also after a new start.
        self.view.fill_providers()
        self.assertEqual(self.view.provider.currentData(), 'lumen-local')
        self.assertEqual(self.view.provider.findData('lumen-local-ab'), -1)
        self.assertIn(said('Lokales Programm', 'Local program'), self.view.state.text())
        # A program on another computer does not become the model of "local service only".
        self.view.apply.click()
        Request.made[-1].end(ok=True, model='lumen-local-cd/big', name='big', loopback=False,
                             server={'url': 'http://192.168.1.2:11434/v1', 'models': ['big']})
        policy = Store().setting('modelPolicy', {})
        self.assertEqual((policy['model'], policy['local_model']), ('lumen-local-cd/big', 'lumen-local-ab/small'))

    def test_success_says_when_another_answers(self):
        Store().set_setting('modelPolicy', {'privacy': 'local', 'local_model': 'lumen-local/x'})
        self.choose('openai'); self.view.apply.click()
        self.assertEqual(Request.made[-1].request['key'], '')  # test the access that is already saved
        Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen')
        self.assertIn(said('Nur lokaler Dienst', 'Local service only'), self.view.status.text())
        self.assertEqual(Store().setting('modelPolicy', {})['privacy'], 'local')
        Store().set_setting('modelPolicy', {})
        with patch('lumen_conversation_binding.has_pairing', lambda: True):
            self.view.apply.click(); Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen')
            self.assertIn('Lumen Server', self.view.status.text())
            self.assertFalse(self.view.server_link.isHidden())

    def test_success_names_the_price_and_the_server_first(self):
        Store().set_setting('modelPolicy', {'privacy': 'local', 'local_model': 'lumen-local-ab/x'})
        with patch('lumen_conversation_binding.has_pairing', lambda: True):
            self.choose('openai'); self.view.apply.click()
            Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen', price={'input': 1.25, 'output': 10.0})
        text = self.view.status.text()
        self.assertIn('1.25', text); self.assertIn('10', text)
        self.assertIn('Lumen Server', text)  # a paired device asks its server, whatever the policy here says
        self.assertNotIn(said('Nur lokaler Dienst', 'Local service only'), text)

    def test_an_untested_key_is_called_untested(self):
        self.choose('openai'); self.view.key.setText(SECRET); self.view.apply.click()
        Request.made[-1].end(ok=True, tested=False)
        self.assertIn(said('Wähle jetzt ein Modell', 'Now choose a model'), self.view.status.text())
        self.assertEqual(self.saved(), ('anthropic/before', 'anthropic/before'))
        self.view.apply.click()
        Request.made[-1].end(ok=True, tested=False, model='openai/picked')
        self.assertIn(said('nicht getestet', 'not tested'), self.view.status.text())
        self.assertIn(said('Noch nicht getestet', 'Not tested yet'), self.view.state.text())
        self.assertEqual(self.saved(), ('openai/picked', 'openai/picked'))
        self.assertEqual(self.view.key.text(), '')

    def test_a_cancel_that_could_not_take_back_says_so(self):
        self.choose('openai'); self.view.key.setText(SECRET); self.view.apply.click()
        Request.made[-1].end(ok=False, cancelled=True, kept=True)
        self.assertNotIn(said('nichts geändert', 'Nothing was changed'), self.view.status.text())
        self.assertIn(said('noch gespeichert', 'still be saved'), self.view.status.text())

    def test_the_kind_of_access_is_the_one_the_engine_uses(self):
        key, account = said('API-Schlüssel', 'API key'), said('Anmeldung mit Konto', 'Account sign-in')
        self.choose('openai')
        for kind, shown, hidden in [('key', key, account), ('oauth', account, key), ('external', '', key)]:
            self.view.apply.click()
            Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen', kind=kind)
            state = self.view.state.text()
            self.assertIn(shown, state); self.assertNotIn(hidden, state)

    def test_the_list_is_read_again_after_opencodes_own_window(self):
        self.view.stale = True
        with patch.object(type(self.view), 'isActiveWindow', return_value=True):
            QApplication.sendEvent(self.view, QEvent(QEvent.ActivationChange))
            QApplication.processEvents()
        self.assertEqual(self.load.call_count, 1)
        # Back once more, after finishing there: read again, until a test has succeeded.
        with patch.object(type(self.view), 'isActiveWindow', return_value=True):
            QApplication.sendEvent(self.view, QEvent(QEvent.ActivationChange))
            QApplication.processEvents()
        self.assertEqual(self.load.call_count, 2)
        self.choose('openai'); self.view.apply.click()
        Request.made[-1].end(ok=True, model='openai/chosen', name='Chosen')
        self.assertFalse(self.view.stale)

    def test_sign_in_opens_the_browser_and_notices_the_end(self):
        self.choose('openai')
        self.assertTrue(self.view.sign_in.isHidden())
        self.view.ways = {'openai': [{'type': 'api'}, {'type': 'oauth', 'id': 'browser', 'label': 'Sign in'}]}
        self.view.provider_chosen()
        self.assertFalse(self.view.sign_in.isHidden())
        with patch('ai_access.QDesktopServices.openUrl', return_value=True) as opened:
            self.view.sign_in.click()
            request = Request.made[-1]
            self.assertEqual((request.request['method'], request.request['key']), ('browser', ''))
            request.line({'event': 'browser', 'url': 'https://sign.example.test/', 'instructions': 'Code 12'})
            self.assertEqual(opened.call_args.args[0].toString(), 'https://sign.example.test/')
            self.assertIn('Code 12', self.view.status.text())
            request.end(ok=True, model='openai/chosen', name='Chosen', kind='oauth')
        self.assertIn(said('Anmeldung mit Konto', 'Account sign-in'), self.view.state.text())

    def test_the_rest_opens_in_the_engines_own_window(self):
        with patch('lumen_service.program', return_value='/test/lumen-service'), \
                patch('PySide6.QtCore.QProcess.startDetached', return_value=(True, 42)) as launch:
            for action, button in [('login', self.view.login), ('switch', self.view.switch_account)]:
                button.click()
                launch.assert_called_with('/test/lumen-service', ['engine-auth', action, '--desktop'])

    def test_start_menu_and_search_lead_here(self):
        from settings_destinations import requested_page
        self.assertEqual(requested_page(self.dialog, ['--ai-access']), self.dialog.ai_page)
        self.assertIs(self.view.window(), self.dialog)
        menu = (Path(__file__).parents[1] / 'data/applications/lumen.desktop').read_text()
        self.assertIn('lumen-settings --ai-access', menu)
        self.assertNotIn('engine-auth login', menu)


class AssistantEngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or create_app()

    def test_a_repair_does_not_leave_the_page_waiting_for_the_old_engine(self):
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), \
                patch.object(SetupDialog, 'start_job'):
            dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            dialog.engine.shutdown = lambda: None
            dialog.ai.loading = True  # asked, and the answer ends with the shutdown
            dialog.install_engine()
            self.assertFalse(dialog.ai.loading)


class AiInventoryTest(unittest.TestCase):
    """What the page shows of what the engine lists."""
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or create_app()

    def test_every_connected_and_saved_provider_is_listed_and_the_configured_model_named(self):
        from ai_access import AiAccess
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), \
                patch('lumen_conversation_binding.has_pairing', lambda: False):
            answers = {'/config': {'model': 'github-copilot/x'}, '/provider/auth': {},
                       '/provider': {'all': [{'id': 'github-copilot', 'name': 'Copilot', 'models': {}},
                                             {'id': 'mistral', 'name': 'Mistral', 'models': {}}],
                                     'connected': ['github-copilot']}}

            class Engine:
                engine_facts, facts = {}, {}

                def ask(self, op, done, error=None): done({})
                def request(self, method, path, callback=None, error=None): callback(answers[path])

            settings = QSettings(tmp + '/prefs.ini', QSettings.IniFormat)
            view = AiAccess(lambda: Engine(), settings)
            view.load()
            self.assertGreaterEqual(view.provider.findData('github-copilot'), 0)
            self.assertEqual(view.provider.findData('mistral'), -1)
            self.assertIn('Copilot · x', view.state.text())
            settings.setValue('model', 'mistral/large')
            again = AiAccess(lambda: Engine(), settings)
            self.assertEqual(again.provider.currentData(), 'mistral')
            view.deleteLater(); again.deleteLater()

    def test_a_model_picked_but_not_applied_stays_after_opencodes_window(self):
        from ai_access import AiAccess
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), \
                patch('lumen_conversation_binding.has_pairing', lambda: False):
            answers = {'/config': {}, '/provider/auth': {},
                       '/provider': {'all': [{'id': 'openai', 'models': {'a': {'order': 0}, 'b': {'order': 1}}}],
                                     'connected': ['openai']}}

            class Engine:
                engine_facts, facts = {}, {}

                def ask(self, op, done, error=None): done({})
                def request(self, method, path, callback=None, error=None): callback(answers[path])

            settings = QSettings(tmp + '/prefs.ini', QSettings.IniFormat)
            settings.setValue('model', 'openai/a')
            view = AiAccess(lambda: Engine(), settings)
            view.load()
            view.model.setCurrentIndex(view.model.findData('b'))
            view.stale = True  # "In OpenCode verbinden" was opened, and this window is back
            view.load()
            self.assertEqual(view.model.currentData(), 'b')
            view.deleteLater()

    def test_models_of_a_connection_and_no_anonymous_access(self):
        from ai_access import AiAccess
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            settings = QSettings(tmp + '/prefs.ini', QSettings.IniFormat)
            inventory = {'all': [
                {'id': 'openai', 'name': 'OpenAI', 'models': {
                    'b': {'name': 'B', 'order': 1}, 'a': {'name': 'A', 'order': 0},
                    'old': {'name': 'Old', 'status': 'deprecated', 'order': 2}}},
                {'id': 'opencode', 'name': 'OpenCode Zen', 'models': {'free': {'name': 'Free'}}},
                {'id': 'other', 'name': 'Other', 'models': {}}],
                'connected': ['openai', 'opencode']}
            answers = {'/config': {}, '/provider': inventory,
                       '/provider/auth': {'other': [{'type': 'api'}]}}

            class Engine:
                engine_facts = {'account_actions': True}

                def ask(self, op, done, error=None): done({})
                def request(self, method, path, callback=None, error=None):
                    # As the service does: every answer brings its own facts.
                    self.facts = {'/config': {'opencode_endpoint': bool(answers['/config'])},
                                  '/provider': {'anonymous_opencode': True}}.get(path, {})
                    callback(answers[path])

            engine = Engine()
            view = AiAccess(lambda: engine, settings)
            self.assertTrue(view.more.isHidden())
            view.load()
            self.assertFalse(view.more.isHidden())
            self.assertEqual(view.available(), ['openai/a', 'openai/b'])
            view.provider.setCurrentIndex(view.provider.findData('openai'))
            self.assertEqual([view.model.itemData(i) for i in range(view.model.count())], ['', 'a', 'b'])
            self.assertGreaterEqual(view.provider.findData('other'), 0)
            self.assertEqual([view.provider.itemData(i) for i in range(3)], ['ollama-cloud', 'anthropic', 'openai'])
            answers['/config'] = {'provider': {'opencode': {'options': {'baseURL': 'http://model.lan/v1'}}}}
            view.load()
            self.assertIn('opencode/free', view.available())
            view.deleteLater()


if __name__ == '__main__': unittest.main()
