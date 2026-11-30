"""Local screenshot preview for the desktop keys. Selection uses the native Lumen picker."""
import sys
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID

from PySide6.QtCore import QFileDevice, QIODevice, QObject, QProcess, QSaveFile, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QIcon, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from app import create_app
from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_activation import SingleWindow, present, window_script
from lumen_file_picker import choose_local_path
from lumen_i18n import tr
from lumen_launch import executable
from settings_wallpaper import ImagePreview
from window_frost import prepare_frost_window
from window_geometry import fit


WINDOW_TARGETS = {'--active-window': 'workspace.activeWindow',
                  '--pointer-window': 'workspace.windowAt(workspace.cursorPos, 1)[0]'}


class Screenshot(QDialog):
    def __init__(self, image, error_text):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('Bildschirmfoto'))
        prepare_frost_window(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self.windowTitle()))
        self.preview = ImagePreview()
        layout.addWidget(self.preview, 1)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.status.hide()
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        self.save_button = QPushButton(tr('Speichern …'))
        self.save_button.clicked.connect(self.save)
        actions.addWidget(self.save_button)
        self.copy_button = QPushButton(tr('Bild kopieren'))
        self.copy_button.setDefault(True)
        self.copy_button.clicked.connect(self.copy)
        actions.addWidget(self.copy_button)
        QShortcut(QKeySequence.Copy, self, activated=self.copy)
        QShortcut(QKeySequence.Save, self, activated=self.save)
        self.preview.photo = image
        self.preview.setVisible(not image.isNull())
        self.preview.update()
        self.copy_button.setVisible(not image.isNull())
        self.save_button.setVisible(not image.isNull())
        self.status.setText(error_text if image.isNull() else '')
        self.status.setVisible(image.isNull())
        if image.isNull():
            dismiss = QPushButton(tr('Schließen'))
            dismiss.clicked.connect(self.reject)
            actions.addWidget(dismiss)
            dismiss.setFocus()
        else:
            self.copy_button.setFocus()
        fit(self, (720, 480))

    def copy(self):
        if self.preview.photo.isNull():
            return
        QApplication.clipboard().setImage(self.preview.photo)
        self.status.setText(tr('Bild kopiert.'))
        self.status.show()

    def save(self):
        if self.preview.photo.isNull():
            return
        pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        initial = (Path(pictures) if pictures and Path(pictures).is_dir() else Path.home()) / tr('Bildschirmaufnahme.png')
        path = choose_local_path(self, tr('Bild speichern …'), str(initial), 'PNG (*.png)', mode='save', default_suffix='png')
        if not path:
            return
        out = QSaveFile(path)
        if (out.open(QIODevice.WriteOnly) and out.setPermissions(QFileDevice.ReadOwner | QFileDevice.WriteOwner)
                and self.preview.photo.save(out, 'PNG') and out.commit()):
            self.status.setText(tr('Bild gespeichert.'))
        else:
            self.status.setText(tr('Das Bild konnte nicht gespeichert werden.'))
        self.status.show()


class CaptureSession(QObject):
    def __init__(self):
        super().__init__()
        self.windows = []
        self.hidden = []
        self.worker = QProcess(self)
        self.worker.finished.connect(self.captured)
        self.worker.errorOccurred.connect(self.start_error)
        self.folder = None
        self.error_text = tr('Der Bildschirmbereich konnte nicht aufgenommen werden.')
        self.clipboard = QApplication.clipboard()
        self.clipboard.dataChanged.connect(self.finish_if_idle)

    def open_capture(self, request):
        if self.folder is not None:
            return
        modal = QApplication.activeModalWidget()
        if modal is not None:
            present(modal)
            return
        self.error_text = (tr('Das Fenster ist nicht verfügbar oder lässt sich nicht aufnehmen.')
                           if 'window' in request else tr('Der Bildschirmbereich konnte nicht aufgenommen werden.'))
        try:
            picker = executable('lumen-region')
            runtime = QStandardPaths.writableLocation(QStandardPaths.RuntimeLocation)
            self.folder = TemporaryDirectory(prefix='lumen-screenshot-', dir=runtime or None)
        except OSError:
            self.show_result(QImage())
            return
        args = ['--screen'] if request.get('screen') is True else []
        if 'window' in request:
            try:
                target = WINDOW_TARGETS[request['window']]
                script = (f'const w = {target}; '
                          'return w && (w.normalWindow || w.dialog) && !w.minimized && !w.excludeFromCapture '
                          '? String(w.internalId) : "";')
                identity = window_script(SimpleNamespace(directory=Path(self.folder.name)), script)
                args = ['--window', str(UUID(identity))]
            except (AttributeError, KeyError, TypeError, ValueError, OSError, RuntimeError, SubprocessError):
                self.captured(1, QProcess.NormalExit)
                return
        else:
            self.hidden = [window for window in self.windows if window.isVisible() and not window.isMinimized()]
            for window in self.hidden:
                window.hide()
        self.worker.start(picker, [*args, str(Path(self.folder.name) / 'capture.png')])

    def start_error(self, error):
        if error == QProcess.FailedToStart:
            self.captured(1, QProcess.NormalExit)

    def captured(self, code, exit_status):
        if self.folder is None:
            return
        image = QImage()
        with self.folder:
            if code == 0 and exit_status == QProcess.NormalExit:
                image.load(str(Path(self.folder.name) / 'capture.png'))
        self.folder = None
        for window in self.hidden:
            window.show()
        self.hidden.clear()
        if code == 2 and exit_status == QProcess.NormalExit:
            self.finish_if_idle()
        else:
            self.show_result(image)

    def show_result(self, image):
        window = Screenshot(image, self.error_text)
        self.windows.append(window)

        def closed():
            self.windows.remove(window)
            if window in self.hidden:
                self.hidden.remove(window)
            self.finish_if_idle()

        window.finished.connect(closed)
        window.show()

    def finish_if_idle(self):
        # A clipboard without a manager needs its owner even after the preview closes.
        if self.folder is None and not self.windows and not self.clipboard.ownsClipboard():
            QApplication.quit()


def main():
    flags = sys.argv[1:]
    if flags not in ([], ['--screen']) and not (len(flags) == 1 and flags[0] in WINDOW_TARGETS):
        return 1
    request = {'window': flags[0]} if flags and flags[0] in WINDOW_TARGETS else {'screen': flags == ['--screen']}
    app = create_app()
    app.setApplicationName('lumen-screenshot')
    app.setWindowIcon(QIcon.fromTheme('camera-photo'))
    app.setDesktopFileName('lumen-screenshot')
    app.setApplicationDisplayName(tr('Bildschirmfoto'))
    app.setQuitOnLastWindowClosed(False)
    instance = SingleWindow('org.lumen.Screenshot')
    if instance.running:
        return instance.forward(request)
    session = CaptureSession()
    instance.bind(session.open_capture)
    QTimer.singleShot(0, lambda: session.open_capture(request))
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
