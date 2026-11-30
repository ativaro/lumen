"""Device hardware controls in the existing Lumen Sound page."""
from PySide6.QtCore import QEvent, QProcess, Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QFormLayout, QFrame, QHBoxLayout, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess
from sound_profiles import SoundProfiles
from tools_ui import label


def channel_label(name):
    return {'front-left': tr('Vorne links'), 'front-right': tr('Vorne rechts'),
            'front-center': tr('Vorne Mitte'), 'rear-left': tr('Hinten links'),
            'rear-right': tr('Hinten rechts'), 'rear-center': tr('Hinten Mitte'),
            'side-left': tr('Seitlich links'), 'side-right': tr('Seitlich rechts'),
            'mono': tr('Mono'), 'lfe': tr('Subwoofer')}.get(name, name)


class SoundDevices(QWidget):
    def __init__(self):
        super().__init__()
        self.worker = SettingsProcess(self, 'lumen-audio-devices')
        self.devices = []
        self.writing = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(16)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        self.controls = QWidget()
        form = QFormLayout(self.controls)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.device = QComboBox()
        self.make_default = QPushButton(tr('Als Standard verwenden'))
        self.make_default.clicked.connect(lambda: self.change('default'))
        form.addRow(tr('Audiogerät'), self.device)
        self.device_state = label('', 'muted')
        defaults = QHBoxLayout()
        defaults.setSpacing(8)
        defaults.addWidget(self.make_default)
        defaults.addWidget(self.device_state)
        defaults.addStretch()
        form.addRow('', defaults)
        self.port = QComboBox()
        self.port.activated.connect(lambda _: self.change('port', self.port.currentData()))
        form.addRow(tr('Anschluss'), self.port)
        self.channel = QComboBox()
        form.addRow(tr('Kanal'), self.channel)
        self.level = QSpinBox()
        self.level.setRange(0, 100)
        self.level.setSuffix(' %')
        self.level.setAccessibleName(tr('Kanalpegel'))
        self.level_apply = QPushButton(tr('Pegel setzen'))
        self.level_apply.clicked.connect(lambda: self.change('channel', self.channel.currentData(), self.level.value()))
        self.test = QPushButton(tr('Kanal testen'))
        self.test.clicked.connect(lambda: self.change('test', self.channel.currentData()))
        level_row = QHBoxLayout()
        level_row.setSpacing(8)
        for widget in (self.level, self.level_apply, self.test):
            level_row.addWidget(widget)
        level_row.addStretch()
        form.addRow(tr('Kanalpegel'), level_row)
        self.pan = QSpinBox()
        self.pan.setRange(-100, 100)
        self.pan.setAccessibleName(tr('Stereobalance'))
        self.pan_apply = QPushButton(tr('Balance setzen'))
        self.pan_apply.clicked.connect(lambda: self.change('balance', value=self.pan.value()))
        self.stereo = QWidget()
        pan_row = QHBoxLayout(self.stereo)
        pan_row.setContentsMargins(0, 0, 0, 0)
        pan_row.setSpacing(8)
        for widget in (self.pan, self.pan_apply):
            pan_row.addWidget(widget)
        pan_row.addStretch()
        form.addRow(tr('Stereobalance'), self.stereo)
        self.pan_hint = label(tr('−100 links · 0 Mitte · +100 rechts'), 'muted')
        form.addRow('', self.pan_hint)
        self.form = form
        self.status = label('', 'muted')
        self.status.hide()
        self.profiles = SoundProfiles(self)
        self.profiles.changed.connect(self.refresh_devices)
        self.align_labels()
        layout.addWidget(self.profiles)
        layout.addWidget(self.controls)
        layout.addWidget(self.status)
        layout.addStretch()
        self.volume_controls = QPushButton(tr('Lautstärketasten und Anzeigen …'))
        self.volume_controls.clicked.connect(self.open_volume_controls)
        advanced = QPushButton(tr('Weitere Audioeinstellungen …'))
        advanced.clicked.connect(self.open_advanced)
        links = QFormLayout()
        links.setHorizontalSpacing(8)
        links.setRowWrapPolicy(QFormLayout.WrapLongRows)
        links.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        links.addRow(self.volume_controls, advanced)
        outer.addLayout(links)

        self.device.currentIndexChanged.connect(self.select)
        self.channel.currentIndexChanged.connect(self.select_channel)
        self.level.valueChanged.connect(self.buttons)
        self.pan.valueChanged.connect(self.buttons)
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(self.poll)

    def align_labels(self):
        labels = []
        for form in (self.form, self.profiles.form):
            form.setHorizontalSpacing(8)
            for index in range(form.rowCount()):
                item = form.itemAt(index, QFormLayout.LabelRole)
                if item and item.widget():
                    labels.append(item.widget())
        for widget in labels:
            widget.setMinimumWidth(0)
        width = max((widget.sizeHint().width() for widget in labels), default=0)
        for widget in labels:
            widget.setMinimumWidth(width)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange) and hasattr(self, 'profiles'):
            self.align_labels()

    def open_volume_controls(self):
        from sound_volume_controls import VolumeControls
        dialog = VolumeControls(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def open_advanced(self):
        started, _ = QProcess.startDetached('systemsettings', ['kcm_pulseaudio'])
        if not started:
            self.status.setText(tr('Die erweiterten Audioeinstellungen sind nicht verfügbar.'))
            self.status.show()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        if not self.writing:
            self.worker.cancel()
        super().hideEvent(event)

    def poll(self):
        self.profiles.refresh()
        if self.level_apply.isEnabled() or self.pan_apply.isEnabled() or any(
                c.view().isVisible() for c in (self.device, self.channel, self.port)):
            return
        if self.worker.job is None:
            def update_if_idle(reply):
                if not self.level_apply.isEnabled() and not self.pan_apply.isEnabled() and not any(
                        c.view().isVisible() for c in (self.device, self.channel, self.port)):
                    self.render(reply)
            self.worker.run(['--list'], update_if_idle)

    def refresh(self):
        self.profiles.refresh()
        self.refresh_devices()

    def refresh_devices(self):
        if self.isVisible() and not self.writing:
            self.worker.run(['--list'], self.render)

    def current(self):
        i = self.device.currentIndex()
        return self.devices[i] if 0 <= i < len(self.devices) else {}

    def render(self, reply, message=''):
        self.writing = False
        if 'devices' not in reply:
            message = message or tr('Audiogeräte konnten nicht gelesen werden. Prüfe den Audioserver.')
        devices = reply.get('devices', [])
        old = self.current()
        if self.devices != devices or not self.controls.isEnabled():
            self.devices = devices
            self.device.blockSignals(True)
            self.device.clear()
            for d in devices:
                direction = tr('Ausgabe') if d['output'] else tr('Eingang')
                self.device.addItem(f"{direction} · {d['name']}", d['key'])
            default = next((i for i, d in enumerate(devices) if d['output'] and d['default']), 0)
            i = self.device.findData(old.get('key', ''))
            self.device.setCurrentIndex(i if i >= 0 else default)
            self.device.blockSignals(False)
            self.select()
        self.controls.setEnabled(bool(devices))
        self.controls.setVisible(bool(devices))
        if message or not devices:
            self.status.setText(message or tr('Keine Ein- oder Ausgänge verfügbar.'))
        self.status.setVisible(bool(self.status.text()))

    def select(self):
        d = self.current()
        self.make_default.setText(tr('Standardgerät') if d.get('default') else tr('Als Standard verwenden'))
        self.make_default.setEnabled(bool(d) and not d['default'])
        state = {'RUNNING': tr('Aktiv'), 'IDLE': tr('Bereit'), 'SUSPENDED': tr('Ruht')}.get(d.get('state'), '')
        self.device_state.setText(' · '.join(s for s in (state, tr('Stummgeschaltet') if d.get('muted') else '') if s))
        self.port.clear()
        for port in d.get('ports', []):
            self.port.addItem(port['label'], port['id'])
            item = self.port.model().item(self.port.count() - 1)
            item.setEnabled(port['available'])
        self.port.setCurrentIndex(self.port.findData(d.get('port') or ''))
        self.port.setPlaceholderText(tr('Kein umschaltbarer Anschluss'))
        self.port.setEnabled(any(p['available'] and p['id'] != d.get('port') for p in d.get('ports', [])))
        keep = self.channel.currentData()
        self.channel.blockSignals(True)
        self.channel.clear()
        for c in d.get('channels', []):
            self.channel.addItem(channel_label(c['id']), c['id'])
        self.channel.setCurrentIndex(max(0, self.channel.findData(keep or '')))
        self.channel.blockSignals(False)
        balance = d.get('balance')
        self.form.setRowVisible(self.stereo, balance is not None)
        self.form.setRowVisible(self.pan_hint, balance is not None)
        self.pan.setValue(balance or 0)
        self.status.setText('')
        self.status.hide()
        self.select_channel()

    def select_channel(self):
        d = self.current()
        i = self.channel.currentIndex()
        valid = 0 <= i < len(d.get('channels', []))
        level = d['channels'][i]['percent'] if valid else 0
        self.level.setRange(0, max(100, level))
        self.level.setValue(level)
        self.level.setEnabled(valid)
        self.test.setVisible(bool(d.get('output')))
        self.test.setEnabled(valid and bool(d.get('output')) and not d.get('muted') and level > 0)
        self.buttons()

    def buttons(self):
        d = self.current()
        i = self.channel.currentIndex()
        self.level_apply.setEnabled(0 <= i < len(d.get('channels', [])) and self.level.value() <= 100
                                    and self.level.value() != d['channels'][i]['percent'])
        self.pan_apply.setEnabled(d.get('balance') is not None and self.pan.value() != d['balance'])

    def change(self, action, param='', value=0):
        d = self.current()
        if not d or self.writing:
            return
        self.writing = True
        self.controls.setEnabled(False)
        self.status.setText(tr('Testton wird abgespielt …') if action == 'test' else tr('Audioeinstellung wird übernommen …'))
        self.status.show()
        def done(reply):
            if 'devices' in reply:
                self.render(reply, tr('Testton abgespielt.') if action == 'test' else tr('Audioeinstellung übernommen.'))
            else:
                message = {'changed': tr('Das Audiogerät hat sich geändert. Prüfe die aktuelle Auswahl.'),
                           'silent': tr('Dieser Kanal ist stumm.'),
                           'busy': tr('Eine Audioeinstellung wird bereits geändert.')}.get(
                               reply.get('error'), tr('Der Audioserver hat die Änderung nicht bestätigt.'))
                self.worker.run(['--list'], lambda state: self.render(state, message))
        self.worker.run([d['key'], d['stamp'], action, param, str(value)], done)
