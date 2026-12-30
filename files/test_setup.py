import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
import time
from contextlib import closing
from unittest.mock import patch
from test_wait import until

import lumen_setup as setup
from lumen_i18n import language


class SetupTest(unittest.TestCase):
    def test_pdf_features_are_built_in_without_optional_packages(self):
        with patch.object(setup,'executable',side_effect=AssertionError('PDF must not probe optional tools')):
            self.assertEqual(setup.missing_packages(['reader','workshop','translate_pdf','documents']),[])

    # The engine database choice is the service's (native/service/src/engine.rs:
    # the_managed_engine_keeps_away_from_a_foreign_database_without_changing_it).

    def test_managed_engine_install_is_verified_atomic_and_used_by_lumen(self):
        import tarfile
        from types import SimpleNamespace
        from lumen_service import engine_info, engine_package
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'XDG_DATA_HOME':tmp, 'LUMEN_OPENCODE_BIN':''}):
            offer = engine_package()
            ENGINE_VERSION = offer['version']
            opencode_binary = lambda: engine_info()['binary']
            target = Path(offer['managed']); target.parent.mkdir(parents=True)
            target.write_bytes(b'previous-engine'); target.chmod(0o700)
            def archive(_url, path, checksum, size):
                self.assertIn('/v'+ENGINE_VERSION+'/', _url)
                self.assertEqual(len(checksum), 64); self.assertGreater(size, 50_000_000)
                with tarfile.open(path, 'w:gz') as bundle:
                    data=b'verified-test-engine'; info=tarfile.TarInfo('opencode'); info.size=len(data)
                    bundle.addfile(info, io.BytesIO(data))
            with patch.object(setup.platform, 'machine', return_value='x86_64'), \
                    patch.object(setup, 'download', side_effect=archive), patch.object(setup, 'report'), \
                    patch.object(setup.subprocess, 'run', return_value=SimpleNamespace(stdout='wrong',returncode=0)) as version:
                with self.assertRaises(ValueError): setup.install_engine()
                self.assertEqual(target.read_bytes(), b'previous-engine')
                version.return_value.stdout=ENGINE_VERSION+'\n'; setup.install_engine()
                self.assertEqual(target.read_bytes(), b'verified-test-engine')
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)
                self.assertEqual(opencode_binary(), str(target))
                self.assertEqual(setup.executable('opencode'), str(target))
                self.assertEqual(list(target.parent.iterdir()), [target])
                with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN':'/explicit/opencode'}):
                    self.assertEqual(opencode_binary(), '/explicit/opencode')
                    with self.assertRaises(RuntimeError): setup.install_engine()
            with patch('sys.argv', ['lumen_setup.py','packages','engine']), \
                    patch.object(setup, 'install_engine') as install, patch.object(setup, 'install_packages') as packages, \
                    patch.object(setup, 'report'):
                self.assertEqual(setup.main(), 0)
                install.assert_called_once(); packages.assert_called_once_with([])

    def test_managed_v2_repair_rejects_unverified_bytes_before_execution(self):
        import tarfile
        from lumen_service import engine_package
        from setup_diagnostics import version_text
        self.assertEqual(version_text('opencode v2.6.7\n'), '2.6.7')
        self.assertEqual(version_text('opencode v2.6.7 private'), 'unavailable')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'XDG_DATA_HOME':tmp, 'LUMEN_OPENCODE_BIN':''}):
            root = Path(tmp)
            old = root/'lumen/engine/1.18.34/opencode'
            old.parent.mkdir(parents=True)
            old.write_bytes(b'previous')
            history = root/'opencode/lumen-v2.db'
            history.parent.mkdir()
            history.write_bytes(b'preserve-me')
            info = engine_package()
            target = Path(info['managed'])
            self.assertNotEqual(old, target)
            self.assertTrue(info['repair'])
            if 'x86_64' not in info['assets']:
                with self.assertRaises(RuntimeError): setup.install_engine()
                return
            def invalid(url, path, checksum, size):
                self.assertIn('/v'+info['version']+'/',url)
                self.assertEqual([size,checksum],info['assets']['x86_64'][1:])
                with tarfile.open(path,'w:gz') as bundle:
                    payload=b'#!/bin/sh\ntouch "$XDG_DATA_HOME/executed"\n'
                    item=tarfile.TarInfo('opencode');item.size=len(payload)
                    bundle.addfile(item,io.BytesIO(payload))
            with patch.object(setup,'download',side_effect=invalid), patch.object(setup,'report'):
                with self.assertRaises(ValueError): setup.install_engine()
            self.assertFalse((root/'executed').exists())
            self.assertFalse(target.exists())
            self.assertEqual(old.read_bytes(),b'previous')
            self.assertEqual(history.read_bytes(),b'preserve-me')

    def test_engine_setup_preserves_qualified_same_version_build(self):
        from lumen_service import engine_info
        import hashlib
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'XDG_DATA_HOME':tmp, 'LUMEN_OPENCODE_BIN':''}):
            ENGINE_VERSION = engine_info()['version']
            target=Path(engine_info()['managed']);target.parent.mkdir(parents=True)
            target.write_bytes(b'qualified-engine')
            with patch.object(setup.platform, 'machine', return_value='x86_64'), \
                    patch('lumen_service.engine_package',return_value=engine_info()), \
                    patch.dict(setup.QUALIFIED_ENGINE_SHA256, {(ENGINE_VERSION,'x86_64'):hashlib.sha256(target.read_bytes()).hexdigest()}), \
                    patch.object(setup, 'download') as download, patch.object(setup, 'report'):
                setup.install_engine()
                download.assert_not_called()
                self.assertEqual(target.read_bytes(),b'qualified-engine')

    def test_desktop_job_uses_existing_backup_flow_and_reports_failure(self):
        with patch('sys.argv', ['lumen_setup.py', 'desktop', '--theme', 'atelier']), \
                patch('lumen_desktop_setup.configure_desktop') as configure, patch.object(setup, 'report') as report:
            self.assertEqual(setup.main(), 0)
            self.assertEqual(configure.call_args.args[0], 'atelier')
            self.assertFalse(report.call_args.kwargs['cancellable'])
            configure.side_effect = lambda _design, saved: saved('the way back')
            self.assertEqual(setup.main(), 0)
            self.assertIn('the way back', [call.kwargs.get('restore') for call in report.call_args_list])
            configure.side_effect = RuntimeError('Plasma nicht erreichbar')
            self.assertEqual(setup.main(), 1)
            self.assertIn('Plasma nicht erreichbar', report.call_args.args[0])

    def test_download_is_verified_and_atomic(self):
        data = b'a multilingual speech model'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'model'; path.write_bytes(b'previous model')
            def response(*_args, **_kwargs):
                stream = io.BytesIO(data); stream.url = 'https://example.test/model'; return stream
            with patch.object(setup.urllib.request, 'urlopen', side_effect=response), patch.object(setup, 'report'):
                for checksum, size in [('0' * 64, len(data)), (hashlib.sha256(data).hexdigest(), 1)]:
                    with self.assertRaises(ValueError): setup.download('https://example.test/model', path, checksum, size)
                    self.assertEqual(path.read_bytes(), b'previous model')
                    self.assertEqual(list(Path(tmp).iterdir()), [path])
                setup.download('https://example.test/model', path, hashlib.sha256(data).hexdigest(), len(data))
                self.assertEqual(path.read_bytes(), data)

    def test_multilingual_voice_is_ready_only_after_verified_files_and_smoke_test(self):
        payload = b'verified model'
        manifest = (('model.safetensors', hashlib.sha256(payload).hexdigest(), len(payload)),)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root/'qwen-env/bin').mkdir(parents=True)
            (root/'qwen-env/bin/python').touch()
            def download(url, target, checksum, size):
                target.write_bytes(payload)
            def failed_check(args, **kwargs):
                if '--check' in args: raise RuntimeError('GPU test failed')
            with patch.object(setup, 'speech_root', return_value=root), patch('speech_model.MODEL_FILES', manifest), \
                    patch.object(setup, 'download', side_effect=download) as fetch, patch.object(setup, 'report'), \
                    patch.object(setup, 'run', side_effect=failed_check) as run:
                with self.assertRaises(RuntimeError): setup.install_multilingual_voice()
                self.assertFalse((root/'qwen-0.6b/.ready').exists())
                fetch.assert_called_once()
                run.side_effect = None
                setup.install_multilingual_voice()
                self.assertTrue((root/'qwen-0.6b/.ready').is_file())
                fetch.assert_called_once()  # A valid download is reused on retry.

    def test_existing_tools_and_models_are_reused_without_install_or_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); model = root / 'ggml-small-q5_1.bin'; model.write_bytes(b'model')
            (root/'vad-env').mkdir(); (root/'vad-env/.ready').write_text('webrtcvad-wheels==2.0.14\n')
            with patch.object(setup, 'speech_root', return_value=root), patch.object(setup, 'executable', return_value='/existing/tool'), \
                    patch.object(setup, 'MODEL_SIZE', 5), patch.object(setup, 'MODEL_HASH', hashlib.sha256(b'model').hexdigest()), \
                    patch.object(setup, 'download') as download, patch.object(setup, 'run') as run, patch.object(setup, 'report'):
                self.assertEqual(setup.missing_packages(['engine', 'documents']), [])
                setup.install_dictation()
                download.assert_not_called(); run.assert_not_called()
                with self.assertRaises(ValueError): setup.install_packages(['unapproved-package'])

    def test_pause_detector_is_marked_ready_only_after_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root/'vad-env/bin').mkdir(parents=True)
            (root/'vad-env/bin/python').touch()
            def fail_check(args, **kwargs):
                if '-c' in args: raise RuntimeError('VAD unavailable')
            with patch.object(setup, 'speech_root', return_value=root), patch.object(setup, 'executable', return_value=''), \
                    patch.object(setup, 'install_packages'), patch.object(setup, 'report'), \
                    patch.object(setup, 'run', side_effect=fail_check) as run:
                with self.assertRaises(RuntimeError): setup.install_vad()
                self.assertFalse((root/'vad-env/.ready').exists())
                run.side_effect = None; setup.install_vad()
                self.assertEqual((root/'vad-env/.ready').read_text(), 'webrtcvad-wheels==2.0.14\n')
                (root/'vad-env/.ready').write_text('webrtcvad-wheels==2.0.13\n')
                with patch.object(setup, 'executable', return_value='/existing/python'):
                    run.reset_mock(); setup.install_vad()
                    self.assertTrue(any('webrtcvad-wheels==2.0.14' in call.args[0] for call in run.call_args_list))
                    run.reset_mock(); setup.install_vad(); run.assert_not_called()

    def test_discovery_uses_same_user_install_for_setup_and_dictation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'XDG_DATA_HOME': tmp}), \
                patch.object(setup.shutil, 'which', return_value=None):
            binary = setup.speech_root() / ('whisper-' + setup.VERSION)
            binary.parent.mkdir(parents=True); binary.write_text('#!/bin/sh\nexit 0\n'); binary.chmod(0o755)
            self.assertEqual(setup.executable('whisper-cli'), str(binary))
            binary.chmod(0o644)
            self.assertFalse(setup.executable('whisper-cli'))

    def test_quality_model_is_verified_and_preserves_existing_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); small = root / 'ggml-small-q5_1.bin'; small.write_bytes(b'old')
            # The pause detector is already installed for this model-upgrade test.
            (root / 'vad-env').mkdir()
            (root / 'vad-env/.ready').write_text('webrtcvad-wheels==2.0.14\n')
            def download(url, path, checksum, size):
                self.assertTrue(url.endswith('/' + setup.QUALITY_MODEL))
                self.assertEqual((checksum,size),(setup.QUALITY_HASH,setup.QUALITY_SIZE))
                path.write_bytes(b'quality')
            with patch.object(setup,'speech_root',return_value=root), patch.object(setup,'executable',return_value='/existing/tool'), \
                    patch.object(setup,'download',side_effect=download) as fetch, patch.object(setup,'report') as report:
                setup.install_dictation(str(small),quality=True)
                fetch.assert_called_once(); self.assertEqual(small.read_bytes(),b'old')
                self.assertEqual(report.call_args.kwargs['model'],str(root/setup.QUALITY_MODEL))


