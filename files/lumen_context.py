"""Explicit context capture and optional offline dictation for the shared chat."""
from lumen_i18n import worker_process, tr
from pathlib import Path
import shutil
from clipboard_image import protected_clipboard, screen_attachment
import tempfile
from PySide6.QtCore import QIODevice, QMimeData, QObject, QProcess, QSaveFile, QTimer
from PySide6.QtGui import QImage
from lumen_file_picker import choose_local_files, choose_local_path
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QCheckBox, QMenu
from lumen_setup import executable
from lumen_launch import executable as lumen_executable


class ContextTools(QObject):
    def __init__(self, panel, layout):
        super().__init__(panel); self.panel = panel; self.process = None; self.temp = None; self.recording = False
        panel.composer.image_handler = self.image
        self.capture_dir = None
        self.context_version = 0
        if hasattr(panel.backend, 'sessionChanged'):
            panel.backend.sessionChanged.connect(self.session_changed)
        row = QHBoxLayout(); layout.addLayout(row)
        for title, callback in [(tr('Dateien'), self.files), (tr('Bildschirm'), self.screenshot)]:
            button = QPushButton(title); button.clicked.connect(callback); row.addWidget(button)
        more = QPushButton('···'); more.setAccessibleName(tr('Weitere Kontextaktionen')); more.setToolTip(tr('Mehr: Zwischenablage, Diktieren und Kontext entfernen'))
        menu = QMenu(more)
        menu.addAction(tr('Lumen begleitet mich'), self.companion)
        menu.addAction(tr('Zwischenablage einfügen'), self.clipboard)
        capture_actions = menu.addMenu(tr('Bildschirmaufnahme'))
        capture_actions.addAction(tr('Bild kopieren'), lambda: self.use_capture(False))
        capture_actions.addAction(tr('Bild speichern …'), lambda: self.use_capture(True))
        menu.aboutToShow.connect(lambda: capture_actions.menuAction().setVisible(bool(self.last_capture())))
        self.voice = menu.addAction(tr('Diktieren'), self.dictate)
        menu.addSeparator()
        menu.addAction(tr('Kontext entfernen'), self.clear)
        self.conversation = None
        if hasattr(panel, 'submit'):
            from lumen_voice import VoiceConversation
            voice_row = QHBoxLayout(); layout.addLayout(voice_row)
            self.conversation = VoiceConversation(panel, voice_row)
            layout.addWidget(self.conversation.indicator)
            menu.addAction(tr('Sprachgespräch einstellen …'), self.conversation.controls)
        more.setMenu(menu); row.addWidget(more)
        self.learn = QCheckBox(tr('Schritte erklären')); layout.addWidget(self.learn)
        self.limit = QTimer(self); self.limit.setSingleShot(True); self.limit.timeout.connect(self.finish_recording)

    def files(self):
        if self.panel.backend.busy: return
        paths = choose_local_files(self.panel, tr('Kontext auswählen'), self.panel.backend.directory)
        if paths: self.panel.paths = list(dict.fromkeys(self.panel.paths + paths)); self.panel.update_context()

    def companion(self):
        host = self.panel.window()
        if hasattr(host, 'companion_page'):
            host.show_page(11)
            return
        from lumen_apps import launch
        try: launch('companion')
        except (OSError, ValueError) as error: self.panel.show_error(str(error))

    def session_changed(self, *_):
        self.context_version += 1

    def screenshot(self):
        if self.process is not None or self.panel.backend.busy: return
        try:
            capture = lumen_executable('lumen-region')
        except FileNotFoundError:
            self.panel.show_error(tr('Die Lumen-Bereichsauswahl fehlt. Bitte prüfe die Installation.'))
            return
        if len(self.panel.paths) >= 24:
            self.panel.show_error(tr('Bitte höchstens 24 Anhänge hinzufügen.'))
            return
        try:
            folder = tempfile.TemporaryDirectory(prefix='lumen-screen-')
        except OSError as error:
            self.panel.show_error(str(error))
            return
        self.capture_dir = folder
        path = Path(folder.name) / 'capture.png'
        version = self.context_version
        def captured(code, output):
            try:
                if version != self.context_version or self.panel.backend.busy:
                    return
                if code not in (0, 2):
                    self.panel.show_error(tr('Der Bildschirmbereich konnte nicht aufgenommen werden.'))
                    return
                if code or not path.is_file() or not path.stat().st_size:
                    self.panel.status.setText(tr('Keine Bildschirmaufnahme angehängt.'))
                    return
                if path.stat().st_size > 32 * 1024**2:
                    raise ValueError(tr('Der Bildanhang darf höchstens 32 MiB groß sein.'))
                mime = QMimeData()
                mime.setData('image/png', path.read_bytes())
                if self.image(mime, screen=True):
                    self.panel.status.setText(tr('Bildschirmaufnahme angehängt.'))
            except (ValueError, OSError) as error:
                self.panel.show_error(str(error))
            finally:
                folder.cleanup()
                self.capture_dir = None
        self.start(capture, [str(path)], captured)

    def clear(self):
        if not self.panel.backend.busy: self.panel.paths = []; self.panel.drive_context = {}; self.panel.update_context()

    def last_capture(self):
        return next((p for p in reversed(getattr(self.panel, 'paths', [])) if screen_attachment(p)), None)

    def use_capture(self, save_as):
        path = self.last_capture()
        if not path:
            return
        try:
            if save_as:
                target = choose_local_path(self.panel, tr('Bild speichern …'), 'Bildschirmaufnahme.png', 'PNG (*.png)', mode='save')
                if not target:
                    return
                data = Path(path).read_bytes()
                output = QSaveFile(target)
                if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
                    raise OSError(output.errorString())
            else:
                image = QImage(path)
                if image.isNull():
                    raise ValueError(tr('Die Aufnahme konnte nicht gelesen werden.'))
                QApplication.clipboard().setImage(image)
        except (OSError, ValueError) as error:
            self.panel.show_error(str(error))

    def image(self, mime, *, screen=False):
        if self.panel.backend.busy: return
        if len(self.panel.paths)>=24:
            self.panel.show_error(tr('Bitte höchstens 24 Anhänge hinzufügen.')); return
        from clipboard_image import save
        try:
            path=save(mime, screen=screen)
            if path and path not in self.panel.paths:
                self.panel.paths.append(path); self.panel.update_context()
            return path
        except (OSError,ValueError,TypeError) as error: self.panel.show_error(str(error))

    def clipboard(self):
        if protected_clipboard(QApplication.clipboard()):
            self.panel.show_error('Password manager clipboard content cannot be sent to Lumen.'); return
        if not self.panel.backend.busy: self.panel.composer.paste()

    def dictate(self):
        if self.conversation and self.conversation.active: self.conversation.stop()
        if self.recording: self.finish_recording(); return
        if self.process is not None or self.panel.backend.busy: return
        binary = executable('whisper-cli')
        self.panel.settings.sync()
        model = self.panel.settings.value('speechModel', '')
        if not binary or not shutil.which('pw-record') or not Path(model).is_file():
            from setup_dialog import open_setup
            open_setup(self.panel, self.panel.settings, page=2)
            self.panel.status.setText(tr('Einrichtung geschlossen · zum Aufnehmen erneut „Diktieren“ wählen.'))
            return
        self.temp = tempfile.TemporaryDirectory(prefix='lumen-voice-'); self.binary = binary; self.model = model
        self.recording = True; self.voice.setText(tr('Aufnahme beenden')); self.panel.status.setText(tr('Mikrofon aktiv · maximal 60 Sekunden · Verarbeitung lokal'))
        self.start('pw-record', ['--rate', '16000', '--channels', '1', str(Path(self.temp.name) / 'audio.wav')], self.recorded)
        self.limit.start(60000)

    def start(self, binary, args, callback):
        proc = worker_process(self); self.process = proc
        proc.setProcessChannelMode(QProcess.MergedChannels)
        def finished(code):
            if self.process is not proc: return
            self.process = None; output = bytes(proc.readAllStandardOutput()).decode(errors='replace')
            proc.deleteLater(); callback(code, output)
        proc.finished.connect(finished)
        proc.errorOccurred.connect(lambda error: finished(1) if error == QProcess.FailedToStart else None)
        proc.start(binary, args)

    def finish_recording(self):
        if self.recording and self.process:
            self.recording = False; self.limit.stop(); self.voice.setText(tr('Transkribiere …')); self.voice.setEnabled(False)
            # PipeWire closes the WAV file on SIGTERM; no audio leaves this process tree.
            self.process.terminate()

    def recorded(self, code, output):
        self.limit.stop()
        if self.recording:
            self.recording = False; self.panel.show_error(tr('Mikrofonaufnahme fehlgeschlagen: ') + output[-500:]); self.cleanup(); return
        wav = Path(self.temp.name) / 'audio.wav'
        if not wav.exists() or wav.stat().st_size <= 44:
            self.panel.show_error(tr('Keine Audioaufnahme vorhanden.')); self.cleanup(); return
        from lumen_speech import transcription_arguments
        self.start(self.binary, transcription_arguments(self.panel.settings, wav, Path(self.temp.name) / 'transcript', self.model), self.transcribed)
        self.limit.timeout.disconnect(); self.limit.timeout.connect(self.timeout); self.limit.start(120000)

    def timeout(self):
        if self.process: self.process.kill()
        self.panel.show_error(tr('Lokale Transkription hat das Zeitlimit erreicht.'))

    def transcribed(self, code, output):
        result = Path(self.temp.name) / 'transcript.txt'
        if code == 0 and result.exists():
            self.panel.composer.insertPlainText(result.read_text().strip()); self.panel.status.setText(tr('Diktat bereit — vor dem Senden prüfen'))
        else: self.panel.show_error(tr('Transkription fehlgeschlagen: ') + output[-500:])
        self.cleanup()

    def cleanup(self):
        self.limit.stop(); self.limit.timeout.disconnect(); self.limit.timeout.connect(self.finish_recording)
        self.voice.setEnabled(True); self.voice.setText(tr('Diktieren'))
        if self.temp: self.temp.cleanup(); self.temp = None

    def close(self):
        if self.conversation: self.conversation.stop()
        if self.process:
            proc = self.process; self.process = None; proc.kill(); proc.waitForFinished(1000); proc.deleteLater()
        if self.capture_dir:
            self.capture_dir.cleanup(); self.capture_dir = None
        self.recording = False; self.cleanup()
