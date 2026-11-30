"""Mouse and touchpad controls backed by the session's input devices."""
from collections import Counter

from PySide6.QtCore import Qt, QTimer, SLOT, Slot
from PySide6.QtDBus import QDBusConnection, QDBusServiceWatcher
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QSlider, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


METHODS = (
    ('accelerationProfile', 'Zeigerbewegung',
     [('pointerAccelerationProfileFlat', 'Gleichmäßig'), ('pointerAccelerationProfileAdaptive', 'Mit Beschleunigung')]),
    ('scrollMethod', 'Scrollen', [('scrollTwoFinger', 'Mit zwei Fingern'), ('scrollEdge', 'Am Rand')]),
    ('clickMethod', 'Klick beim Drücken',
     [('clickMethodAreas', 'Nach Tastenbereich'), ('clickMethodClickfinger', 'Nach Fingeranzahl')]),
    ('lmrTapButtonMap', 'Rechtsklick beim Tippen', [(False, 'Mit zwei Fingern'), (True, 'Mit drei Fingern')]),
)


class PointerSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-pointer')
        self.busy = self.writing = self.pending_reload = False
        self.owner = ''
        self.devices = []
        self.monitor = None
        self.reload_timer = QTimer(self, singleShot=True, interval=180)
        self.reload_timer.timeout.connect(self.load)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.form = QFormLayout()
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(self.form)
        self.picker = QComboBox()
        self.picker.setAccessibleName(tr('Eingabegerät'))
        self.picker.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.picker.currentIndexChanged.connect(self.render)
        self.form.addRow(tr('Gerät'), self.picker)

        level = QHBoxLayout()
        self.speed = QSlider(Qt.Horizontal)
        self.speed.setRange(-100, 100)
        self.speed.setSingleStep(1)
        self.speed.setPageStep(10)
        self.speed.setTickPosition(QSlider.TicksBelow)
        self.speed.setTickInterval(50)
        self.speed.setAccessibleDescription(tr('Nach links langsamer, nach rechts schneller.'))
        self.offset = QLabel(tr('Mitte'))
        self.speed.setAccessibleName(tr('Zeigergeschwindigkeit'))
        self.speed.valueChanged.connect(self.speed_action)
        self.apply_speed = QPushButton(tr('Übernehmen'))
        self.apply_speed.setAccessibleName(tr('Zeigergeschwindigkeit übernehmen'))
        self.apply_speed.setAutoDefault(False)
        self.apply_speed.clicked.connect(lambda: self.change('pointerAcceleration', self.speed.value() / 100))
        level.addWidget(self.speed, 1)
        level.addWidget(self.offset)
        level.addWidget(self.apply_speed)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.form.addRow(tr('Zeigergeschwindigkeit'), level)
        self.methods = {}
        for key, title, options in METHODS:
            choice = QComboBox()
            choice.setAccessibleName(tr(title))
            choice.setPlaceholderText(tr('Andere Methode'))
            for value, name in options:
                choice.addItem(tr(name), value)
            choice.activated.connect(lambda index, key=key, choice=choice: self.change(key, choice.itemData(index)))
            self.form.addRow(tr(title), choice)
            self.methods[key] = choice
        self.switches = {}
        for key, title in [('leftHanded', 'Primäre Taste rechts'), ('naturalScroll', 'Natürliche Scrollrichtung'),
                           ('middleEmulation', 'Linke und rechte Taste zusammen für Mittelklick'),
                           ('tapToClick', 'Tippen zum Klicken'), ('tapAndDrag', 'Ziehen durch Doppeltippen'),
                           ('tapDragLock', 'Ziehen beim Abheben fortsetzen'),
                           ('disableWhileTyping', 'Touchpad beim Tippen aussetzen')]:
            toggle = QCheckBox(tr(title))
            toggle.clicked.connect(lambda checked, key=key: self.change(key, checked))
            self.form.addRow(toggle)
            self.switches[key] = toggle
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.reload = QPushButton(tr('Aktualisieren'))
        self.reload.setAutoDefault(False)
        self.reload.clicked.connect(lambda: self.load())
        layout.addWidget(self.reload, alignment=Qt.AlignLeft)
        layout.addStretch()
        self.render()

    def showEvent(self, event):
        super().showEvent(event)
        if self.monitor is None:
            bus = QDBusConnection.sessionBus()
            service = 'org.kde.KWin'
            self.monitor = QDBusServiceWatcher(service, bus, QDBusServiceWatcher.WatchForOwnerChange, self)
            self.monitor.serviceOwnerChanged.connect(self.devices_changed)
            for signal in ('deviceAdded', 'deviceRemoved'):
                bus.connect(service, '/org/kde/KWin/InputDevice', 'org.kde.KWin.InputDeviceManager',
                            signal, self, SLOT('devices_changed(QString)'))
        self.load()

    @Slot(str)
    def devices_changed(self, *_):
        if self.isVisible():
            self.reload_timer.start()

    def device(self):
        index = self.picker.currentIndex()
        return self.devices[index] if 0 <= index < len(self.devices) else {}

    def speed_action(self):
        position = self.speed.value()
        self.offset.setText(tr('Mitte') if position == 0 else f'{position:+d}')
        value = self.device().get('values', {}).get('pointerAcceleration')
        self.apply_speed.setEnabled(value is not None and self.speed.value() != round(value * 100) and not self.busy)

    def render(self):
        values = self.device().get('values', {})
        self.form.setRowVisible(0, bool(self.devices))
        self.form.setRowVisible(1, 'pointerAcceleration' in values)
        self.speed.setValue(round(values.get('pointerAcceleration', 0) * 100))
        for key, choice in self.methods.items():
            self.form.setRowVisible(choice, key in values)
            choice.setCurrentIndex(choice.findData(values[key]) if values.get(key) is not None else -1)
        for key, toggle in self.switches.items():
            self.form.setRowVisible(toggle, key in values)
            toggle.setChecked(values.get(key, False))
        self.speed_action()
        self.enable_options()
        self.status.setText(tr('Für dieses Gerät sind keine Einstellungen verfügbar.') if self.devices and not values else '')

    def enable_options(self):
        values = self.device().get('values', {})
        for key, widget in (*self.methods.items(), *self.switches.items()):
            enabled = not self.busy
            if key in ('lmrTapButtonMap', 'tapAndDrag', 'tapDragLock'):
                enabled = enabled and values.get('tapToClick', False)
            if key == 'tapDragLock':
                enabled = enabled and values.get('tapAndDrag', False)
            widget.setEnabled(enabled)

    def loading(self, busy):
        self.busy = busy
        self.picker.setEnabled(not busy)
        self.speed.setEnabled(not busy)
        self.speed_action()
        self.enable_options()
        self.reload.setEnabled(not busy)

    def load(self, notice=''):
        if self.busy:
            self.pending_reload = True
            return
        self.pending_reload = False
        previous = self.device()
        previous_owner = self.owner
        speed = previous.get('values', {}).get('pointerAcceleration')
        draft = self.speed.value() if speed is not None and self.speed.value() != round(speed * 100) else None
        self.loading(True)
        if not self.devices:
            self.status.setText(tr('Eingabegeräte werden gelesen …'))

        def loaded(result):
            self.owner = result.get('owner', '')
            self.devices = result.get('devices', [])
            self.picker.blockSignals(True)
            self.picker.clear()
            counts = Counter(d['name'] for d in self.devices)
            for device in self.devices:
                name = device['name']
                if counts[name] > 1:
                    name += ' (' + device['id'] + ')'
                self.picker.addItem(name, device['identity'])
                self.picker.setItemData(self.picker.count()-1, device['id'], Qt.ToolTipRole)
            idx = self.picker.findData(previous.get('identity', ''))
            self.picker.setCurrentIndex(idx if idx >= 0 else (0 if self.devices else -1))
            self.picker.blockSignals(False)
            self.loading(False)
            self.render()
            if idx >= 0 and previous_owner == self.owner and draft is not None and self.device()['values'].get('pointerAcceleration') == speed:
                self.speed.setValue(draft)
            if not self.owner:
                self.status.setText(tr('Die Geräteverwaltung ist in dieser Sitzung nicht erreichbar.'))
            elif not self.devices:
                self.status.setText(tr('Keine Maus und kein Touchpad gefunden.'))
            elif notice:
                self.status.setText(notice)
            if self.pending_reload and self.isVisible():
                self.reload_timer.start()
        self.worker.run(['--list'], loaded)

    def change(self, key, value):
        device = self.device()
        if self.busy or key not in device.get('values', {}):
            return
        payload = {k: device[k] for k in ('id', 'identity')}
        payload.update(owner=self.owner, property=key, before=device['values'][key], value=value)
        self.loading(True)
        self.writing = True

        def changed(result):
            self.writing = False
            self.loading(False)
            if result.get('ok'):
                notice = tr('Eingabeeinstellung übernommen.')
            elif result.get('error') in ('changed', 'unsupported'):
                notice = tr('Das Gerät oder sein Wert hat sich geändert. Prüfe die aktuelle Auswahl.')
            else:
                notice = tr('Die Eingabeeinstellung konnte nicht bestätigt werden.')
            self.load(notice)
        self.worker.run(['--set'], changed, payload=payload)