class SetupDialogTest(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory(prefix='lumen-setup-test-')
        self.addCleanup(state.cleanup)
        environment = patch.dict(os.environ, {'LUMEN_DATA': state.name})
        environment.start(); self.addCleanup(environment.stop)

    def test_welcome_opens_selected_document_without_provider_setup(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import WelcomeDialog
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp+'/prefs.ini', QSettings.IniFormat)
            dialog = WelcomeDialog(settings=settings)
            self.assertTrue(dialog.open_button.isDefault())
            filename = str(Path(tmp)/'A document.pdf')
            with patch('tools_reader.document_path', side_effect=['', filename]), patch('setup_dialog.QProcess.startDetached', return_value=(True, 42)) as launch:
                dialog.open_document()
                launch.assert_not_called()
                dialog.open_document()
                program, arguments = launch.call_args.args
                self.assertEqual(Path(program).name, 'lumen-reader')
                self.assertEqual(arguments, [filename])
            self.assertTrue(settings.value('setupSeen', type=bool))
            self.assertFalse(settings.value('setupCompleted', False, type=bool))
            dialog.deleteLater()

    @classmethod
    def setUpClass(cls):
        from app import create_app
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or create_app()

    def engine(self, answer):
        """A caller's engine on a loopback port; `answer(path)` is the JSON of each GET."""
        import json, threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                raw = json.dumps(answer(self.path.split('?')[0])).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def settle(self, dialog):
        from PySide6.QtTest import QTest
        deadline = time.monotonic() + 5
        while dialog.checking and time.monotonic() < deadline: QTest.qWait(10)
        self.assertFalse(dialog.checking)

    def test_wizard_preserves_config_and_only_saves_auth_after_click(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            settings = QSettings(tmp + '/preferences.ini', QSettings.IniFormat)
            settings.setValue('model', 'ollama-cloud/existing'); settings.setValue('autoApproveTools', False)
            dialog = SetupDialog(settings=settings)
            calls = []
            def request(method, path, body=None, callback=None, error=None):
                calls.append((method, path, body))
                if path == '/provider': callback({'all': [{'id': 'ollama-cloud', 'name': 'Ollama Cloud',
                    'models': {'existing': {'name': 'Existing'}}}], 'connected': ['ollama-cloud']})
                elif path in ('/config', '/provider/auth'): callback({})
                elif path == '/auth/ollama-cloud': callback(True)
                else: self.fail('Unexpected endpoint: ' + path)
            def ensure(callback): dialog.engine.reachable = True; callback()
            with patch.object(dialog.engine, 'ensure_server', side_effect=ensure), patch.object(dialog.engine, 'request', side_effect=request):
                self.assertEqual(calls, [])
                dialog.load_engine()
                self.assertEqual(dialog.models.currentData(), 'ollama-cloud/existing')
                self.assertTrue(all(method == 'GET' for method, _, _ in calls))
                self.assertTrue(dialog.login.isHidden())
                dialog.engine.engine_facts = {'account_actions': True}
                dialog.load_engine()
                with patch('lumen_service.program', return_value='/test/lumen-service'), \
                        patch('setup_dialog.QProcess.startDetached', return_value=(True, 42)) as launch:
                    for action, button in [('login', dialog.login), ('switch', dialog.switch_account)]:
                        self.assertFalse(button.isHidden())
                        button.click()
                        launch.assert_called_with('/test/lumen-service', ['engine-auth', action, '--desktop'])
                    self.assertEqual(launch.call_count, 2)
                    self.assertTrue(all(method == 'GET' for method, _, _ in calls))
                dialog.key.setText('test-only-key'); dialog.connect_provider.click()
                self.assertEqual([c for c in calls if c[0] == 'PUT'],
                                 [('PUT', '/auth/ollama-cloud', {'type': 'api', 'key': 'test-only-key'})])
                self.assertEqual(dialog.key.text(), '')
            dialog.reject()
            self.assertEqual(settings.value('model'), 'ollama-cloud/existing')
            self.assertFalse(settings.value('autoApproveTools', type=bool))
            self.assertTrue(settings.value('setupSeen', type=bool))
            self.assertFalse(settings.value('setupCompleted', False, type=bool))
            from setup_dialog import offer_setup
            with patch('setup_dialog.QSettings', return_value=settings), patch('setup_dialog.WelcomeDialog') as opened:
                offer_setup(None); opened.assert_not_called()
                settings.setValue('setupSeen', False)
                offer_setup(None); opened.assert_called_once()
            reopened = SetupDialog(settings=settings, page=4)
            reopened.next.click()
            self.assertTrue(settings.value('setupCompleted', type=bool))
            dialog.deleteLater(); reopened.deleteLater()

    def test_fresh_profile_requires_explicit_model_selection_even_with_a_free_catalogue(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp+'/prefs.ini', QSettings.IniFormat)
            dialog = SetupDialog(settings=settings)
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            inventory = {'all': [{'id': 'opencode', 'name': 'OpenCode Zen', 'models': {
                'free-a': {'name': 'Free A', 'cost': {'input': 0, 'output': 0}, 'capabilities': {'toolcall': True}},
                'free-b': {'name': None, 'cost': {'input': 0, 'output': 0}, 'capabilities': {'toolcall': True}},
                'paid': {'cost': {'input': 1, 'output': 2}}, 'unavailable': None}}],
                'connected': ['opencode'], 'default': {'opencode': 'free-b'}}
            def request(method, path, body=None, callback=None, error=None):
                self.assertEqual((method, path), ('GET', '/provider/auth'))
                callback({})
            with patch.object(dialog.engine, 'request', side_effect=request):
                dialog.loaded_providers(inventory)
                self.assertEqual(dialog.models.currentData(), '')
                self.assertFalse(settings.contains('model'))
                self.assertIn({'de': 'Wähle ein Modell', 'en': 'Choose a model'}[language()], dialog.model_summary.text())
                self.assertTrue(dialog.model_details.toggle.isChecked())
                self.assertEqual(dialog.key.text(), '')
                dialog.models.setCurrentIndex(dialog.models.findData('opencode/free-a'))
                dialog.loaded_providers(inventory)
                self.assertEqual(dialog.models.currentData(), 'opencode/free-a')
                dialog.stack.setCurrentIndex(1); dialog.change_page(1)
                self.assertEqual(settings.value('model'), 'opencode/free-a')
                inventory['all'][0]['models'] = {}
                dialog.loaded_providers(inventory)
                self.assertFalse(dialog.models.isEnabled())
                self.assertIn({'de': 'keine verfügbaren Modelle', 'en': 'no available models'}[language()], dialog.status.text())
                self.assertEqual(settings.value('model'), 'opencode/free-a')

    def test_anonymous_catalogue_keeps_saved_choice_and_offers_connection_instead(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        from test_model_default import catalogue
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp+'/prefs.ini', QSettings.IniFormat)
            settings.setValue('model', 'opencode/free')
            dialog = SetupDialog(settings=settings)
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            inventory = catalogue()
            inventory['all'][0]['options'] = {'apiKey': 'public'}
            def request(method, path, body=None, callback=None, **kwargs):
                self.assertEqual((method, path), ('GET', '/provider/auth'))
                callback({})
            with patch.object(dialog.engine, 'request', side_effect=request):
                # The service names the anonymous loader with the provider list (native/service:
                # the_anonymous_opencode_access_needs_an_explicit_endpoint).
                dialog.engine.facts = {'anonymous_opencode': True}
                dialog.loaded_providers(inventory)
                self.assertEqual(settings.value('model'), 'opencode/free')
                self.assertFalse(dialog.models.isEnabled())
                self.assertIn({'de': 'anonyme OpenCode-Zugang', 'en': 'Anonymous OpenCode access'}[language()], dialog.model_summary.text())
                self.assertIn('opencode/free', dialog.model_summary.text())
                self.assertTrue(dialog.auth_toggle.isChecked())
                self.assertTrue(dialog.connect_provider.isEnabled())
                inventory['all'][0]['options'] = {'apiKey': 'synthetic-user-key'}
                dialog.engine.facts = {'anonymous_opencode': False}
                dialog.loaded_providers(inventory)
                self.assertEqual(dialog.models.currentData(), 'opencode/free')
                self.assertEqual(settings.value('model'), 'opencode/free')

    def test_explicit_custom_opencode_endpoints_override_only_the_public_sdk_default(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        from test_model_default import catalogue
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp+'/prefs.ini', QSettings.IniFormat)
            settings.setValue('model', 'opencode/free')
            dialog = SetupDialog(settings=settings)
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            inventory = catalogue()
            inventory['all'][0]['options'] = {'apiKey': 'public', 'baseURL': 'https://unproven.example.test/v1'}
            state = {'config': {}}
            # The service reads the engine and judges endpoint and loader itself.
            dialog.engine.server_url = self.engine(lambda path: state['config'] if path == '/config' else
                                                   inventory if path == '/provider' else {})
            for endpoint in ('http://127.0.0.1:8080/v1', 'http://model.lan:8080/v1', 'https://models.example.test/v1'):
                state['config'] = {'provider': {'opencode': {'options': {'baseURL': endpoint}}}}
                dialog.load_engine(); self.settle(dialog)
                self.assertEqual(dialog.models.currentData(), 'opencode/free')
                self.assertNotIn({'de': 'deaktiviert', 'en': 'disabled'}[language()], dialog.model_summary.text())
                self.assertEqual(settings.value('model'), 'opencode/free')
            state['config'] = {}
            dialog.load_engine(); self.settle(dialog)
            self.assertFalse(dialog.models.isEnabled())
            self.assertIn({'de': 'deaktiviert', 'en': 'disabled'}[language()], dialog.model_summary.text())
            self.assertEqual(settings.value('model'), 'opencode/free')

    def test_direct_model_setup_loads_automatically_and_keeps_engine_choice(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        from test_model_default import catalogue
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp+'/data'}), \
                patch('setup_dialog.executable', return_value='/test/opencode'):
            settings = QSettings(tmp+'/prefs.ini', QSettings.IniFormat)
            dialog = SetupDialog(settings=settings, page=1)
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            paths = []
            def request(method, path, body=None, callback=None, **kwargs):
                paths.append(path)
                callback({'model': 'opencode/paid'} if path == '/config' else catalogue() if path == '/provider' else {})
            with patch.object(dialog.engine, 'ensure_server', side_effect=lambda cb: cb()), \
                    patch.object(dialog.engine, 'request', side_effect=request):
                QTest.qWait(10)
            self.assertEqual(paths, ['/config', '/provider', '/provider/auth'])
            self.assertEqual(dialog.models.currentData(), 'opencode/paid')
            self.assertFalse(settings.contains('model'))
            dialog.models.setCurrentIndex(dialog.models.findData('opencode/free'))
            dialog.models.activated.emit(dialog.models.currentIndex())
            self.assertEqual(settings.value('model'), 'opencode/free')
            self.assertIn({'de': 'Dein Modell', 'en': 'Your model'}[language()], dialog.model_summary.text())

    def test_shareable_diagnostic_copies_metadata_without_credentials(self):
        import json
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        from setup_diagnostics import version_text
        with tempfile.TemporaryDirectory() as tmp:
            settings=QSettings(tmp+'/prefs.ini',QSettings.IniFormat)
            secret='DO_NOT_SHARE_CREDENTIAL_OR_PRIVATE_PATH'
            settings.setValue('model',secret)
            dialog=SetupDialog(settings=settings)
            self.addCleanup(dialog.deleteLater);self.addCleanup(dialog.reject)
            dialog.key.setText(secret);dialog.engine.password=secret
            data={'all':[{'id':secret,'name':secret,'models':{'private-model':{'name':secret,'apiKey':secret}}}],
                  'connected':[secret],'default':{secret:secret},'message':secret}
            # The service sends only counts with an answer (native/service: the_diagnosis_keeps_counts_only).
            dialog.record_diagnostic(dict(endpoint='/provider',http=200,network_error=0,bytes=123,format='json',json_type='dict'))
            dialog.record_diagnostic(dict(endpoint='/auth/<provider>',http=401,network_error=0,bytes=100,format='json',json_type='dict'))
            dialog.diagnostic_stage='save_auth';dialog.engine_failed(secret)
            binary=Path(tmp)/'test-engine';binary.write_text('#!/bin/sh\nprintf "2.1.0\\n"\n');binary.chmod(0o755)
            with patch.dict(os.environ,{'LUMEN_OPENCODE_BIN':str(binary)}):
                dialog.copy_diagnostic.click()
                deadline=time.monotonic()+5
                while dialog.diagnostic_process and time.monotonic()<deadline:QTest.qWait(10)
                self.assertIsNone(dialog.diagnostic_process)
            raw=QApplication.clipboard().text();report=json.loads(raw)
            self.assertEqual(report['engine_version'],'2.1.0')
            self.assertEqual(report['stage'],'save_auth');self.assertEqual(report['outcome'],'failed')
            self.assertEqual(report['requests'][-1]['http'],401)
            self.assertNotIn(secret,raw);self.assertNotIn(tmp,raw);self.assertNotIn('private-model',raw)
            self.assertEqual(dialog.key.text(),secret)
            self.assertEqual(version_text('2.1.0 '+secret),'unavailable')
            QApplication.clipboard().clear()

    def test_diagnostic_version_timeout_still_produces_report(self):
        import json,sys
        from PySide6.QtCore import QSettings,QTimer
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            binary=Path(tmp)/'slow-engine'
            binary.write_text('#!'+sys.executable+'\nimport time\ntime.sleep(60)\n');binary.chmod(0o755)
            dialog=SetupDialog(settings=QSettings(tmp+'/prefs.ini',QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater);self.addCleanup(dialog.reject)
            with patch.dict(os.environ,{'LUMEN_OPENCODE_BIN':str(binary)}):
                dialog.copy_diagnostic.click()
                self.assertIsNotNone(dialog.diagnostic_process)
                dialog.diagnostic_process.findChild(QTimer).start(30)
                deadline=time.monotonic()+3
                while dialog.diagnostic_process and time.monotonic()<deadline:QTest.qWait(10)
                self.assertIsNone(dialog.diagnostic_process)
            self.assertEqual(json.loads(QApplication.clipboard().text())['engine_version'],'unavailable')
            self.assertTrue(dialog.copy_diagnostic.isEnabled())
            QApplication.clipboard().clear()

    def test_diagnostic_survives_missing_metadata_after_update(self):
        import json, sys
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp)/'engine'
            binary.write_text('#!/bin/sh\nprintf "1.18.34\\n"\n'); binary.chmod(0o700)
            dialog = SetupDialog(settings=QSettings(tmp+'/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            # An open wizard can retain the old backend across an on-disk update.
            del dialog.engine.startup_diagnostic
            for unreadable in (False, True):
                with self.subTest(unreadable=unreadable), \
                        patch.dict(os.environ, {'LUMEN_OPENCODE_BIN': str(binary)}), \
                        patch.object(Path, 'read_bytes', side_effect=OSError('private-path') if unreadable else None,
                                     return_value=b'source'), patch.object(sys, 'excepthook') as errors:
                    QApplication.clipboard().clear()
                    dialog.copy_diagnostic.click()
                    deadline = time.monotonic()+3
                    while dialog.diagnostic_process and time.monotonic()<deadline: QTest.qWait(10)
                    self.assertIsNone(dialog.diagnostic_process)
                    errors.assert_not_called()
                    report = json.loads(QApplication.clipboard().text())
                    self.assertEqual(report['startup']['outcome'], 'unavailable')
                    if unreadable: self.assertEqual(report['code_fingerprint'], 'unavailable')
                    self.assertIn({'de': 'Diagnose kopiert', 'en': 'Diagnostics copied'}[language()], dialog.status.text())
                    self.assertTrue(dialog.copy_diagnostic.isEnabled())
            QApplication.clipboard().clear()

    def test_diagnostic_deadline_does_not_wait_for_process_exit(self):
        import json, sys
        from PySide6.QtCore import QProcess, QSettings, QTimer
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp)/'engine'
            binary.write_text('#!'+sys.executable+'\nimport time\ntime.sleep(60)\n'); binary.chmod(0o700)
            dialog = SetupDialog(settings=QSettings(tmp+'/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            class DelayedExit(QProcess):
                def kill(self): pass
            with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN': str(binary)}), \
                    patch('setup_dialog.worker_process', side_effect=DelayedExit):
                QApplication.clipboard().clear(); dialog.copy_diagnostic.click()
                proc = dialog.diagnostic_process
                self.assertTrue(proc.waitForStarted(1000))
                try:
                    proc.findChild(QTimer).start(20)
                    until(lambda: dialog.diagnostic_process is None)
                    self.assertIsNone(dialog.diagnostic_process)
                    report = QApplication.clipboard().text()
                    self.assertEqual(json.loads(report)['engine_version'], 'unavailable')
                    self.assertTrue(dialog.copy_diagnostic.isEnabled())
                finally:
                    QProcess.kill(proc); proc.waitForFinished(1000)
                self.assertEqual(QApplication.clipboard().text(), report)
            QApplication.clipboard().clear()

    def test_diagnostic_reports_internal_errors_and_can_retry(self):
        import json, sys
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp)/'engine'
            binary.write_text('#!/bin/sh\nprintf "1.18.34\\n"\n'); binary.chmod(0o700)
            dialog = SetupDialog(settings=QSettings(tmp+'/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            def copy():
                dialog.copy_diagnostic.click()
                deadline = time.monotonic()+3
                while dialog.diagnostic_process and time.monotonic()<deadline: QTest.qWait(10)
                self.assertIsNone(dialog.diagnostic_process)
                self.assertTrue(dialog.copy_diagnostic.isEnabled())
                self.assertNotIn({'de': 'wird erstellt', 'en': 'Preparing technical diagnostics'}[language()], dialog.status.text())
            with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN': str(binary)}), \
                    patch.object(sys, 'excepthook') as errors:
                with patch('setup_diagnostics.build_report', side_effect=RuntimeError('PRIVATE_CREDENTIAL')):
                    copy()
                raw = QApplication.clipboard().text()
                self.assertEqual(json.loads(raw)['diagnostic_error'], 'RuntimeError')
                self.assertNotIn('PRIVATE_CREDENTIAL', raw)
                self.assertIn({'de': 'Unvollständige Diagnose', 'en': 'Incomplete diagnostics'}[language()], dialog.status.text())
                with patch('setup_dialog.QApplication.clipboard') as clipboard:
                    clipboard.return_value.setText.side_effect = RuntimeError('clipboard unavailable')
                    copy()
                    self.assertIn({'de': 'konnte nicht kopiert', 'en': 'could not be copied'}[language()], dialog.status.text())
                copy()
                self.assertEqual(json.loads(QApplication.clipboard().text())['engine_version'], '1.18.34')
                self.assertIn({'de': 'Diagnose kopiert', 'en': 'Diagnostics copied'}[language()], dialog.status.text())
                errors.assert_not_called()
            QApplication.clipboard().clear()

    def test_engine_exit_diagnostic_survives_cleanup_and_retry_without_raw_output(self):
        import json, sys
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        from setup_diagnostics import build_report
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            secret = 'PRIVATE_KEY_AND_CONFIG_CONTENT'
            binary = Path(tmp) / 'engine'
            binary.write_text('#!' + sys.executable + '\nimport sys\n'
                'print("Configuration is invalid at /private/opencode.json\\n' + secret + '", file=sys.stderr)\n'
                'sys.exit(23)\n')
            binary.chmod(0o700)
            dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            def wait():
                deadline = time.monotonic() + 3
                while dialog.checking and time.monotonic() < deadline: QTest.qWait(10)
                self.assertFalse(dialog.checking)
            with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN': str(binary)}):
                dialog.load_engine(); wait()
                raw = build_report(dialog, '1.18.34'); report = json.loads(raw)
                self.assertEqual(report['startup']['outcome'], 'exited')
                self.assertEqual(report['startup']['exit_code'], 23)
                self.assertEqual(report['startup']['hint'], 'invalid_config')
                self.assertGreater(report['startup']['captured_bytes'], 0)
                self.assertIn({'de': 'Konfiguration', 'en': 'configuration'}[language()], dialog.status.text())
                self.assertNotIn(secret, raw); self.assertNotIn('/private', raw); self.assertNotIn(tmp, raw)
                binary.write_text('#!' + sys.executable + '\nimport os,signal\nos.kill(os.getpid(), signal.SIGKILL)\n')
                dialog.load_engine(); wait()
                report = json.loads(build_report(dialog, '1.18.34'))
                self.assertEqual(report['startup']['outcome'], 'crashed')
                self.assertEqual(report['startup']['exit_code'], 9)
                self.assertEqual(report['startup']['hint'], 'unknown')
                # The 25-second start limit: native/service startup_failures_are_classified_without_their_text.

    def test_provider_check_rejects_non_api_responses_and_recovers(self):
        import threading
        import json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        state = {'response': b'<html>OpenCode</html>', 'writes': [], 'auth_code': 200,
                 'auth_response': b'<html>test-only-secret</html>'}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                raw = state['response'] if self.path.split('?')[0] == '/provider' else b'{}'
                self.send_response(200); self.send_header('Content-Length', str(len(raw)))
                self.end_headers(); self.wfile.write(raw)
            def do_PUT(self):
                state['writes'].append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(state['auth_code']); self.end_headers(); self.wfile.write(state['auth_response'])
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            dialog = SetupDialog(settings=QSettings(tmp+'/prefs.ini', QSettings.IniFormat))
            self.addCleanup(dialog.deleteLater); self.addCleanup(dialog.reject)
            dialog.engine.server_url = f'http://127.0.0.1:{server.server_port}'
            def wait():
                deadline = time.monotonic()+5
                while dialog.checking and time.monotonic() < deadline: QTest.qWait(10)
                self.assertFalse(dialog.checking)
            if True:
                dialog.key.setText('test-only-secret')
                for raw in (b'<html>OpenCode</html>', b'null', b'', b'{broken'):
                    state['response'] = raw; dialog.load_engine(); wait()
                    self.assertIn({'de': 'API-Daten', 'en': 'API data'}[language()], dialog.status.text())
                    self.assertEqual(dialog.diagnostic_events[-1]['http'],200)
                    self.assertEqual(dialog.diagnostic_outcome,'failed')
                    self.assertEqual(dialog.diagnostic_stage,'provider_list')
                    self.assertTrue(dialog.check_engine.isEnabled())
                    self.assertFalse(dialog.connect_provider.isEnabled())
                    self.assertFalse(dialog.repair_engine.isHidden())
                    self.assertEqual(dialog.key.text(), 'test-only-secret')
                    self.assertEqual(state['writes'], [])
                for raw in (b'{}', b'{"all":null,"connected":[]}', b'{"all":[null],"connected":[]}'):
                    state['response'] = raw; dialog.load_engine(); wait()
                    self.assertNotIn('NoneType', dialog.status.text())
                    self.assertEqual(dialog.diagnostic_events[-1]['callback_error'],'ValueError')
                    self.assertFalse(dialog.connect_provider.isEnabled())
                state['response'] = json.dumps({'all':[{'id':'example', 'name':'Example',
                    'models':{'test':{'name':'Test'}}}], 'connected':['example']}).encode()
                dialog.load_engine(); wait()
                self.assertTrue(dialog.connect_provider.isEnabled())
                self.assertTrue(dialog.repair_engine.isHidden())
                self.assertEqual(dialog.models.currentData(), '')
                self.assertFalse(dialog.settings.contains('model'))
                self.assertIn({'de': 'Wähle ein Modell', 'en': 'Choose a model'}[language()], dialog.model_summary.text())
                dialog.models.setCurrentIndex(dialog.models.findData('example/test'))
                dialog.connect_provider.click(); wait()
                self.assertEqual(dialog.key.text(), 'test-only-secret')
                self.assertNotIn('test-only-secret', dialog.status.text())
                self.assertIn({'de': 'Zugang konnte nicht gespeichert', 'en': 'Credentials could not be saved'}[language()], dialog.status.text())
                # Empty 204 is a valid success, unlike an empty 200 response.
                state.update(auth_code=204, auth_response=b'')
                dialog.load_engine(); wait(); dialog.connect_provider.click(); wait()
                self.assertEqual(state['writes'], [{'type':'api','key':'test-only-secret'}]*2)
                self.assertEqual(dialog.key.text(), '')

    def test_desktop_is_only_changed_after_explicit_activation(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(tmp + '/preferences.ini', QSettings.IniFormat)
            settings.setValue('appearance', 'midnight')
            dialog = SetupDialog(settings=settings, page=3)
            with patch.object(dialog, 'start_job') as start:
                self.assertEqual(dialog.desktop_theme.currentData(), 'midnight')
                dialog.desktop_theme.setCurrentIndex(dialog.desktop_theme.findData('atelier'))
                dialog.next.click(); start.assert_not_called()
                dialog.back.click(); dialog.apply_desktop.click()
                start.assert_called_once_with('desktop')
                self.assertEqual(settings.value('appearance'), 'midnight')
            dialog.reject(); dialog.deleteLater()

    def test_the_wizard_shows_the_way_back_even_when_the_activation_stops_half_way(self):
        import json, sys
        from PySide6.QtCore import QSettings, QProcess, Qt
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        command = ('/home/alexandra/.local/share/lumen/bin/lumen-desktop-setup --restore '
                   '/home/alexandra/.local/state/lumen/settings-backups/desktop-1799999999999999999')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}):
            dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat), page=3)
            # A second activation saves the already changed desktop: the way back stays the first one.
            jobs = iter([(command, 1), (command + '0', 0)])
            class Worker(QProcess):
                def start(self, program, arguments):
                    restore, code = next(jobs)
                    super().start(sys.executable, ['-c', 'import sys; print(sys.argv[1]); sys.exit(int(sys.argv[2]))',
                                                   json.dumps({'message': 'x', 'restore': restore}), str(code)])
            dialog.resize(600, 600); dialog.show()
            with patch('setup_dialog.worker_process', side_effect=lambda parent: Worker(parent)):
                for activated in (False, True):
                    dialog.apply_desktop.click()
                    until = time.monotonic() + 5
                    while dialog.job and time.monotonic() < until: QTest.qWait(10)
                    said = dialog.desktop_status.text()
                    self.assertTrue(said.endswith(chr(10) + command), said)
                    self.assertEqual('Glass' in said or 'Glas' in said, activated)
                    self.assertTrue(dialog.desktop_status.textInteractionFlags() & Qt.TextSelectableByMouse)
                    QTest.qWait(50)
                    self.assertEqual(dialog.stack.currentWidget().horizontalScrollBar().maximum(), 0)
            dialog.reject(); dialog.deleteLater()

    def test_after_the_activation_the_window_keeps_its_buttons_on_small_screens(self):
        import sys
        from types import SimpleNamespace
        from PySide6.QtCore import QSettings, QProcess, QRect
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        class Worker(QProcess):
            def start(self, program, arguments):
                super().start(sys.executable, ['-c', 'pass'])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}), \
                patch('setup_dialog.worker_process', side_effect=lambda parent: Worker(parent)):
            for height, fitted in ((614, True), (720, True), (768, True), (1080, False), (1440, False)):
                dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat), page=3)
                screen = SimpleNamespace(geometry=lambda height=height: QRect(0, 0, 1366, height))
                with patch.object(dialog, 'screen', return_value=screen):
                    dialog.show(); before = dialog.size()
                    dialog.apply_desktop.click()
                    until = time.monotonic() + 5
                    while dialog.job and time.monotonic() < until: QTest.qWait(10)
                    QTest.qWait(50)
                self.assertEqual(dialog.isMaximized(), fitted, height)
                if fitted:
                    # What the bar leaves of the smallest of these screens: header and buttons still fit.
                    self.assertEqual(dialog.minimumHeight(), 0)
                    self.assertLess(dialog.minimumSizeHint().height(), 614 - 154)
                else:
                    self.assertEqual((dialog.size(), dialog.minimumHeight()), (before, 540))
                dialog.reject(); dialog.deleteLater()

    def test_recommended_install_customization_failure_retry_and_skip(self):
        from PySide6.QtCore import QSettings, QProcess
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog, RECOMMENDED
        import sys
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}), \
                patch('setup_dialog.executable', return_value=''):
            dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat))
            self.assertTrue(dialog.dependency_details.body.isHidden())
            self.assertEqual([key for key, item in dialog.features.items() if item.isChecked()],
                             [key for key in dialog.features if key in RECOMMENDED or not setup.FEATURES[key][1]])
            dialog.features['network'].setChecked(False)
            dialog.features['ocr'].setChecked(True)
            attempts = []; codes = iter([1, 0])
            class Worker(QProcess):
                def start(self, program, arguments):
                    attempts.append(arguments)
                    super().start(sys.executable, ['-c', 'import sys; sys.exit(' + str(next(codes)) + ')'])
            with patch('setup_dialog.worker_process', side_effect=lambda parent: Worker(parent)):
                for expected_page in (0, 1):
                    dialog.next.click()
                    self.assertFalse(dialog.next.isEnabled()); self.assertFalse(dialog.skip.isEnabled())
                    dialog.reject()  # A running installation must not close the wizard.
                    self.assertIsNotNone(dialog.job)
                    until = time.monotonic() + 5
                    while dialog.job and time.monotonic() < until: QTest.qWait(10)
                    self.assertIsNone(dialog.job)
                    self.assertEqual(dialog.stack.currentIndex(), expected_page)
                    self.assertTrue(dialog.next.isEnabled())
            self.assertEqual(attempts[0][1:], ['packages', 'engine', 'media', 'ocr'])
            self.assertEqual(attempts[0], attempts[1])
            dialog.back.click()
            with patch.object(dialog, 'start_job') as start:
                dialog.skip.click(); start.assert_not_called()
                self.assertEqual(dialog.stack.currentIndex(), 1)
            dialog.reject(); dialog.deleteLater()

    def test_cancelled_install_never_advances(self):
        from PySide6.QtCore import QSettings, QProcess
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        import sys
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}), \
                patch('setup_dialog.executable', return_value=''):
            dialog = SetupDialog(settings=QSettings(tmp + '/prefs.ini', QSettings.IniFormat))
            class Worker(QProcess):
                def start(self, program, arguments):
                    super().start(sys.executable, ['-c', 'import time; time.sleep(10)'])
            with patch('setup_dialog.worker_process', side_effect=lambda parent: Worker(parent)):
                dialog.next.click(); self.assertTrue(dialog.job.waitForStarted(1000))
                dialog.cancellable = True; dialog.cancel_job()
                until = time.monotonic() + 5
                while dialog.job and time.monotonic() < until: QTest.qWait(10)
                self.assertIsNone(dialog.job)
                self.assertEqual(dialog.stack.currentIndex(), 0)
                self.assertFalse(dialog.advance_after_job)
            dialog.reject(); dialog.deleteLater()

    def test_fresh_defaults_are_preserved_and_personalization_is_committed_only_on_finish(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        from lumen_store import Store
        from lumen_memory import options
        from persona_settings import load
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}):
            settings = QSettings(tmp + '/prefs.ini', QSettings.IniFormat)
            dialog = SetupDialog(settings=settings, page=4)
            self.assertEqual(options(Store()), {'enabled': False, 'learn': False, 'solutions': True, 'automatic': True})
            dialog.personal.memory.setCurrentIndex(2)
            dialog.personal.persona.preset.setCurrentIndex(1)
            dialog.personal.persona.choose_preset(1)
            dialog.reject()
            self.assertFalse(options(Store())['enabled']); self.assertEqual(load(settings)['preset'], 'guide')
            dialog.deleteLater()
            dialog = SetupDialog(settings=settings, page=4)
            dialog.personal.memory.setCurrentIndex(2)
            dialog.personal.automatic.setChecked(False)
            dialog.personal.solutions.setChecked(False)
            dialog.personal.persona.preset.setCurrentIndex(1)
            dialog.personal.persona.choose_preset(1)
            dialog.next.click()
            self.assertEqual(options(Store()), {'enabled': True, 'learn': True, 'solutions': False, 'automatic': False})
            self.assertEqual(load(settings)['preset'], 'professional')
            dialog.deleteLater()

    def test_concurrent_privacy_change_is_preserved(self):
        from PySide6.QtCore import QSettings
        from setup_dialog import SetupDialog
        from lumen_store import Store
        from lumen_memory import Memory, options
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}):
            settings = QSettings(tmp + '/prefs.ini', QSettings.IniFormat)
            dialog = SetupDialog(settings=settings, page=4)
            dialog.personal.memory.setCurrentIndex(2)
            Memory(Store()).configure(True, False)
            dialog.next.click()
            self.assertFalse(settings.value('setupCompleted', False, type=bool))
            self.assertEqual(options(Store()), {'enabled': True, 'learn': False, 'solutions': True, 'automatic': True})
            self.assertIn({'de': 'anderen Fenster', 'en': 'another window'}[language()], dialog.status.text())
            dialog.reject(); dialog.deleteLater()

    def test_microphone_test_uses_shared_process_flow_without_sending(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = root / 'pw-record'
            record.write_text('#!/usr/bin/python3\nimport signal,sys,time,wave\n'
                'with wave.open(sys.argv[-1], "wb") as w:\n'
                ' w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\\x00" * 3200)\n'
                'signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\nwhile True: time.sleep(.01)\n')
            transcribe = root / 'whisper-cli'
            transcribe.write_text('#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n'
                'Path(sys.argv[sys.argv.index("-of")+1]+".txt").write_text("Hallo Lumen")\n')
            for path in (record, transcribe): path.chmod(0o755)
            model = root / 'model.bin'; model.write_bytes(b'test')
            settings = QSettings(tmp + '/preferences.ini', QSettings.IniFormat); settings.setValue('speechModel', str(model))
            with patch.dict(os.environ, {'PATH': tmp + ':' + os.environ['PATH']}):
                dialog = SetupDialog(settings=settings, page=2)
                with patch.object(dialog.engine, 'send', side_effect=AssertionError('Test must stay local')):
                    test = dialog.speech_test
                    test.record.click(); QTest.qWait(150)
                    self.assertTrue(test.tools.recording)
                    test.record.click()
                    until = time.monotonic() + 4
                    while test.tools.process and time.monotonic() < until: QTest.qWait(30)
                    self.assertEqual(test.composer.toPlainText(), 'Hallo Lumen')
                    self.assertIsNone(test.tools.process)
                    self.assertFalse(test.tools.recording)
                    self.assertIsNone(test.tools.temp)
                    dialog.reject(); dialog.deleteLater()


if __name__ == '__main__': unittest.main()
