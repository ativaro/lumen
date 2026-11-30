"""Edit the desktop's shared day and night schedule."""
from PySide6.QtCore import QDate, QDateTime, Qt, QTime, QTimer
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QTimeEdit, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class DayNight(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-colors')
        self.forecast_worker = SettingsProcess(self, 'lumen-colors')
        self.forecast_timer = QTimer(self, singleShot=True, interval=250)
        self.forecast_timer.timeout.connect(self.read_forecast)
        self.state = {}
        self.baseline = {}
        self.busy = self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(self.form)
        self.source = QComboBox()
        self.source.addItem(tr('Sonnenaufgang und Sonnenuntergang'), 'Location')
        self.source.addItem(tr('Feste Uhrzeiten'), 'Times')
        self.location = QComboBox()
        self.location.addItem(tr('Standortdienst des Systems'), True)
        self.location.addItem(tr('Koordinaten eingeben'), False)
        self.latitude, self.longitude = QDoubleSpinBox(), QDoubleSpinBox()
        for widget, limit in ((self.latitude, 90), (self.longitude, 180)):
            widget.setDecimals(6)
            widget.setRange(-limit, limit)
            widget.setSuffix('°')
        self.morning, self.evening, self.duration = QTimeEdit(), QTimeEdit(), QTimeEdit()
        self.duration.setTimeRange(QTime(0, 1), QTime(10, 0))
        self.duration.setDisplayFormat('HH:mm:ss')
        self.fields = {
            'source': (self.source, 'Zeiten bestimmen'),
            'automaticLocation': (self.location, 'Standort'),
            'manualLatitude': (self.latitude, 'Breitengrad'),
            'manualLongitude': (self.longitude, 'Längengrad'),
            'sunriseStart': (self.morning, 'Tagesbeginn'),
            'sunsetStart': (self.evening, 'Nachtbeginn'),
            'transitionDuration': (self.duration, 'Dauer je Übergang'),
        }
        for widget, title in self.fields.values():
            self.form.addRow(tr(title), widget)
            widget.setAccessibleName(tr(title))
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self.controls)
            elif isinstance(widget, QTimeEdit):
                widget.timeChanged.connect(self.controls)
            else:
                widget.valueChanged.connect(self.controls)
        self.hint = QLabel(tr('Der Standortdienst des Desktops ermittelt deinen Standort für die Sonnenzeiten.'), wordWrap=True)
        layout.addWidget(self.hint)
        self.today = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.today)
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
        return dict(source=self.source.currentData(), automaticLocation=self.location.currentData(),
                    manualLatitude=self.latitude.value(), manualLongitude=self.longitude.value(),
                    sunriseStart=self.morning.time().toString(Qt.ISODate),
                    sunsetStart=self.evening.time().toString(Qt.ISODate),
                    transitionDuration=QTime(0, 0).secsTo(self.duration.time()))

    def relevant(self, key):
        if key == 'source':
            return True
        solar = self.source.currentData() == 'Location'
        if key == 'automaticLocation':
            return solar
        if key in ('manualLatitude', 'manualLongitude'):
            return solar and self.location.currentData() is False
        return not solar

    def changes(self):
        return {k: v for k, v in self.values().items() if self.relevant(k) and self.baseline.get(k) != v}

    def controls(self, *_):
        if not hasattr(self, 'apply'):
            return
        ready = bool(self.state) and not self.busy
        locks = self.state.get('locked', {})
        for key, (widget, _) in self.fields.items():
            self.form.setRowVisible(widget, self.relevant(key))
            widget.setEnabled(ready and not locks.get(key))
        self.hint.setVisible(self.relevant('automaticLocation') and self.location.currentData() is True)
        self.apply.setEnabled(bool(ready and self.changes()))
        self.reload.setEnabled(not self.busy)

    def read_forecast(self):
        def received(reply):
            current = QDate.currentDate()
            for day in reply.get('days', []):
                local = {key: QDateTime.fromMSecsSinceEpoch(stamp) for key, stamp in day.items()}
                if local['noon'].date() == current:
                    self.today.setText(tr('Heute beginnen die Übergänge um {day} und {night}.').format(
                        day=local['morning'].toString('HH:mm'), night=local['evening'].toString('HH:mm')))
                    self.today.show()
                    return
            self.today.setText(tr('Die aktuellen Sonnenzeiten sind momentan nicht verfügbar.'))
            self.today.setVisible(self.state.get('source') == 'Location')
        self.forecast_worker.run(['--day-night-forecast'], received)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.state or not self.changes()):
            self.load()

    def load(self, checked=False, *, message=''):
        self.busy = True
        self.controls()
        self.worker.run(['--day-night'], lambda reply: self.render(reply, message))

    def render(self, reply, message=''):
        self.state = reply.get('state', {})
        if self.state:
            for widget, key in ((self.source, 'source'), (self.location, 'automaticLocation')):
                widget.setCurrentIndex(widget.findData(self.state[key]))
            for widget, key in ((self.morning, 'sunriseStart'), (self.evening, 'sunsetStart')):
                time = QTime.fromString(self.state[key], Qt.ISODate)
                widget.setDisplayFormat('HH:mm:ss' if time.second() else 'HH:mm')
                widget.setTime(time)
            self.duration.setTime(QTime(0, 0).addSecs(self.state['transitionDuration']))
            self.latitude.setValue(self.state['manualLatitude'])
            self.longitude.setValue(self.state['manualLongitude'])
        self.baseline = self.values()
        self.busy = self.writing = False
        self.controls()
        if not self.state:
            message = tr('Die Tages- und Nachtzeiten sind in dieser Sitzung nicht verfügbar.')
        elif any(self.state['locked'].values()):
            message = '\n'.join(filter(None, (message, tr('Gesperrte Vorgaben werden vom System verwaltet.'))))
        self.status.setText(message)
        self.today.hide()
        if self.state:
            self.forecast_timer.start()

    def save(self):
        self.busy = self.writing = True
        self.controls()
        def saved(reply):
            if 'state' in reply:
                self.render(reply, tr('Gespeichert.'))
            elif reply.get('error') == 'changed':
                self.load(message=tr('Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.'))
            else:
                reasons = {'overlap': 'Die beiden Übergänge überschneiden sich. Ändere die Uhrzeiten oder verkürze die Dauer.',
                           'locked': 'Diese Einstellung wird zentral verwaltet.',
                           'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.'}
                self.busy = self.writing = False
                self.controls()
                self.status.setText(tr(reasons.get(reply.get('error'), 'Der Zeitplan konnte nicht gespeichert werden.')))
        self.worker.run(['--day-night-apply'], saved, payload={'stamp': self.state['stamp'], 'changes': self.changes()})
