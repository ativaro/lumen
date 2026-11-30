"""Configure the desktop volume keys and their on-screen feedback."""
import json

from PySide6.QtWidgets import (QAbstractScrollArea, QCheckBox, QDialog, QDialogButtonBox,
    QFormLayout, QFrame, QLabel, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess
from tools_ui import label


class VolumeControls(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Lautstärketasten und Anzeigen'))
        self.worker = SettingsProcess(self, 'lumen-notice-settings')
        self.before = {}
        self.fields = {}
        self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        body = QWidget()
        self.form = QFormLayout(body)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.step = QSpinBox()
        self.step.setRange(1, 100)
        self.step.setSuffix(' %')
        self.step.valueChanged.connect(self.validate)
        self.form.addRow(tr('Schrittweite pro Tastendruck'), self.step)
        self.fields['VolumeStep'] = self.step
        self.add_check('RaiseMaximumVolume', tr('Lautstärke über 100 % erlauben'))
        self.add_check('AudioFeedback', tr('Ton bei Lautstärkeänderungen'))
        self.heading = label(tr('Einblenden bei'), 'heading')
        self.form.addRow(self.heading)
        for key, text in (
                ('VolumeOsd', tr('Lautstärkeänderung')),
                ('MicrophoneSensitivityOsd', tr('Änderung des Mikrofonpegels')),
                ('MuteOsd', tr('Stummschalten und Freigeben')),
                ('PushToTalkOsd', tr('Push-to-Talk')),
                ('MutedMicrophoneReminderOsd', tr('App verwendet stummes Mikrofon')),
                ('DefaultOutputDeviceOsd', tr('Wechsel der Standardausgabe'))):
            self.add_check(key, text)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        self.save.setText(tr('Speichern'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.reload = QPushButton(tr('Neu laden'))
        self.buttons.addButton(self.reload, QDialogButtonBox.ResetRole)
        self.reload.clicked.connect(self.load)
        self.buttons.accepted.connect(self.apply)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.load()

    def add_check(self, key, text):
        widget = QCheckBox(text)
        widget.toggled.connect(self.validate)
        self.form.addRow(widget)
        self.fields[key] = widget

    def load(self):
        self.before = {}
        self.save.setEnabled(False)
        self.reload.hide()
        self.status.setText(tr('Einstellungen werden geladen …'))
        self.status.show()
        for widget in self.fields.values():
            widget.setEnabled(False)
        self.worker.run(['--volume-controls'], self.loaded)

    def loaded(self, reply):
        values = reply.get('values', {})
        for key, widget in self.fields.items():
            self.form.setRowVisible(widget, key in values)
            widget.setEnabled(key in values and key not in reply.get('locked', []))
            if key in values:
                if widget is self.step:
                    widget.setValue(values[key])
                else:
                    widget.setChecked(values[key])
        self.heading.setVisible(any(k.endswith('Osd') for k in values))
        self.before = values
        note = ''
        if not values:
            note = tr('Die Lautstärkesteuerung ist nicht verfügbar.')
        elif reply.get('locked'):
            note = tr('Gesperrte Einstellungen werden vom System verwaltet.')
        self.status.setText(note)
        self.status.setVisible(bool(note))
        self.reload.setVisible(not values)
        self.validate()
        self.adjustSize()

    def changes(self):
        delta = {}
        for key, old in self.before.items():
            widget = self.fields.get(key)
            if widget is None or not widget.isEnabled():
                continue
            value = self.step.value() if widget is self.step else widget.isChecked()
            if value != old:
                delta[key] = [old, value]
        return delta

    def validate(self):
        self.save.setEnabled(bool(self.changes()) and not self.writing)

    def apply(self):
        changes = self.changes()
        if self.writing or not changes:
            return
        self.writing = True
        self.buttons.setEnabled(False)
        for widget in self.fields.values():
            widget.setEnabled(False)
        self.status.setText(tr('Wird gespeichert …'))
        self.status.show()
        self.worker.run(['--volume-controls', json.dumps(changes)], self.applied)

    def applied(self, reply):
        self.writing = False
        if 'values' in reply:
            self.accept()
            return
        self.buttons.setEnabled(True)
        self.before = {}
        self.save.setEnabled(False)
        self.status.setText({
            'changed': tr('Die Einstellungen wurden inzwischen geändert. Bitte neu laden.'),
            'locked': tr('Diese Einstellung wird vom System verwaltet.'),
        }.get(reply.get('error'), tr('Speichern fehlgeschlagen. Bitte neu laden.')))
        self.reload.show()

    def reject(self):
        if not self.writing:
            super().reject()
