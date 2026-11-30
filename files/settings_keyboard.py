"""Keyboard repeat and login preferences for the current desktop session."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class KeyboardSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-app-style')
        self.before, self.baseline, self.locked = {}, {}, set()
        self.busy = self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(form)
        self.mode, self.num_lock = QComboBox(), QComboBox()
        self.mode.addItem(tr('Zeichen wiederholen'), 'repeat')
        self.mode.addItem(tr('Einmal eingeben'), 'nothing')
        for title, value in [('Zustand beibehalten', 2), ('Einschalten', 0), ('Ausschalten', 1)]:
            self.num_lock.addItem(tr(title), value)
        self.delay = QSpinBox()
        self.delay.setRange(100, 5000)
        self.delay.setSuffix(' ms')
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0.2, 200.0)
        self.fields = dict(mode=self.mode, delay=self.delay, rate=self.rate, numLock=self.num_lock)
        for key, title in [('mode', 'Taste gedrückt halten'), ('delay', 'Verzögerung'),
                           ('rate', 'Wiederholungen pro Sekunde'), ('numLock', 'Num-Lock bei der Anmeldung')]:
            widget = self.fields[key]
            form.addRow(tr(title), widget)
            widget.setAccessibleName(tr(title))
            signal = widget.currentIndexChanged if isinstance(widget, QComboBox) else widget.valueChanged
            signal.connect(self.controls)
        self.tester = QLineEdit()
        self.tester.setClearButtonEnabled(True)
        self.tester.setPlaceholderText(tr('Halte zum Testen eine Taste gedrückt …'))
        self.tester.setAccessibleName(tr('Tippfeld'))
        form.addRow(tr('Tippfeld'), self.tester)
        actions = QHBoxLayout()
        self.apply, self.reload = QPushButton(tr('Übernehmen')), QPushButton(tr('Neu laden'))
        self.apply.setObjectName('primary')
        for button in (self.apply, self.reload):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.controls()

    def values(self):
        return dict(mode=self.mode.currentData(), delay=self.delay.value(), rate=self.rate.value(),
                    numLock=self.num_lock.currentData())

    def editable(self, key):
        return key not in self.locked and (key not in ('rate', 'delay') or self.mode.currentData() == 'repeat')

    def changes(self):
        return {k: v for k, v in self.values().items() if self.editable(k) and self.baseline.get(k) != v}

    def controls(self, *_):
        ready = bool(self.before) and not self.busy
        for key, widget in self.fields.items():
            widget.setEnabled(ready and self.editable(key))
        self.apply.setEnabled(bool(ready and self.changes()))
        self.reload.setEnabled(not self.busy)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.before or not self.changes()):
            self.load()

    def hideEvent(self, event):
        self.tester.clear()
        super().hideEvent(event)

    def load(self, checked=False, *, message=''):
        self.busy = True
        self.controls()
        self.worker.run(['--keyboard'], lambda reply: self.render(reply, message))

    def render(self, reply, message=''):
        self.busy = True
        self.before = reply.get('values', {})
        self.locked = set(reply.get('locked', []))
        if self.before:
            for combo, key, count in ((self.mode, 'mode', 2), (self.num_lock, 'numLock', 3)):
                if combo.count() > count:
                    combo.removeItem(count)
                value = self.before[key]
                if combo.findData(value) < 0:
                    combo.addItem(tr('Bestehende Vorgabe ({value})').format(value=value), value)
                combo.setCurrentIndex(combo.findData(value))
            self.delay.setValue(self.before['delay'])
            self.rate.setValue(self.before['rate'])
        self.baseline = self.values()
        self.busy = self.writing = False
        self.controls()
        if not self.before:
            message = tr('Die Tastatureinstellungen sind in dieser Sitzung nicht verfügbar.')
        elif self.locked:
            message = ' '.join(filter(None, (message, tr('Gesperrte Vorgaben werden vom System verwaltet.'))))
        self.status.setText(message)

    def save(self):
        changes = self.changes()
        if not self.before or self.busy or not changes:
            return
        self.busy = self.writing = True
        self.controls()

        def saved(reply):
            if 'values' in reply:
                self.render(reply, tr('Gespeichert.'))
            elif reply.get('error') in ('locked', 'changed'):
                self.load(message=tr('Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.'))
            else:
                self.busy = self.writing = False
                self.controls()
                message = ('Ein anderes Fenster speichert gerade. Versuche es gleich erneut.' if reply.get('error') == 'busy'
                           else 'Die Tastatureinstellungen konnten nicht gespeichert werden.')
                self.status.setText(tr(message))

        self.worker.run(['--set-keyboard'], saved, payload={'before': self.before, 'changes': changes})
