"""Choose and hear the sound of one application event in Lumen Settings."""
from pathlib import Path

from lumen_file_picker import choose_local_path
from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


class EventSounds(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-notice-settings')
        self.player = SettingsProcess(self, 'lumen-notice-settings')
        self.busy = self.playing = self.writing = False
        self.system_enabled = True
        self.preferred = ''
        self.service = QComboBox()
        self.service.setPlaceholderText(tr('App oder Dienst auswählen …'))
        self.event = QComboBox()
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        for label, box in ((tr('App oder Dienst'), self.service), (tr('Ereignis'), self.event)):
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setAccessibleName(label)
            form.addRow(label, box)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        self.enabled = QCheckBox(tr('Ton bei diesem Ereignis abspielen'))
        layout.addWidget(self.enabled)
        self.name = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.name)
        self.listen = QPushButton(tr('Anhören'))
        self.choose = QPushButton(tr('Tondatei wählen …'))
        self.reset = QPushButton(tr('Vorgabe wiederherstellen'))
        buttons = QHBoxLayout()
        for b in (self.listen, self.choose):
            buttons.addWidget(b)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addWidget(self.reset, alignment=Qt.AlignLeft)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        self.reload = QPushButton(tr('Neu laden'))
        layout.addWidget(self.reload, alignment=Qt.AlignLeft)
        layout.addStretch()
        for b in (self.listen, self.choose, self.reset, self.reload):
            b.setAutoDefault(False)
        self.service.currentIndexChanged.connect(self.populate_events)
        self.event.currentIndexChanged.connect(self.selected)
        self.enabled.clicked.connect(self.toggle)
        self.listen.clicked.connect(self.preview)
        self.choose.clicked.connect(self.choose_sound)
        self.reset.clicked.connect(lambda: self.change('--reset-event'))
        self.reload.clicked.connect(lambda: self.load())
        self.selected()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy:
            self.load()

    def hideEvent(self, event):
        self.stop_preview()
        super().hideEvent(event)

    def stop_preview(self):
        self.player.cancel()
        self.playing = False

    def current(self):
        return self.event.currentData() or {}

    def populate_events(self, index=None, event_id=''):
        events = (self.service.currentData() or {}).get('events', [])
        self.event.blockSignals(True)
        self.event.clear()
        for row in sorted(events, key=lambda r: (r['name'].casefold(), r['id'])):
            self.event.addItem(row['name'], row)
            if row['id'] == event_id:
                self.event.setCurrentIndex(self.event.count() - 1)
        self.event.blockSignals(False)
        self.selected()

    def selected(self):
        self.stop_preview()
        self.refresh()

    def refresh(self, message=''):
        row = self.current()
        ready = bool(row) and not self.busy
        self.service.setEnabled(bool(self.service.count()) and not self.busy)
        self.event.setEnabled(ready)
        self.enabled.setChecked(row.get('enabled', False))
        self.enabled.setEnabled(ready and not row.get('actionLocked') and
                                (row.get('enabled') or bool(row.get('sound')) or not row.get('soundLocked')))
        self.choose.setEnabled(ready and not row.get('soundLocked'))
        sound = row.get('sound', '')
        self.name.setText(Path(sound).name if sound else tr('Kein Ton zugewiesen.'))
        self.name.setToolTip(sound)
        self.listen.setText(tr('Anhalten') if self.playing else tr('Anhören'))
        self.listen.setEnabled(ready and bool(sound))
        self.reset.setEnabled(ready and row.get('canReset', False))
        self.reload.setEnabled(not self.busy)
        hints = [message] if message else []
        if not self.system_enabled:
            hints.append(tr('Ereignistöne sind systemweit ausgeschaltet.'))
        if row.get('actionLocked') or row.get('soundLocked'):
            hints.append(tr('Gesperrte Vorgaben werden vom System verwaltet.'))
        self.status.setText('\n'.join(hints))

    def load(self, message=''):
        previous = (self.service.currentData() or {}).get('id')
        event_id = self.current().get('id', '')
        self.stop_preview()
        self.busy = True
        self.refresh(tr('Ereignisse werden geladen …'))
        def loaded(reply):
            requested, self.preferred = self.preferred, ''
            service_id = requested or previous
            self.busy = False
            self.system_enabled = reply.get('soundsEnabled', True)
            self.service.blockSignals(True)
            self.service.clear()
            services = sorted(reply.get('services', []), key=lambda r: (r['name'].casefold(), r['id']))
            index = -1 if service_id else 0
            for row in services:
                self.service.addItem(row['name'], row)
                if service_id == row['id'] or (index < 0 and service_id and
                        service_id.removesuffix('.desktop') == row['desktop'].removesuffix('.desktop')):
                    index = self.service.count() - 1
            self.service.setCurrentIndex(index)
            self.service.blockSignals(False)
            self.populate_events(event_id='' if requested else event_id)
            if 'services' not in reply:
                self.refresh(tr('Ereignisse konnten nicht geladen werden.'))
            elif not services:
                self.refresh(tr('Keine Anwendungen mit konfigurierbaren Ereignissen gefunden.'))
            elif index < 0:
                self.refresh(tr('Für diesen Absender sind keine einzelnen Ereignisse hinterlegt. Wähle eine andere App.'))
            else:
                self.refresh(message)
        self.worker.run(['--events'], loaded)

    def args(self):
        row = self.current()
        return [self.service.currentData()['id'], row['id'], row['token']]

    def change(self, operation, *values):
        if self.busy or not self.current():
            return
        self.stop_preview()
        self.busy = self.writing = True
        self.refresh(tr('Wird gespeichert …'))
        def saved(reply):
            self.writing = False
            if reply.get('saved'):
                message = tr('Gespeichert.')
            else:
                message = tr({
                    'changed': 'Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.',
                    'missing': 'Wähle eine lesbare WAV- oder Ogg-Vorbis-Datei.',
                    'locked': 'Gesperrte Vorgaben werden vom System verwaltet.',
                    'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                }.get(reply.get('error'), 'Die Vorgabe konnte nicht gespeichert werden.'))
            self.load(message)
        self.worker.run([operation, *self.args(), *values], saved)

    def toggle(self, checked):
        sound = self.current()['sound']
        if checked and not sound:
            self.refresh()
            self.choose_sound(enable=True)
        else:
            self.change('--set-event', '1' if checked else '0', sound)

    def choose_sound(self, checked=False, *, enable=False):
        root = QStandardPaths.locate(QStandardPaths.GenericDataLocation, 'sounds', QStandardPaths.LocateDirectory)
        current = self.current()['sound']
        directory = str(Path(current).parent) if Path(current).is_absolute() else root
        path = choose_local_path(self, tr('Tondatei wählen'), directory,
                                 tr('Audiodateien (*.wav *.ogg *.oga *.WAV *.OGG *.OGA)'))
        if path:
            self.change('--set-event', '1' if enable or self.current()['enabled'] else '0', path)

    def preview(self):
        if self.playing:
            self.selected()
            return
        self.playing = True
        self.refresh()
        def finished(reply):
            self.playing = False
            self.refresh('' if reply.get('played') else tr('Der Ton konnte nicht abgespielt werden.'))
        self.player.run(['--preview-event', *self.args(), self.current()['sound']], finished)
