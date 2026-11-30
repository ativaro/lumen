"""Choose an exact pixel rectangle in one frame of a portal-authorized source."""
from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImageReader, QPainter, QPen, QRegion
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QLabel, QSizePolicy,
                               QSpinBox, QVBoxLayout, QWidget)

from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_i18n import tr
from window_frost import prepare_frost_window
from window_geometry import fit


class CropPreview(QWidget):
    dragged = Signal(QRect)

    def __init__(self, image, source_size):
        super().__init__()
        self.image = image
        self.source_size = source_size
        self.selection = QRect()
        self.anchor = None
        self.setCursor(Qt.CrossCursor)
        self.setAccessibleName(tr('Vorschau des freigegebenen Bildschirms'))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def image_rect(self):
        size = self.source_size.scaled(self.size(), Qt.KeepAspectRatio)
        target = QRect(QPoint(), size)
        target.moveCenter(self.rect().center())
        return target

    def paintEvent(self, _event):
        target = self.image_rect()
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().base())
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(target, self.image)
        if self.selection.isEmpty():
            return
        sx, sy = target.width() / self.source_size.width(), target.height() / self.source_size.height()
        sel = self.selection
        left, top = round(sel.x()*sx), round(sel.y()*sy)
        right, bottom = round((sel.x()+sel.width())*sx), round((sel.y()+sel.height())*sy)
        box = QRect(target.x()+left, target.y()+top, right-left, bottom-top)
        painter.save()
        painter.setClipRegion(QRegion(target).subtracted(QRegion(box)))
        painter.fillRect(target, QColor(0, 0, 0, 115))
        painter.restore()
        painter.setPen(QPen(self.palette().highlight().color(), 2))
        painter.drawRect(box.adjusted(1, 1, -1, -1))

    def source_point(self, point):
        target = self.image_rect()
        def axis(pos, start, length, pixels):
            return min(pixels, max(0, round((pos-start)*pixels/max(1, length))))
        return QPoint(axis(point.x(), target.x(), target.width(), self.source_size.width()),
                      axis(point.y(), target.y(), target.height(), self.source_size.height()))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.image_rect().contains(event.position().toPoint()):
            self.anchor = self.source_point(event.position())

    def mouseMoveEvent(self, event):
        if self.anchor is not None:
            point = self.source_point(event.position())
            x, y = self.anchor.x(), self.anchor.y()
            self.dragged.emit(QRect(min(x, point.x()), min(y, point.y()),
                                    abs(x-point.x()), abs(y-point.y())))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.anchor is not None:
            self.mouseMoveEvent(event)
            self.anchor = None


class CropDialog(QDialog):
    def __init__(self, png, parent):
        super().__init__(parent)
        buffer = QBuffer()
        buffer.setData(png)
        buffer.open(QIODevice.ReadOnly)
        reader = QImageReader(buffer, b'PNG')
        size = reader.size()
        if not size.isValid() or size.width() < 2 or size.height() < 2:
            raise ValueError('invalid preview dimensions')
        if size.width() > 1600 or size.height() > 1000:
            reader.setScaledSize(size.scaled(QSize(1600, 1000), Qt.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            raise ValueError('unreadable preview')
        self.setWindowTitle(tr('Aufnahmebereich wählen'))
        prepare_frost_window(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self.windowTitle(), tr('Ziehe einen Rahmen oder gib den Ausschnitt in Pixeln ein.')))
        self.preview = CropPreview(image, size)
        layout.addWidget(self.preview, 1)
        fields = QGridLayout()
        layout.addLayout(fields)
        self.inputs = []
        self.updating = False
        for i, (title, maximum) in enumerate(zip(
                (tr('X-Position'), tr('Y-Position'), tr('Breite'), tr('Höhe')),
                (size.width()-2, size.height()-2, size.width(), size.height()))):
            label = QLabel(title)
            spin = QSpinBox()
            spin.setRange(0, maximum)
            spin.setAccessibleName(title)
            label.setBuddy(spin)
            fields.addWidget(label, 0, i)
            fields.addWidget(spin, 1, i)
            self.inputs.append(spin)
            spin.valueChanged.connect(self.fields_changed)
        buttons = QDialogButtonBox()
        self.confirm = buttons.addButton(tr('Aufnahme starten'), QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton(tr('Abbrechen'), QDialogButtonBox.RejectRole)
        self.confirm.setEnabled(False)
        self.confirm.setDefault(True)
        cancel.clicked.connect(self.reject)
        self.confirm.clicked.connect(self.accept)
        layout.addWidget(buttons)
        self.preview.dragged.connect(self.set_selection)
        self.inputs[0].setFocus()
        fit(self, (850, 615))

    def set_selection(self, rect):
        self.updating = True
        x, y, width, height = self.inputs
        x.setValue(rect.x())
        y.setValue(rect.y())
        width.setMaximum(self.preview.source_size.width()-x.value())
        height.setMaximum(self.preview.source_size.height()-y.value())
        width.setValue(rect.width())
        height.setValue(rect.height())
        self.updating = False
        self.preview.selection = QRect(x.value(), y.value(), width.value(), height.value())
        self.preview.update()
        self.confirm.setEnabled(width.value() >= 2 and height.value() >= 2)

    def fields_changed(self):
        if not self.updating:
            self.set_selection(QRect(*(field.value() for field in self.inputs)))
