"""Large image browsing with bounded prefetch and explicit, backed-up edits."""
import json
import sys
from collections import OrderedDict
from pathlib import Path

from lumen_i18n import worker_process, tr

from PySide6.QtCore import QObject, QProcess, Qt, QTemporaryDir, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import QDialog, QGraphicsScene, QGraphicsView, QMessageBox
from core import FileWorker

ROOT = Path(__file__).resolve().parent


class ImageLoader(QObject):
    ready = Signal(str, object, object)
    failed = Signal(str, str)

    def __init__(self, parent=None, max_side=2560, cache_limit=3):
        super().__init__(parent)
        self.max_side, self.cache_limit = max_side, cache_limit
        self.cache = OrderedDict()
        self.pending = []
        self.recheck = None
        self.proc = None
        self.loading = None
        self.temp = QTemporaryDir()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.timeout)

    def cancel(self):
        self.timer.stop()
        if self.proc:
            proc, self.proc = self.proc, None
            proc.kill()
            proc.waitForFinished(1000)
            proc.deleteLater()
        self.loading = None

    def want(self, paths, *, validate=False):
        current = paths[0]
        self.pending = list(dict.fromkeys(paths))
        self.recheck = current if validate and current in self.cache and self.loading != current else None
        if current in self.cache:
            self.cache.move_to_end(current)
            self.ready.emit(current, *self.cache[current])
        if self.loading and self.loading != current and (current not in self.cache or self.loading not in self.pending):
            self.cancel()
        self.advance()

    def advance(self):
        if self.loading is not None:
            return
        self.pending = [path for path in self.pending if path == self.recheck or path not in self.cache]
        if not self.pending:
            if self.proc:
                self.timer.start(1500)
            return
        path = self.pending.pop(0)
        stamp = None
        if path == self.recheck:
            self.recheck = None
            if path in self.cache:
                stamp = self.cache[path][1]['stamp']
        self.loading = path
        if self.proc is None:
            proc = self.proc = worker_process(self)
            proc.readyReadStandardOutput.connect(lambda: self.receive(proc))
            proc.finished.connect(lambda *_: self.worker_stopped(proc))
            proc.errorOccurred.connect(lambda err: self.worker_stopped(proc) if err == QProcess.FailedToStart else None)
            output = str(Path(self.temp.path()) / 'image.png')
            proc.start(sys.executable, [str(ROOT / 'preview.py'), '--image-worker', output, str(self.max_side)])
        self.timer.start(12000)
        self.proc.write((json.dumps([path, stamp]) + '\n').encode())

    def receive(self, proc):
        if self.proc is not proc or self.loading is None or not proc.canReadLine():
            return
        path, self.loading = self.loading, None
        self.timer.stop()
        try:
            data = json.loads(bytes(proc.readLine()))
            if data.get('kind') == 'image':
                pixmap = QPixmap()
                if not pixmap.loadFromData((Path(self.temp.path())/'image.png').read_bytes()):
                    raise ValueError(tr('Das Bild konnte nicht gelesen werden.'))
                self.cache[path] = (pixmap, data)
                self.cache.move_to_end(path)
                while len(self.cache) > self.cache_limit:
                    self.cache.popitem(last=False)
                self.ready.emit(path, pixmap, data)
            elif data.get('kind') != 'unchanged':
                raise ValueError(data.get('message') or tr('Das Bild konnte nicht gelesen werden.'))
        except (OSError, ValueError, KeyError) as exc:
            self.cache.pop(path, None)
            self.failed.emit(path, str(exc))
        self.advance()

    def worker_stopped(self, proc):
        if self.proc is not proc:
            return
        path = self.loading
        self.proc = self.loading = None
        self.timer.stop()
        proc.deleteLater()
        if path:
            self.cache.pop(path, None)
            self.failed.emit(path, tr('Das Bild konnte nicht gelesen werden.'))
        self.advance()

    def timeout(self):
        path = self.loading
        self.cancel()
        if path:
            self.failed.emit(path, tr('Das Laden hat zu lange gedauert. Du kannst zum nächsten Bild wechseln.'))
            self.advance()


