"""Night light controls in the display settings. KWin owns the preview deadline."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class NightLight(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-colors')
        self.state = {}
        self.runtime = {}
        self.busy = self.writing = False
        self.preview_timer = QTimer(self, singleShot=True)
        self.preview_timer.setTimerType(Qt.PreciseTimer)
        self.preview_timer.timeout.connect(self.preview_ended)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.active = QCheckBox(tr('Nachtlicht einschalten'))
        layout.addWidget(self.active)
        self.form = QFormLayout()
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(self.form)
        self.mode = QComboBox()
        self.form.addRow(tr('Zeitsteuerung'), self.mode)
        self.schedule = QPushButton(tr('Tages- und Nachtzeiten bearbeiten …'))
        self.schedule.setAutoDefault(False)
        self.schedule.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.schedule.clicked.connect(lambda: parent.open_page(parent.day_night_page))
        self.form.addRow('', self.schedule)
        self.day, self.day_test, self.day_row = self.temperature('Farbtemperatur am Tag', 'Farbtemperatur für den Tag testen')
        self.night, self.night_test, self.night_row = self.temperature('Farbtemperatur bei Nacht', 'Farbtemperatur für die Nacht testen')
        self.stop = QPushButton(tr('Vorschau beenden'))
        self.stop.clicked.connect(self.stop_preview)
        layout.addWidget(self.stop, alignment=Qt.AlignLeft)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        for button in (self.apply, self.reload):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.active.toggled.connect(self.controls)
        self.mode.currentIndexChanged.connect(self.controls)
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        for button in (self.day_test, self.night_test, self.stop, self.apply, self.reload):
            button.setAutoDefault(False)
        self.controls()

    def temperature(self, title, test_label):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        spin = QSpinBox()
        spin.setRange(1000, 6500)
        spin.setSingleStep(100)
        spin.setSuffix(' K')
        spin.setAccessibleName(tr(title))
        spin.valueChanged.connect(self.controls)
        test = QPushButton(tr('Vorschau'))
        test.setAccessibleName(tr(test_label))
        test.clicked.connect(lambda: self.preview(spin.value()))
        layout.addWidget(spin)
        layout.addWidget(test)
        layout.addStretch()
        self.form.addRow(tr(title), row)
        return spin, test, row

    def changes(self):
        draft = dict(active=self.active.isChecked(), mode=self.mode.currentData(),
                     dayTemperature=self.day.value(), nightTemperature=self.night.value())
        return {key: value for key, value in draft.items() if value != self.state.get(key)}

    def controls(self, *_):
        ready = bool(self.state) and not self.busy
        locked = self.state.get('locked', {})
        scheduled = self.mode.currentData() != self.state.get('modes', {}).get('Constant')
        self.form.setRowVisible(self.schedule, scheduled)
        self.form.setRowVisible(self.day_row, bool(self.state) and scheduled)
        night_label = tr('Farbtemperatur bei Nacht') if scheduled else tr('Farbtemperatur')
        self.form.labelForField(self.night_row).setText(night_label)
        self.night.setAccessibleName(night_label)
        self.active.setEnabled(ready and not locked.get('active'))
        self.mode.setEnabled(ready and not locked.get('mode') and self.active.isChecked())
        self.day.setEnabled(ready and not locked.get('dayTemperature'))
        self.night.setEnabled(ready and not locked.get('nightTemperature'))
        for test in (self.day_test, self.night_test):
            test.setEnabled(ready)
        self.stop.setVisible(self.preview_timer.isActive())
        self.stop.setEnabled(ready)
        self.apply.setEnabled(bool(ready and self.changes()))
        self.reload.setEnabled(not self.busy)

    def message(self, text=''):
        details = []
        if text:
            details.append(text)
        if self.runtime and self.runtime.get('inhibited'):
            details.append(tr('Das Nachtlicht ist in der Sitzung vorübergehend pausiert.'))
        if any(self.state.get('locked', {}).values()):
            details.append(tr('Gesperrte Vorgaben werden vom System verwaltet.'))
        self.status.setText('\n'.join(details))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.state or not self.changes()):
            self.load()

    def load(self, checked=False, *, message=''):
        self.busy = True
        self.controls()
        self.worker.run(['--night-light'], lambda reply: self.render(reply, message))

    def render(self, reply, message=''):
        self.state = reply.get('state', {})
        self.runtime = reply.get('runtime') or {}
        self.mode.clear()
        modes = self.state.get('modes', {})
        for key, label in [('DarkLight', 'Nach Tages- und Nachtzeiten'), ('Constant', 'Durchgehend')]:
            if key in modes:
                self.mode.addItem(tr(label), modes[key])
        if self.state:
            current = self.state['mode']
            if self.mode.findData(current) < 0:
                self.mode.addItem(tr('Vorhandene Zeitsteuerung'), current)
            self.mode.setCurrentIndex(self.mode.findData(current))
        self.day.setValue(self.state.get('dayTemperature', 6500))
        self.night.setValue(self.state.get('nightTemperature', 4500))
        self.active.setChecked(self.state.get('active', False))
        self.busy = self.writing = False
        self.controls()
        self.message(message if self.state else tr('In dieser Sitzung ist das Nachtlicht nicht verfügbar.'))

    def preview_ended(self):
        self.message()
        self.controls()

    def preview(self, kelvin):
        self.busy = True
        self.controls()
        def received(reply):
            self.busy = False
            if reply.get('preview'):
                self.preview_timer.start(reply['preview'] * 1000)
                self.message(tr('Vorschau für 15 Sekunden.'))
            else:
                self.message(tr('Die Vorschau ist nicht verfügbar.'))
            self.controls()
        self.worker.run(['--night-preview'], received, payload={'temperature': kelvin})

    def stop_preview(self, checked=False, *, then=None):
        self.busy = True
        self.controls()
        def stopped(reply):
            self.busy = False
            if reply.get('stopped'):
                self.preview_timer.stop()
                self.message()
                if then:
                    then()
                    return
            else:
                self.message(tr('Die Vorschau endet nach 15 Sekunden automatisch.'))
            self.writing = False
            self.controls()
        self.worker.run(['--night-stop'], stopped)

    def save(self):
        self.writing = True
        if self.preview_timer.isActive():
            self.stop_preview(then=self.save)
            return
        data = {'changes': self.changes(), 'stamp': self.state['stamp']}
        self.busy = True
        self.controls()
        def saved(reply):
            if 'state' in reply:
                self.render(reply, tr('Gespeichert.') if reply.get('confirmed') else
                            tr('Gespeichert. Die Sitzung hat die Änderung noch nicht bestätigt.'))
                return
            reasons = {'changed': 'Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.',
                       'locked': 'Diese Einstellung wird zentral verwaltet.',
                       'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.'}
            self.load(message=tr(reasons.get(reply.get('error'), 'Das Nachtlicht konnte nicht gespeichert werden.')))
        self.worker.run(['--night-apply'], saved, payload=data)
