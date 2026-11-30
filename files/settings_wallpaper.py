"""Preview a local photo or Lumen artwork before assigning it to one monitor."""
import json
from pathlib import Path

from lumen_file_picker import choose_local_path
from PySide6.QtCore import QRect, QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImage, QImageReader, QPainter
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from lumen_desktop_theme import ARTWORK
from lumen_i18n import tr
from lumen_qt import is_deleted
from settings_process import SettingsProcess


class ImagePreview(QLabel):
    def __init__(self):
        super().__init__()
        self.photo = QImage()
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setAccessibleName(tr('Bildvorschau'))

    def sizeHint(self):
        return QSize(320, 200)

    def paintEvent(self, event):
        if self.photo.isNull():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().base())
        size = self.photo.size().scaled(self.size(), Qt.KeepAspectRatio)
        left = (self.width() - size.width()) // 2
        top = (self.height() - size.height()) // 2
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(QRect(left, top, size.width(), size.height()), self.photo)


def artwork():
    for folder in sorted((ARTWORK/'wallpapers').glob('*/')):
        try:
            title = json.loads((folder/'metadata.json').read_text())['KPlugin']['Name']
            photo = next((folder/'contents/images').glob('*.png'))
        except (OSError, KeyError, ValueError, StopIteration):
            continue
        yield title, str(photo)



def current_path(entry):
    value = entry.get('image', '')
    return value if Path(value).is_absolute() else QUrl(value).toLocalFile()

