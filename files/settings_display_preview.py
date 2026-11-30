"""A display preview stays provisional until its independent guard acknowledges the choice."""
import json
import os
from pathlib import Path
import uuid

from PySide6.QtCore import QElapsedTimer, QProcess, Qt, QTimer
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QVBoxLayout, QWidget)

from desktop_design import PAGE_MARGIN
from lumen_i18n import tr
from lumen_launch import executable


class GuardedDisplayDialog(QDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.message = ''
        self.phase = 'edit'
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self.connected)
        self.socket = None
        self.countdown = QTimer(self, interval=200)
        self.countdown.timeout.connect(self.tick)
        self.elapsed = QElapsedTimer()
        self.startup = QTimer(self, singleShot=True, interval=5000)
        self.startup.timeout.connect(self.lost)
        layout = QVBoxLayout(self)
        self.controls = QWidget()
        layout.addWidget(self.controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox()
        self.apply = self.buttons.addButton(tr('Ausprobieren'), QDialogButtonBox.AcceptRole)
        self.cancel = self.buttons.addButton(tr('Abbrechen'), QDialogButtonBox.RejectRole)
        self.apply.setAutoDefault(False)
        self.cancel.setAutoDefault(False)
        self.apply.clicked.connect(self.submit)
        self.cancel.clicked.connect(self.reject)
        layout.addWidget(self.buttons)
        self.apply.setEnabled(False)

    def fit_to_parent(self):
        self.resize(max(self.sizeHint().width(), self.parentWidget().width() // 2), self.sizeHint().height())

    def submit(self):
        if self.phase == 'preview':
            self.choose(b'K')
            return
        if self.phase != 'edit' or not self.apply.isEnabled():
            return
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        if not runtime:
            self.lost()
            return
        path = str(Path(runtime) / ('lumen-display-' + str(uuid.uuid4())))
        if not self.server.listen(path):
            self.lost()
            return
        args = self.command(path)
        try:
            started, _ = QProcess.startDetached(executable('lumen-displays'), args)
        except OSError:
            started = False
        if not started:
            self.lost()
            return
        self.phase = 'starting'
        self.apply.setEnabled(False)
        self.controls.setEnabled(False)
        self.status.setText(tr('Anzeige wird vorbereitet …'))
        self.startup.start()

    def connected(self):
        self.socket = self.server.nextPendingConnection()
        self.server.close()
        self.startup.stop()
        self.socket.readyRead.connect(self.receive)
        self.socket.disconnected.connect(self.disconnected)
        self.socket.write(b'P')
        self.socket.flush()

    def receive(self):
        while self.phase != 'done' and self.socket.canReadLine():
            try:
                reply = json.loads(bytes(self.socket.readLine()))
            except ValueError:
                self.lost()
                return
            if 'preview' in reply:
                self.phase = 'preview'
                self.seconds = reply['preview']
                self.elapsed.start()
                self.tick()
                self.countdown.start()
                self.apply.setText(tr('So beibehalten'))
                self.apply.setEnabled(True)
                self.cancel.setText(tr('Zurücksetzen'))
                self.cancel.setFocus()
            elif reply.get('result') == 'kept':
                self.finish(tr('Anzeigeeinstellungen übernommen.'), True)
            elif reply.get('result') == 'restored':
                self.finish(tr('Vorherige Anzeigeeinstellungen wiederhergestellt.'))
            else:
                reason = {
                    'changed': tr('Der Bildschirm oder seine Einstellungen haben sich geändert. Prüfe die aktuelle Anzeige.'),
                    'last_output': tr('Mindestens ein Bildschirm muss aktiv bleiben.'),
                    'unsupported': tr('Dieser Bildschirm kann in dieser Sitzung nicht umgeschaltet werden.'),
                    'layout': tr('Verwende für diese Monitoranordnung die erweiterten Anzeigeeinstellungen.'),
                    'busy': tr('Ein anderer Bildschirmwechsel läuft. Bitte versuche es erneut.'),
                    'rollback_failed': tr('Die Rückstellung konnte nicht bestätigt werden. Prüfe die Anzeige in den erweiterten Einstellungen.'),
                    'rejected': tr('Die Anzeige hat die gewählte Einstellung nicht übernommen.'),
                }.get(reply.get('error'), tr('Die Vorschau ist fehlgeschlagen. Prüfe die aktuelle Anzeige.'))
                self.finish(reason)

    def tick(self):
        left = max(0, self.seconds - self.elapsed.elapsed() // 1000)
        if left:
            self.status.setText(tr('Einstellung beibehalten? Rückstellung in {0} s.', left))
        else:
            self.choose(b'R')

    def choose(self, decision):
        if self.phase != 'preview':
            return
        self.phase = 'finishing'
        self.countdown.stop()
        self.apply.setEnabled(False)
        self.cancel.setEnabled(False)
        self.status.setText(tr('Die Anzeige wird geprüft …'))
        self.socket.write(decision)
        self.socket.flush()

    def lost(self):
        self.finish(tr('Die Vorschau ist nicht erreichbar. Prüfe die aktuelle Anzeige.'))

    def disconnected(self):
        self.receive()
        if self.phase != 'done':
            self.lost()

    def finish(self, message, accepted=False):
        self.phase = 'done'
        self.message = message
        self.countdown.stop()
        self.startup.stop()
        self.server.close()
        if self.socket:
            self.socket.abort()
        self.done(QDialog.Accepted if accepted else QDialog.Rejected)

    def reject(self):
        if self.phase == 'preview':
            self.choose(b'R')
        elif self.phase not in ('finishing', 'done'):
            self.finish('')


class DisplayPreview(GuardedDisplayDialog):
    def __init__(self, row, parent):
        super().__init__(tr('Bildschirm anpassen · {0}', row['name']), parent)
        self.layout().setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        self.row = row
        form = QFormLayout(self.controls)
        form.setContentsMargins(0, 0, 0, 0)
        self.modes = QComboBox()
        self.scales = QComboBox()
        current = row['mode']
        options = {}
        for mode in row['modes']:
            timing = (mode['width'], mode['height'], mode['millihz'])
            if timing not in options or mode['id'] == current['id']:
                options[timing] = mode['id']
        for (width, height, millihz), mode_id in sorted(options.items(), reverse=True):
            hz = self.locale().toString(millihz / 1000, 'f', 2).rstrip('0').rstrip(self.locale().decimalPoint())
            self.modes.addItem(f'{width} × {height} · {hz} Hz', mode_id)
        self.modes.setCurrentIndex(self.modes.findData(current['id']))
        scales = {i / 100 for i in range(50, 401, 25)} | {row['scale']}
        for scale in sorted(scales):
            self.scales.addItem(f"{self.locale().toString(100 * scale, 'g', 5)} %", scale)
        self.scales.setCurrentIndex(self.scales.findData(row['scale']))
        self.modes.setEnabled(len(options) > 1 and not row['automaticMode'])
        self.scales.setEnabled(bool(os.environ.get('WAYLAND_DISPLAY')))
        form.addRow(tr('Auflösung und Bildrate'), self.modes)
        form.addRow(tr('Skalierung'), self.scales)
        self.rotations = QComboBox()
        self.rotations.addItem(tr('Ohne Drehung'), 1)
        self.rotations.addItem(tr('90° nach links'), 2)
        self.rotations.addItem(tr('90° nach rechts'), 8)
        self.rotations.addItem(tr('180° gedreht'), 4)
        self.rotations.setAccessibleName(tr('Ausrichtung'))
        self.rotations.setCurrentIndex(self.rotations.findData(row.get('rotation')))
        form.addRow(tr('Ausrichtung'), self.rotations)
        form.setRowVisible(self.rotations, bool(row.get('canRotate')))
        self.rotations.currentIndexChanged.connect(self.validate)
        self.modes.currentIndexChanged.connect(self.validate)
        self.scales.currentIndexChanged.connect(self.validate)
        if row['automaticMode']:
            self.status.setText(tr('Die Auflösung wird vom System automatisch gewählt.'))
        else:
            self.status.setText(tr('Die Vorschau endet nach 15 Sekunden, wenn du sie nicht bestätigst.'))
        self.validate()
        self.fit_to_parent()

    def validate(self):
        self.apply.setEnabled(self.modes.currentData() != self.row['mode']['id']
                              or self.scales.currentData() != self.row['scale']
                              or self.rotation_changed())

    def rotation_changed(self):
        return self.rotations.currentIndex() >= 0 and self.rotations.currentData() != self.row.get('rotation')

    def command(self, path):
        args = ['--preview', path, self.row['key'], self.row['settings'],
                self.modes.currentData(), str(self.scales.currentData())]
        if self.rotation_changed():
            args.append(str(self.rotations.currentData()))
        return args


class DisplayMirror(GuardedDisplayDialog):
    def __init__(self, row, outputs, stamp, parent):
        super().__init__(tr('Bildschirm spiegeln · {0}', row['name']), parent)
        self.row = row
        self.stamp = stamp
        self.layout().setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        form = QFormLayout(self.controls)
        form.setContentsMargins(0, 0, 0, 0)
        self.source = QComboBox()
        self.source.setAccessibleName(tr('Auf {0} anzeigen', row['name']))
        self.source.addItem(tr('Eigener Desktopbereich'), 'none')
        for screen in outputs:
            if screen['key'] != row['key'] and screen.get('canSupplyMirror'):
                self.source.addItem(tr('Wie auf {0}', screen['name']), screen['key'])
        self.source.setCurrentIndex(self.source.findData(row['mirrorOf']))
        form.addRow(tr('Auf {0} anzeigen', row['name']), self.source)
        self.status.setText(tr('Die Vorschau endet nach 15 Sekunden, wenn du sie nicht bestätigst.'))
        self.source.currentIndexChanged.connect(self.selection)
        self.selection()
        self.fit_to_parent()

    def selection(self):
        self.apply.setEnabled(self.source.currentIndex() >= 0 and self.source.currentData() != self.row['mirrorOf'])

    def command(self, path):
        return ['--mirror', path, self.row['key'], self.stamp, self.source.currentData()]
