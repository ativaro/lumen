"""Preview installed desktop themes, then apply the confirmed choice."""
import base64
from collections import Counter
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


class ThemePicker(QWidget):
    command_prefix = '--'

    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, self.helper)
        self.preview = SettingsProcess(self, self.helper)
        self.state = {}
        self.locked_themes = set()
        self.stamp = ''
        self.busy = False
        self.stale = False
        self.timer = QTimer(self, singleShot=True, interval=75)
        self.timer.timeout.connect(self.render)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.theme = QComboBox()
        self.theme.setAccessibleName(tr(self.title))
        self.theme.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        form.addRow(tr(self.title), self.theme)
        self.theme.currentIndexChanged.connect(self.changed)
        layout.addLayout(form)

        samples = QHBoxLayout()
        self.images = []
        for sample in self.samples:
            name = tr(sample)
            column = QVBoxLayout()
            icon = QLabel(alignment=Qt.AlignCenter)
            icon.setAccessibleName(tr('Vorschau: {0}', name))
            icon.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            icon.setMinimumHeight(48)
            column.addWidget(icon)
            column.addWidget(QLabel(name, alignment=Qt.AlignCenter))
            samples.addLayout(column, 1)
            self.images.append(icon)
        layout.addLayout(samples)
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        self.actions = QHBoxLayout()
        for button in (self.apply, self.reload):
            button.setAutoDefault(False)
            self.actions.addWidget(button)
        self.actions.addStretch()
        layout.addLayout(self.actions)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.controls()

    def controls(self):
        ready = bool(self.state) and not self.busy and not self.stale
        self.theme.setEnabled(ready)
        self.reload.setEnabled(not self.busy)
        self.apply.setEnabled(bool(ready and self.stamp and not self.selection_locked()
                                   and (self.theme.currentData() != self.state['theme'] or self.state.get('outOfSync', False))))

    def selection_locked(self):
        return self.state.get('locked') or self.theme.currentData() in self.locked_themes

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.state or self.theme.currentData() == self.state['theme']):
            self.load()

    def load(self):
        self.busy = True
        self.preview.cancel()
        self.timer.stop()
        self.controls()
        self.backend.run([self.command_prefix + 'list'], self.loaded)

    def loaded(self, reply):
        self.state = reply.get('state', {})
        self.theme.clear()
        themes = reply.get('themes', [])
        self.locked_themes = {row['id'] for row in themes if row.get('locked')}
        counts = Counter(row['name'] for row in themes)
        for row in sorted(themes, key=lambda t: (t['name'].casefold(), t['id'])):
            name = row['name']
            if counts[name] > 1:
                name = f"{name} ({row['id']})"
            self.theme.addItem(name, row['id'])
        if self.state:
            current = self.state['theme']
            index = self.theme.findData(current)
            if index < 0:
                self.theme.addItem(tr('{0} (nicht verfügbar)', current), None)
                index = self.theme.count() - 1
            self.theme.setCurrentIndex(index)
        self.busy = self.stale = False
        self.changed()

    def changed(self):
        if self.busy:
            return
        self.stamp = ''
        self.theme.setToolTip(self.theme.currentText())
        self.preview.cancel()
        self.timer.stop()
        for label in self.images:
            label.setText('—')
        if not self.state:
            self.status.setText(tr(self.load_error))
        elif self.selection_locked():
            self.status.setText(tr('Diese Einstellung wird zentral verwaltet.'))
        else:
            self.status.clear()
        if self.state and self.theme.currentData():
            self.timer.start()
        self.controls()

    def render(self):
        theme = self.theme.currentData()

        def drawn(reply):
            if theme != self.theme.currentData():
                return
            images = reply.get('images', [])
            for label, image in zip(self.images, images):
                pixmap = QPixmap()
                if image and pixmap.loadFromData(base64.b64decode(image), 'PNG'):
                    pixmap.setDevicePixelRatio(max(pixmap.width() / self.sample_width, pixmap.height() / 48))
                    label.setPixmap(pixmap)
            self.stamp = reply.get('stamp', '')
            if self.stamp and not any(images) and not self.selection_locked():
                self.status.setText(tr('Dieses Design enthält keine der drei Beispielgrafiken.'))
            elif not self.stamp:
                self.status.setText(tr(self.missing))
            self.controls()
        self.preview.run([self.command_prefix + 'preview'], drawn, payload={'theme': theme})

    def save(self):
        if not self.apply.isEnabled():
            return
        self.busy = True
        self.controls()

        def done(reply):
            self.busy = False
            if 'state' in reply:
                self.state = reply['state']
                self.status.setText(tr(self.saved) if reply.get('notified', True) else
                                    tr('Gespeichert. Bereits geöffnete Anwendungen müssen eventuell neu gestartet werden.'))
            else:
                error = reply.get('error')
                self.stale = error in ('changed', 'locked', 'missing', 'write', 'timeout')
                self.status.setText(tr({
                    'changed': self.changed_message,
                    'locked': 'Diese Einstellung wird zentral verwaltet.',
                    'missing': self.missing,
                    'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                }.get(error, self.apply_error)))
            self.controls()
        self.backend.run([self.command_prefix + 'apply'], done, timeout_ms=24000,
                         payload={'before': self.state, 'theme': self.theme.currentData(), 'stamp': self.stamp})