class Wallpaper(QWidget):
    decoded = Signal(int, QImage)

    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-wallpaper')
        self.owner = ''
        self.busy = False
        self.serial = 0
        self.loaded_art = False
        self.initial_photo = ''
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.screen = QComboBox()
        self.motif = QComboBox()
        self.choose = QPushButton(tr('Eigenes Bild …'))
        self.choose.setAutoDefault(False)
        for combo, caption in ((self.screen,tr('Bildschirm')), (self.motif,tr('Bildmotiv'))):
            combo.setAccessibleName(caption)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            if combo is self.screen:
                form.addRow(caption, combo)
            else:
                row = QHBoxLayout()
                row.addWidget(combo, 1)
                row.addWidget(self.choose)
                form.addRow(caption, row)
        root.addLayout(form)
        self.preview = ImagePreview()
        root.addWidget(self.preview, 1)
        buttons = QHBoxLayout()
        self.apply = QPushButton(tr('Hintergrundbild übernehmen'))
        self.reload = QPushButton(tr('Aktualisieren'))
        for btn in (self.apply,self.reload):
            btn.setAutoDefault(False)
            buttons.addWidget(btn)
        buttons.addStretch()
        root.addLayout(buttons)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.screen.currentIndexChanged.connect(self.select_image)
        self.motif.currentIndexChanged.connect(self.select_image)
        self.choose.clicked.connect(self.browse)
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.decoded.connect(self.finish_image)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.loaded_art:
            self.motif.addItem(tr('Aktueller Hintergrund'), '')
            for title,path in artwork():
                self.motif.addItem(title, path)
            self.loaded_art = True
        if not self.busy:
            self.load()

    def controls(self):
        ready = not self.busy and self.screen.currentData() is not None
        for item in (self.screen,self.motif,self.choose):
            item.setEnabled(ready)
        self.reload.setEnabled(not self.busy)
        entry = self.screen.currentData() or {}
        selected = self.motif.currentData()
        current = current_path(entry)
        self.apply.setEnabled(bool(ready and not entry.get('readOnly') and selected and selected != current and not self.preview.photo.isNull()))

    def load(self):
        self.busy = True
        self.controls()
        self.worker.run(['--list'], self.receive)

    def receive(self, state, message=''):
        saved = self.screen.currentData() or {}
        self.owner = state.get('owner','')
        self.screen.blockSignals(True)
        self.screen.clear()
        target = 0
        for row in sorted(state.get('screens', []), key=lambda r:r['screen']):
            matched = [s for s in QGuiApplication.screens() if s.geometry().getRect()==
                       (row['x'],row['y'],row['width'],row['height'])]
            name = tr('Bildschirm {number}', number=row['screen']+1)
            if len(matched)==1:
                name += ' · ' + (matched[0].model() or matched[0].name())
            self.screen.addItem(name, row)
            if row['id']==saved.get('id'):
                target = self.screen.count()-1
        self.screen.setCurrentIndex(target)
        self.screen.blockSignals(False)
        self.busy = False
        self.motif.blockSignals(True)
        self.motif.setCurrentIndex(0)
        self.motif.blockSignals(False)
        if self.initial_photo and self.screen.count():
            self.offer(self.initial_photo)
            self.initial_photo = ''
        else:
            self.select_image()
        if message or not self.screen.count():
            self.status.setText(message or tr('Die Desktop-Sitzung meldet keinen verfügbaren Bildschirm.'))

    def select_image(self):
        self.serial += 1
        serial = self.serial
        entry = self.screen.currentData() or {}
        path = self.motif.currentData() or current_path(entry)
        self.preview.photo = QImage()
        self.preview.setText(tr('Vorschau wird geladen …') if path else tr('Für diesen Hintergrund ist keine Bildvorschau verfügbar.'))
        self.preview.update()
        message = ''
        if entry.get('readOnly'):
            message = tr('Dieser Desktop ist für Änderungen gesperrt.')
        elif self.motif.currentData() and entry.get('plugin') != 'org.kde.image':
            message = tr('Beim Übernehmen ersetzt das Bild die bisherige Hintergrunddarstellung.')
        self.status.setText(message)
        self.controls()
        if not path:
            return

        def decode():
            reader = QImageReader(path)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.boundedTo(size.scaled(QSize(1280, 720), Qt.KeepAspectRatio)))
            photo = reader.read()
            if not is_deleted(self):
                self.decoded.emit(serial, photo)
        QThreadPool.globalInstance().start(decode)

    def finish_image(self, serial, photo):
        if serial != self.serial:
            return
        self.preview.photo = photo
        self.preview.setText(tr('Das Bild konnte nicht gelesen werden.') if photo.isNull() else '')
        self.preview.update()
        self.controls()

    def browse(self):
        path = choose_local_path(self, tr('Hintergrundbild auswählen'), '',
                                 tr('Bilder (*.png *.jpg *.jpeg *.webp *.PNG *.JPG *.JPEG *.WEBP)'))
        if path:
            self.offer(path)

    def offer(self, path):
        if not self.screen.count():
            self.initial_photo = path
            return
        index = self.motif.findData(path)
        if index < 0:
            self.motif.addItem(Path(path).name, path)
            index = self.motif.count()-1
        self.motif.setItemData(index, path, Qt.ToolTipRole)
        self.motif.setCurrentIndex(index)

    def save(self):
        if not self.apply.isEnabled():
            return
        self.busy = True
        self.controls()
        self.status.setText(tr('Hintergrundbild wird übernommen …'))
        def done(state):
            if 'screens' in state:
                self.receive(state, tr('Hintergrundbild für diesen Bildschirm übernommen.'))
                return
            reason = {'locked':tr('Dieser Desktop ist für Änderungen gesperrt.'),
                      'changed':tr('Der Desktop wurde inzwischen geändert. Bitte das Bild erneut auswählen.'),
                      'file':tr('Das Bild ist nicht mehr verfügbar. Bitte erneut auswählen.'),
                      'unconfirmed':tr('Der Desktop hat das neue Hintergrundbild nicht bestätigt.')}
            message = reason.get(state.get('error'),tr('Das Hintergrundbild konnte nicht übernommen werden.'))
            self.worker.run(['--list'], lambda latest: self.receive(latest, message))
        self.worker.run(['--set',self.owner,json.dumps(self.screen.currentData()),self.motif.currentData()],done)