class ImageCanvas(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = self.scene().addPixmap(QPixmap())
        self.setBackgroundBrush(QColor('#13171c'))
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.fitted = True

    def display(self, pixmap):
        self.item.setPixmap(pixmap)
        self.scene().setSceneRect(self.item.boundingRect())
        self.fit()

    def fit(self):
        self.fitted = True
        if not self.item.pixmap().isNull():
            self.fitInView(self.item, Qt.KeepAspectRatio)

    def actual_size(self):
        self.fitted = False
        self.resetTransform()

    def zoom(self, factor):
        scale = self.transform().m11() * factor
        if .01 < scale < 20:
            self.fitted = False
            self.scale(factor, factor)

    def wheelEvent(self, event):
        self.zoom(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fitted:
            self.fit()


class Gallery(QDialog):
    def __init__(self, paths, current, parent=None):
        super().__init__(parent)
        self.paths = list(dict.fromkeys(map(str, paths)))
        self.index = self.paths.index(str(current))
        self.operations = []
        self.data = None
        self.original = QPixmap()
        self.busy = False
        self.save_proc = self.worker = None
        self.resize(1240, 850)
        self.setMinimumSize(900, 560)
        self.setWindowTitle(tr('Lumen · Bilder'))
        from gallery_widgets import build_gallery
        self.loader = ImageLoader(self)
        self.quick = ImageLoader(self, max_side=640)
        self.detail_delay = QTimer(self); self.detail_delay.setSingleShot(True)
        self.detail_delay.timeout.connect(lambda: self.loader.want(self.neighbors, validate=True))
        self.quick.ready.connect(self.quick_loaded)
        self.finished.connect(self.quick.cancel)
        self.finished.connect(self.detail_delay.stop)
        build_gallery(self, ImageCanvas(), ImageLoader(self, max_side=192, cache_limit=48))
        from app import NavigationFilter
        NavigationFilter.install(self)
        self.loader.ready.connect(self.loaded)
        self.loader.failed.connect(self.failed)
        self.finished.connect(self.loader.cancel)
        self.finished.connect(self.filmstrip.stop)
        QTimer.singleShot(0, self.load)

    @property
    def path(self):
        return self.paths[self.index] if self.paths else None

    def controls(self):
        for button in self.actions:
            button.setEnabled(not self.busy)
        self.filmstrip.setEnabled(not self.busy)
        self.previous.setEnabled(not self.busy and self.index > 0)
        self.next.setEnabled(not self.busy and self.index < len(self.paths) - 1)
        for button in (self.left, self.right, self.mirror):
            button.setEnabled(not self.busy and self.data is not None)
        for button in (self.undo_button, self.save_button):
            button.setEnabled(not self.busy and bool(self.operations))

    def load(self):
        self.data = None
        self.operations.clear()
        self.original = QPixmap()
        if self.path not in self.loader.cache and self.path not in self.quick.cache:
            self.canvas.display(QPixmap())
        self.title.setText(Path(self.path).name)
        self.counter.setText(tr('{0} von {1}', self.index + 1, len(self.paths)))
        self.filmstrip.select(self.paths, self.index)
        self.dimensions.clear()
        self.title.setToolTip(self.path)
        parent = self.parent()
        remote = parent.network.remote(self.path) if parent and hasattr(parent, 'network') else None
        self.source.setText(('NAS · ' if QUrl(remote).scheme() == 'smb' else tr('Netzwerk · ')) + QUrl(remote).host()
                            if remote else tr('Dieser PC'))
        self.source.setToolTip(remote or self.path)
        self.status.setText(tr('Bild laden …'))
        self.controls()
        neighbors = [self.path] + [self.paths[i] for i in (self.index + 1, self.index - 1)
                                   if 0 <= i < len(self.paths)]
        self.neighbors = neighbors
        self.detail_delay.stop()
        if self.path in self.loader.cache:
            self.loaded(self.path, *self.loader.cache[self.path])
        else:
            self.quick.want([self.path])
        self.detail_delay.start(160)

    def quick_loaded(self, path, pixmap, data):
        if path == self.path and self.data is None:
            self.canvas.display(pixmap)
            self.status.setText(tr('Vorschau · Details werden geladen …'))

    def loaded(self, path, pixmap, data):
        if path != self.path or self.operations or (self.data is not None and self.data.get('stamp') == data.get('stamp')):
            return
        quick = self.quick.cache.get(path)
        if quick and quick[1]['stamp'] != data['stamp']:
            self.quick.cache.pop(path)
        thumbnail = self.filmstrip.loader.cache.get(path)
        if thumbnail and thumbnail[1]['stamp'] != data['stamp']:
            self.filmstrip.invalidate(path)
        self.original, self.data = pixmap, data
        self.dimensions.setText(f"{data['width']} × {data['height']} px")
        self.canvas.display(pixmap)
        self.status.setText(tr('{0} × {1} px · Ansicht bis 2560 px · Pfeiltasten blättern · Mausrad zoomt', data['width'], data['height']))
        self.controls()

    def failed(self, path, message):
        if path == self.path:
            self.loader.cache.pop(path, None)
            if not self.operations:
                self.data = None
                self.original = QPixmap()
                self.canvas.display(self.original)
                self.quick.cache.pop(path, None)
                self.filmstrip.invalidate(path)
                self.controls()
            self.status.setText(message)

    def step(self, direction):
        self.jump(self.index + direction)

    def jump(self, destination):
        if self.busy or not 0 <= destination < len(self.paths) or destination == self.index:
            self.filmstrip.select(self.paths, self.index)
            return
        def change():
            self.index = destination
            self.load()
        self.leave_edits(change)
        self.filmstrip.select(self.paths, self.index)

    def edit(self, operation):
        if self.busy or self.data is None:
            return
        self.editor_button.setChecked(True)
        self.operations.append(operation)
        self.render_edits()

    def undo(self):
        if self.operations and not self.busy:
            self.operations.pop()
            self.render_edits()

    def render_edits(self):
        pixmap = self.original
        for operation in self.operations:
            transform = QTransform().scale(-1, 1) if operation == 'mirror' else QTransform().rotate(90 if operation == 'right' else -90)
            pixmap = pixmap.transformed(transform)
        self.canvas.display(pixmap)
        self.title.setText(Path(self.path).name + (tr(' · Ungespeichert') if self.operations else ''))
        self.status.setText(tr('Speichern: volle Auflösung + Original in .lumen-originals. JPEG wird neu komprimiert.')
                            if self.operations else tr('Keine ungespeicherten Änderungen.'))
        self.controls()

    def leave_edits(self, action):
        if self.operations:
            choice = QMessageBox.question(self, tr('Änderungen speichern?'),
                tr('Änderungen vor dem Verlassen dieses Bildes speichern?'),
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
            if choice == QMessageBox.Cancel:
                return
            if choice == QMessageBox.Save:
                self.save(action)
                return
        action()

    def save(self, after=None):
        if self.busy or not self.operations or not self.data:
            return
        self.busy = True
        self.controls()
        self.status.setText(tr('Original sichern und Änderungen speichern …'))
        proc = worker_process(self)
        self.save_proc = proc

        def finished(_code, _status):
            if self.save_proc is not proc:
                return
            self.save_proc = None
            self.busy = False
            try:
                result = json.loads(bytes(proc.readAllStandardOutput()))
                if 'error' in result:
                    raise ValueError(result['error'])
                self.quick.cache.pop(self.path, None)
                self.loader.cache.pop(self.path, None)
                self.filmstrip.invalidate(self.path)
                self.load()
                if after:
                    after()
            except (ValueError, KeyError):
                message = result.get('error') if 'result' in locals() else tr('Der Bildprozess wurde beendet. Bitte Original und Sicherung prüfen.')
                QMessageBox.warning(self, tr('Speichern fehlgeschlagen'), message)
            proc.deleteLater()
            self.controls()

        proc.finished.connect(finished)
        proc.errorOccurred.connect(lambda err: self.save_failed(proc) if err == QProcess.FailedToStart else None)
        proc.start(sys.executable, [str(ROOT / 'image_edit.py'), self.path,
                                   json.dumps(self.operations), json.dumps(self.data['stamp'])])

    def save_failed(self, proc):
        self.save_proc = None
        self.busy = False
        proc.deleteLater()
        self.controls()
        self.status.setText(tr('Der Bildprozess konnte nicht gestartet werden. Änderungen sind nicht gespeichert.'))

    def trash(self):
        if self.busy or not self.path:
            return
        box = QMessageBox(QMessageBox.Question, tr('Bild in den Papierkorb'), '',
                          QMessageBox.Yes | QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)
        box.setText(tr('„{0}“ in den Papierkorb verschieben?\nUngespeicherte Änderungen werden verworfen.', Path(self.path).name))
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Yes:
            return
        self.busy = True
        self.controls()
        self.status.setText(tr('In den Papierkorb verschieben …'))
        self.loader.cancel()
        path = self.path
        worker = FileWorker('trash', [path])
        self.worker = worker
        result = [[], []]
        worker.completed.connect(lambda done, errors: result.__setitem__(slice(None), [done, errors]))

        def finished():
            self.worker = None
            self.busy = False
            if result[1]:
                QMessageBox.warning(self, tr('Papierkorb nicht verfügbar'), '\n'.join(result[1]))
            elif path in result[0]:
                self.loader.cache.pop(path, None)
                self.paths.remove(path)
                self.operations.clear()
                self.index = min(self.index, len(self.paths) - 1)
                if self.paths:
                    self.load()
                else:
                    self.reject()
            self.controls()
            worker.deleteLater()
        worker.finished.connect(finished)
        worker.start()

    def fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def reject(self):
        if not self.busy:
            self.leave_edits(lambda: super(Gallery, self).reject())

    def closeEvent(self, event):
        event.ignore()
        self.reject()
