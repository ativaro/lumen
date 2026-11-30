"""Edit the desktop's font rasterization in the existing Appearance settings."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout,
                               QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class FontRenderingSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, 'lumen-app-style')
        self.before = {}
        self.locked = set()
        self.busy = self.stale = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.form = form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(form)
        self.smoothing = QCheckBox(tr('Schriftkanten glätten'))
        form.addRow(self.smoothing)
        self.fields = {'antiAliasing': self.smoothing}
        for key, title, options in (
            ('hinting', 'Rasteranpassung (Hinting)', ('Keine', 'Leicht', 'Mittel', 'Stark')),
            ('subPixel', 'Subpixel-Anordnung', ('Keine', 'RGB horizontal', 'BGR horizontal', 'RGB vertikal', 'BGR vertikal')),
        ):
            combo = QComboBox()
            combo.addItems([tr(label) for label in options])
            combo.setAccessibleName(tr(title))
            form.addRow(tr(title), combo)
            self.fields[key] = combo
            combo.currentIndexChanged.connect(self.refresh)
        self.exclude = QCheckBox(tr('Bestimmte Schriftgrößen ausnehmen'))
        self.fields['exclude'] = self.exclude
        form.addRow(self.exclude)
        for key, title in (('excludeFrom', 'Von'), ('excludeTo', 'Bis')):
            field = QSpinBox()
            field.setRange(1 if key == 'excludeTo' else 0, 9999)
            field.setSuffix(tr(' pt'))
            field.setAccessibleName(tr(title))
            form.addRow(tr(title), field)
            self.fields[key] = field
            field.valueChanged.connect(self.refresh)
        self.smoothing.toggled.connect(self.refresh)
        self.exclude.toggled.connect(self.refresh)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        for button in (self.apply, self.reload):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.reload.clicked.connect(self.load)
        self.apply.clicked.connect(self.save)
        self.message = ''
        self.refresh()

    def values(self):
        return {key: (field.isChecked() if isinstance(field, QCheckBox) else
                      field.currentIndex() if isinstance(field, QComboBox) else field.value())
                for key, field in self.fields.items()}

    def refresh(self):
        values = self.values()
        ready = bool(self.before) and not self.busy and not self.stale
        for key, field in self.fields.items():
            active = key == 'antiAliasing' or values['antiAliasing']
            if key in ('excludeFrom', 'excludeTo'):
                active = active and values['exclude']
                field.setVisible(values['exclude'])
                label = self.form.labelForField(field)
                label.setVisible(values['exclude'])
            field.setEnabled(ready and active and key not in self.locked)
        valid = not values['exclude'] or values['excludeFrom'] <= values['excludeTo']
        self.apply.setEnabled(ready and valid and self.before != values)
        self.reload.setEnabled(not self.busy)
        message = self.message if valid else tr('Die obere Grenze muss mindestens der unteren entsprechen.')
        self.status.setText(message or (tr('Diese Einstellung wird zentral verwaltet.') if self.locked else ''))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.before or self.values() == self.before):
            self.load()

    def load(self):
        self.busy = True
        self.refresh()
        self.backend.run(['--smoothing'], self.received)

    def save(self):
        if self.apply.isEnabled():
            self.busy = True
            self.refresh()
            self.backend.run(['--set-smoothing'], lambda reply: self.received(reply, saved=True),
                             payload={'before': self.before, 'after': self.values()})

    def received(self, reply, saved=False):
        self.busy = False
        values = reply.get('values')
        if isinstance(values, dict) and values.keys() == self.fields.keys():
            self.before, self.locked, self.stale = values, set(reply.get('locked', [])), False
            for key, field in self.fields.items():
                if isinstance(field, QCheckBox):
                    field.setChecked(values[key])
                elif isinstance(field, QComboBox):
                    field.setCurrentIndex(values[key])
                else:
                    field.setValue(values[key])
                field.setToolTip(tr('Diese Einstellung wird zentral verwaltet.') if key in self.locked else '')
            self.message = tr('Gespeichert. Bereits geöffnete Anwendungen müssen eventuell neu gestartet werden.') if saved else ''
        else:
            error = reply.get('error')
            self.stale = error != 'busy'
            self.message = tr({
                'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                'changed': 'Die Einstellungen wurden inzwischen geändert. Lade sie neu.',
                'locked': 'Diese Einstellung wird zentral verwaltet.',
                'profile': 'Prüfe, ob deine persönliche Fontconfig-Datei gültig und beschreibbar ist.',
            }.get(error, 'Die Schriftglättung konnte nicht gespeichert werden.' if saved else
                  'Die Schriftglättung konnte nicht geladen werden.'))
        self.refresh()
