"""Visible controller for a single recording on the local desktop."""
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QProcess, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app import create_app
from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_activation import SingleWindow, present
from lumen_i18n import tr
from lumen_launch import executable
from recording_crop import CropDialog
from window_frost import prepare_frost_window


SOURCES = ('--screen', '--window', '--region')


class RecordingWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr('Bildschirmvideo'))
        prepare_frost_window(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self.windowTitle()))
        self.status = QLabel(tr('Was möchtest du aufnehmen?'), wordWrap=True, textFormat=Qt.PlainText)
        self.status.setAccessibleName(tr('Aufnahmestatus'))
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status, 1)
        row = QHBoxLayout()
        row.addStretch()
        layout.addLayout(row)
        self.open_button = QPushButton(tr('Video öffnen'), clicked=self.open_video)
        self.region_button = QPushButton(tr('Bereich filmen'), clicked=lambda: self.start('--region'))
        self.window_button = QPushButton(tr('Fenster filmen'), clicked=lambda: self.start('--window'))
        self.screen_button = QPushButton(tr('Bildschirm filmen'), clicked=lambda: self.start('--screen'))
        self.stop_button = QPushButton(clicked=self.stop)
        for button in (self.open_button, self.region_button, self.window_button, self.screen_button, self.stop_button):
            row.addWidget(button)
        self.stop_button.hide()
        self.open_button.hide()
        self.screen_button.setFocus()
        self.process = None
        self.file = None
        self.saved = False
        self.closing = False
        self.stopping = False
        self.crop = None
        self.preview_size = 0
        self.preview_error = False
        self.elapsed = QElapsedTimer()
        self.clock = QTimer(self, interval=500, timeout=self.tick)
        self.resize(self.sizeHint().expandedTo(self.minimumSizeHint()))

    def open_video(self):
        if self.saved and self.file and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.file))):
            self.status.setText(tr('Video gespeichert in {0}', self.file))

    def activate(self, request):
        source = request.get('source')
        if source is not None and source not in SOURCES:
            return
        if source and self.process:
            self.stop()
        elif source:
            self.start(source)
        present(self)

    def start(self, source):
        if self.process or source not in SOURCES:
            return
        try:
            helper = executable('lumen-recording')
        except FileNotFoundError:
            self.status.setText(tr('Die Aufnahmekomponenten fehlen. Bitte die Lumen-Installation prüfen.'))
            return
        self.saved = self.stopping = self.closing = False
        movies = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation) or str(Path.home())
        self.file = Path(movies) / datetime.now().strftime('Lumen-%Y-%m-%d-%H%M%S-%f.webm')
        self.region_button.hide()
        self.preview_error = False
        self.preview_size = 0
        self.screen_button.hide()
        self.window_button.hide()
        self.open_button.hide()
        self.stop_button.setText(tr('Abbrechen'))
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.stop_button.setFocus()
        self.status.setText(tr('Gib den Bildschirm frei, aus dem du einen Bereich filmen möchtest.')
                            if source == '--region' else tr('Wähle im Freigabefenster die Aufnahmequelle.'))
        self.process = QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self.read_events)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.process.start(helper, [source, str(self.file)])

    def read_events(self):
        while self.process:
            if self.preview_size:
                if self.process.bytesAvailable() < self.preview_size:
                    return
                data = self.process.read(self.preview_size)
                self.preview_size = 0
                if not self.stopping:
                    self.choose_crop(data)
                continue
            if not self.process.canReadLine():
                return
            event = bytes(self.process.readLine()).strip()
            if event.startswith(b'preview '):
                size = event[8:]
                if not size.isdigit() or not 24 <= int(size) <= 128*1024*1024:
                    self.preview_error = True
                    self.stop()
                    return
                self.preview_size = int(size)
                continue
            if event == b'recording' and not self.stopping:
                self.elapsed.start()
                self.clock.start()
                self.tick()
                self.stop_button.setText(tr('Aufnahme stoppen'))
            elif event == b'saved':
                self.saved = True

    def choose_crop(self, data):
        try:
            dialog = CropDialog(data, self)
        except ValueError:
            self.preview_error = True
            self.stop()
            return
        self.crop = dialog
        dialog.finished.connect(self.crop_chosen)
        dialog.open()

    def crop_chosen(self, result):
        dialog = self.crop
        if dialog is None:
            return
        self.crop = None
        rect = dialog.preview.selection
        dialog.deleteLater()
        if result and self.process and not self.stopping and rect.width() >= 2 and rect.height() >= 2:
            self.status.setText(tr('Aufnahme startet …'))
            process = self.process
            command = ('crop %d %d %d %d\n' % rect.getRect()).encode('ascii')

            def begin():
                if self.process is process and not self.stopping:
                    process.write(command)

            # The compositor can still be fading the dismissed picker over the source.
            QTimer.singleShot(400, self, begin)
        else:
            self.stop()

    def tick(self):
        seconds = self.elapsed.elapsed() // 1000
        self.status.setText(tr('Aufnahme läuft · {0}', f'{seconds // 60}:{seconds % 60:02}'))

    def stop(self):
        if self.process and not self.stopping:
            self.stopping = True
            if self.crop:
                self.crop.reject()
            self.clock.stop()
            self.stop_button.setEnabled(False)
            self.status.setText(tr('Aufnahme wird beendet …'))
            self.process.closeWriteChannel()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.finished(3, QProcess.NormalExit)

    def finished(self, code, exit_status):
        if not self.process:
            return
        self.read_events()
        self.clock.stop()
        self.process.deleteLater()
        self.process = None
        if self.crop:
            self.crop.reject()
        self.preview_size = 0
        self.saved = bool(self.saved and code == 0 and exit_status == QProcess.NormalExit and self.file.is_file())
        if self.saved:
            message = tr('Video gespeichert in {0}', self.file)
        elif self.preview_error:
            message = tr('Die Vorschau konnte nicht angezeigt werden.')
        elif code == 3:
            message = tr('Die Aufnahmekomponenten fehlen. Bitte die Lumen-Installation prüfen.')
        elif code or exit_status != QProcess.NormalExit:
            message = tr('Das Video konnte nicht gespeichert werden. Prüfe die Bildschirmfreigabe und den freien Speicherplatz.')
        else:
            message = tr('Aufnahme abgebrochen.')
        self.status.setText(message)
        self.stop_button.hide()
        self.window_button.show()
        self.region_button.show()
        self.screen_button.show()
        self.open_button.setVisible(self.saved)
        (self.open_button if self.saved else self.screen_button).setFocus()
        self.adjustSize()
        if self.closing and code == 0 and exit_status == QProcess.NormalExit:
            self.close()

    def closeEvent(self, event):
        if self.process:
            self.closing = True
            self.stop()
            event.ignore()
        else:
            event.accept()


def main():
    flags = sys.argv[1:]
    if flags and (len(flags) != 1 or flags[0] not in SOURCES):
        return 2
    request = {'source': flags[0]} if flags else {}
    app = create_app()
    app.setApplicationName('lumen-screen-recording')
    app.setApplicationDisplayName(tr('Bildschirmvideo'))
    app.setDesktopFileName('org.lumen.ScreenRecording')
    app.setWindowIcon(QIcon.fromTheme('media-record'))
    guard = SingleWindow('org.lumen.ScreenRecording')
    if guard.running:
        return guard.forward(request)
    window = RecordingWindow()
    guard.bind(window.activate)
    window.show()
    if flags:
        QTimer.singleShot(0, lambda: window.start(flags[0]))
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
