import os
import tempfile
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QSettings
from lumen_tts import command, engine, prepare_text
from speech_worker import chunks


class SpeechOutputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.settings = QSettings(str(self.root/'settings.ini'), QSettings.IniFormat)

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        from app import create_app
        cls.app = QApplication.instance() or create_app()

    def test_controls_only_change_preferences_on_save(self):
        from PySide6.QtWidgets import QWidget, QFormLayout, QComboBox
        from lumen_tts import add_voice_fields
        widget = QWidget(); form = QFormLayout(widget)
        save = add_voice_fields(form, self.settings)
        voices, speaker = widget.findChildren(QComboBox)
        self.assertFalse(self.settings.contains('speechEngine'))
        voices.setCurrentIndex(voices.findData('qwen')); speaker.setCurrentText('Aiden')
        self.assertEqual(engine(self.settings), 'piper'); save()
        self.assertEqual(engine(self.settings), 'qwen')
        self.assertEqual(self.settings.value('speechSpeaker'), 'Aiden')

    def test_warm_worker_reuses_process_and_cancellation_is_quiet(self):
        from voice_output import VoiceOutput
        root = self.root/'qwen-env/bin'; root.mkdir(parents=True)
        fake = root/'python'
        fake.write_text('#!'+sys.executable+'\n' +
            "import sys,json,time\n" +
            "for line in sys.stdin:\n" +
            " request=json.loads(line)\n" +
            " if request['text']=='wait': time.sleep(30)\n" +
            " print(json.dumps({'ok':True}),flush=True)\n")
        fake.chmod(0o700)
        output = VoiceOutput(); results = []; output.completed.connect(lambda *args: results.append(args))
        def dispose():
            from PySide6.QtCore import QCoreApplication, QEvent
            output.cancel(); output.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose)
        def wait_for(count):
            until = time.monotonic()+5
            while len(results)<count and time.monotonic()<until:
                self.app.processEvents(); time.sleep(.01)
            self.assertEqual(len(results), count)
        with patch('voice_output.speech_root', return_value=self.root):
            output.synthesize('Files', self.root/'audio.wav', self.settings); wait_for(1)
            pid = output.process.processId()
            output.synthesize('Kubernetes', self.root/'audio.wav', self.settings); wait_for(2)
            self.assertEqual(output.process.processId(), pid)
            output.synthesize('wait', self.root/'audio.wav', self.settings)
            output.cancel(); self.app.processEvents()
            self.assertIsNone(output.process); self.assertEqual(len(results),2)
            self.assertTrue(all(code==0 for code, error in results))

    def test_conversation_routes_plain_mixed_text_to_selected_voice(self):
        from assistant import ChatPanel
        panel = ChatPanel(self.tmp.name, settings=self.settings)
        voice = panel.context_tools.conversation
        self.settings.setValue('speechEngine', 'qwen')
        voice.active = True; voice.state = 'thinking'
        voice.temp = tempfile.TemporaryDirectory()
        try:
            with patch.object(voice.speech_output, 'synthesize') as render, patch.object(voice, 'run') as run:
                voice.answered(True, 'Öffne **Files** und Vault. Der Kubernetes-Cluster läuft.')
                self.assertEqual(render.call_args.args[0], 'Öffne Files und Vault. Der Kubernetes-Cluster läuft.')
                run.assert_not_called(); self.assertEqual(voice.state, 'preparing')
                self.assertTrue(voice.timer.isActive())
        finally:
            voice.stop(); panel.context_tools.close(); panel.backend.shutdown(); panel.close()
            self.app.processEvents()

    def test_existing_installation_keeps_lightweight_voice(self):
        self.assertEqual(engine(self.settings), 'piper')
        with patch('lumen_setup.executable', return_value='/piper'), patch('lumen_setup.speech_root', return_value=self.root):
            args = command(self.root/'result.wav', settings=self.settings)
        self.assertEqual(args[0], '/piper'); self.assertIn('-f', args)

    def test_the_german_voice_is_the_default_only_for_a_person_who_speaks_german(self):
        from PySide6.QtCore import QLocale
        for system, expected in (('de_DE', 'piper'), ('en_US', 'qwen'), ('fr_FR', 'qwen')):
            with self.subTest(system=system), patch('lumen_qt.QLocale.system', return_value=QLocale(system)):
                self.assertEqual(engine(self.settings), expected)
        with patch('lumen_qt.QLocale.system', return_value=QLocale('en_US')):
            self.settings.setValue('speechEngine', 'piper')  # her own choice stays
            self.assertEqual(engine(self.settings), 'piper')

    def test_setup_says_that_the_small_voice_speaks_german_only(self):
        from PySide6.QtCore import QLocale
        from PySide6.QtWidgets import QLabel
        from setup_dialog import SetupDialog
        def told(system):
            with patch('lumen_qt.QLocale.system', return_value=QLocale(system)):
                dialog = SetupDialog(settings=self.settings, page=2)
                try:
                    return ' '.join(label.text() for label in dialog.findChildren(QLabel))
                finally:
                    dialog.reject(); dialog.deleteLater()
        self.assertIn('spricht nur Deutsch', told('en_US'))
        self.assertNotIn('spricht nur Deutsch', told('de_DE'))

    def installed(self, *voices):
        """A speech folder that holds these voices; patches the data folder for the test."""
        data = Path(tempfile.mkdtemp(dir=self.root)); speech = data/'lumen/speech'
        def put(name, mode=0o600):
            (speech/name).parent.mkdir(parents=True, exist_ok=True); (speech/name).write_text(''); (speech/name).chmod(mode)
        if 'piper' in voices: put('piper-env/bin/piper', 0o700); put('de_DE-thorsten-medium.onnx')
        if 'qwen' in voices: put('qwen-env/bin/python', 0o700); put('qwen-0.6b/.ready')
        return patch.dict(os.environ, {'XDG_DATA_HOME': str(data)})

    def test_without_a_choice_the_installed_voice_speaks(self):
        from PySide6.QtCore import QLocale
        from lumen_tts import available
        for system, voices, expected in (('en_US', ('piper',), 'piper'), ('de_DE', ('qwen',), 'qwen'),
                                         ('en_US', ('piper', 'qwen'), 'qwen'), ('de_DE', ('piper', 'qwen'), 'piper')):
            with self.subTest(system=system, voices=voices), self.installed(*voices), \
                    patch('lumen_qt.QLocale.system', return_value=QLocale(system)):
                self.assertEqual(engine(self.settings), expected)
                self.assertTrue(available(self.settings))
        self.assertFalse(self.settings.contains('speechEngine'))

    def test_setting_up_the_voice_conversation_keeps_her_chosen_voice(self):
        from PySide6.QtCore import QLocale, QProcess
        from PySide6.QtTest import QTest
        from setup_dialog import SetupDialog
        class Worker(QProcess):
            def start(self, program, arguments):
                super().start(sys.executable, ['-c', 'pass'])
        from lumen_tts import available
        for chosen, after, stored, shown in (('qwen', ('piper', 'qwen'), 'qwen', 'qwen'),
                                             ('qwen', ('piper',), 'piper', 'piper'),  # saved with the form, never installed
                                             (None, ('piper',), None, 'piper')):
            self.settings.remove('speechEngine')
            if chosen: self.settings.setValue('speechEngine', chosen)
            with self.subTest(chosen=chosen, after=after), self.installed(), \
                    patch('lumen_qt.QLocale.system', return_value=QLocale('en_US')):
                dialog = SetupDialog(settings=self.settings, page=2)
                try:
                    with patch('setup_dialog.worker_process', side_effect=lambda parent: Worker(parent)), \
                            self.installed(*after):  # what the job leaves behind
                        dialog.start_job('voice')
                        until = time.monotonic()+5
                        while dialog.job and time.monotonic() < until: QTest.qWait(10)
                        self.assertIsNone(dialog.job)
                        self.assertEqual(self.settings.value('speechEngine'), stored)
                        self.assertEqual(dialog.voice_choice.currentData(), shown)
                        self.assertTrue(available(self.settings))
                finally:
                    dialog.reject(); dialog.deleteLater()

    # The model card of the model in speech_model.py.
    SPOKEN = ('Chinesisch', 'Englisch', 'Japanisch', 'Koreanisch', 'Deutsch', 'Französisch', 'Russisch',
              'Portugiesisch', 'Spanisch', 'Italienisch')

    def test_everyone_sees_the_spoken_languages_before_the_download(self):
        from PySide6.QtCore import QLocale
        from PySide6.QtWidgets import QLabel, QPushButton
        from setup_dialog import SetupDialog
        for system in ('de_DE', 'nl_NL'):
            with self.subTest(system=system), patch('lumen_qt.QLocale.system', return_value=QLocale(system)), self.installed():
                dialog = SetupDialog(settings=self.settings, page=2)
                try:
                    button = next(b for b in dialog.findChildren(QPushButton) if '2,5 GB' in b.text())
                    page = button.parentWidget().layout()
                    below = page.itemAt(page.indexOf(button) + 1).widget()
                    self.assertIsInstance(below, QLabel)
                    for language in self.SPOKEN: self.assertIn(language, below.text())
                finally:
                    dialog.reject(); dialog.deleteLater()

    def test_the_multilingual_hint_goes_once_that_voice_is_there(self):
        from PySide6.QtCore import QLocale
        from PySide6.QtWidgets import QLabel
        from setup_dialog import SetupDialog
        def hints(dialog):
            return [label.text() for label in dialog.findChildren(QLabel)
                    if 'spricht nur Deutsch' in label.text() and not label.isHidden()]
        with patch('lumen_qt.QLocale.system', return_value=QLocale('en_US')), self.installed():
            dialog = SetupDialog(settings=self.settings, page=2)
            try:
                self.assertEqual(len(hints(dialog)), 1)
                for language in self.SPOKEN: self.assertIn(language, hints(dialog)[0])
                with self.installed('qwen'):
                    dialog.refresh()
                    self.assertEqual(hints(dialog), [])
            finally:
                dialog.reject(); dialog.deleteLater()

    def test_reading_aloud_without_a_voice_names_the_way_for_her_language(self):
        from PySide6.QtCore import QLocale
        from tools_data import synthesize
        with patch('lumen_qt.QLocale.system', return_value=QLocale('en_US')), patch('lumen_tts.available', return_value=False), \
                self.assertRaisesRegex(ValueError, 'mehrsprachige Stimme'):
            synthesize('Hello', None, None)

    def test_multilingual_voice_receives_arbitrary_words_without_dictionary(self):
        self.settings.setValue('speechEngine', 'qwen')
        self.settings.setValue('speechSpeaker', 'not-a-voice')
        with patch('lumen_setup.speech_root', return_value=self.root):
            args = command(self.root/'sections', directory=True, settings=self.settings)
        self.assertIn('--output-dir', args); self.assertIn('Ryan', args)
        text = 'Öffne Files, Vault und das Dashboard.\nDer Kubernetes-Cluster braucht ein Deployment.'
        self.assertEqual(prepare_text(text), text)
        self.assertNotIn('piper', str(args))

    def test_symbols_are_spoken_without_rewriting_regular_paths_or_newlines(self):
        text = '~/Dokumente\nDas Zeichen ~ heißt Tilde; Datei.txt~ und ~~Text~~ bleiben.'
        self.assertEqual(prepare_text(text), 'Benutzerordner/Dokumente\nDas Zeichen Tilde heißt Tilde; Datei.txt~ und ~~Text~~ bleiben.')

    def test_long_script_is_bounded_without_dropping_words(self):
        for text in ['Ein kurzer Satz.', 'Ein Satz. Noch ein Satz! ' * 90, 'x'*900]:
            parts = list(chunks(text))
            self.assertTrue(all(0 < len(part) <= 300 for part in parts))
            self.assertEqual(''.join(''.join(parts).split()), ''.join(text.split()))


if __name__ == '__main__': unittest.main()
