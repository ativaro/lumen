"""Bluetooth settings. Each scan and pairing owns its BlueZ connection."""
import json
from PySide6.QtCore import Qt, QProcess, QTimer, QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHeaderView,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)

from desktop_design import FlowRow
from lumen_i18n import tr, worker_process
from lumen_launch import executable
from settings_process import SettingsProcess
from settings_network_profiles import ProfileCells


def error_text(reason):
    return {'busy': tr('Eine andere Bluetooth-Aktion läuft bereits.'),
            'off': tr('Schalte den Bluetooth-Adapter zuerst ein.'),
            'declined': tr('Kopplung abgelehnt.'),
            'cancelled': tr('Kopplung abgebrochen.'),
            'denied': tr('Der Bluetooth-Dienst hat den Zugriff verweigert.'),
            'timeout': tr('Das Gerät hat nicht rechtzeitig geantwortet.'),
            'changed': tr('Das Gerät hat sich geändert. Prüfe deine Auswahl.'),
            'unavailable': tr('Bluetooth-Dienst nicht erreichbar.')}.get(reason, tr('Bluetooth-Aktion fehlgeschlagen. Prüfe den Zustand des Geräts.'))


def plain_label():
    widget = QLabel()
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.PlainText)
    return widget


class Bluetooth(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.reader = SettingsProcess(self, 'lumen-bluetooth')
        self.state = {}
        self.action = self.scan = self.dialog = None
        self.found = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.adapter = QComboBox()
        self.adapter.setAccessibleName(tr('Bluetooth-Adapter'))
        self.adapter.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.power = QPushButton()
        self.power.clicked.connect(lambda: self.start('off' if self.adapter_data().get('powered') else 'on'))
        row = QHBoxLayout()
        row.addWidget(self.adapter, 1)
        row.addWidget(self.power)
        layout.addLayout(row)
        self.list = QTreeWidget()
        self.list.setAccessibleName(tr('Bluetooth-Geräte'))
        self.list.setRootIsDecorated(False)
        self.list.setItemDelegate(ProfileCells(self.list))
        self.list.setUniformRowHeights(True)
        self.list.setHeaderLabels([tr('Gerät'), tr('Adresse'), tr('Status')])
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2):
            self.list.header().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        layout.addWidget(self.list, 1)
        self.search = QPushButton(tr('Geräte suchen'))
        self.search.clicked.connect(self.search_clicked)
        self.use = QPushButton()
        self.use.clicked.connect(self.use_clicked)
        self.forget = QPushButton(tr('Kopplung entfernen …'))
        self.forget.clicked.connect(self.confirm_forget)
        self.cancel = QPushButton(tr('Kopplung abbrechen'))
        self.cancel.clicked.connect(self.cancel_pair)
        actions = FlowRow()
        layout.addLayout(actions)
        for widget in (self.search, self.use, self.cancel, self.forget):
            actions.addWidget(widget)
        for widget in (self.power, self.search, self.use, self.forget, self.cancel):
            widget.setAutoDefault(False)
        self.status = plain_label()
        layout.addWidget(self.status)
        self.adapter.currentIndexChanged.connect(self.switch_adapter)
        self.list.itemSelectionChanged.connect(self.buttons)
        self.timer = QTimer(self, interval=4000)
        self.timer.timeout.connect(self.refresh)
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.reader.cancel()
        self.stop_scan()
        self.cancel_pair()
        self.dismiss()
        super().hideEvent(event)

    def adapter_data(self):
        return self.adapter.currentData() or {}

    def selected(self):
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def switch_adapter(self):
        self.stop_scan()
        self.found = False
        self.status.clear()
        self.rows()

    def refresh(self):
        if self.reader.job is None:
            self.reader.run(['--list'], self.render)

    def render(self, state):
        changed = state != self.state
        self.state = state
        if changed:
            prev = self.adapter_data().get('path')
            self.adapter.blockSignals(True)
            self.adapter.clear()
            adapters = state.get('adapters', [])
            for i, row in enumerate(adapters):
                self.adapter.addItem(row['name'] if len(adapters) == 1 else f"{row['name']} · {row['address']}", row)
                if row['path'] == prev:
                    self.adapter.setCurrentIndex(i)
            self.adapter.blockSignals(False)
            self.rows()
        if not self.adapter_data():
            self.status.setText(tr('Kein Bluetooth-Adapter verfügbar.') if 'adapters' in state
                                else error_text(state.get('error', 'unavailable')))
        elif changed and not self.action and not self.scan:
            if self.status.text() in (error_text('unavailable'),tr('Kein Bluetooth-Adapter verfügbar.')):
                self.status.clear()
        self.buttons()

    def rows(self):
        old = self.selected().get('path')
        self.list.clear()
        adapter = self.adapter_data().get('path')
        devices = sorted(self.state.get('devices', []), key=lambda d: (not d['paired'], d['name'].casefold(), d['address']))
        for d in devices:
            if d['adapter'] != adapter or not (self.found or d['paired'] or d['connected']):
                continue
            state = tr('Blockiert') if d['blocked'] else tr('Verbunden') if d['connected'] else tr('Gekoppelt') if d['paired'] else tr('In der Nähe')
            item = QTreeWidgetItem([d['name'], d['address'], state])
            item.setData(0, Qt.UserRole, d)
            item.setToolTip(0, d['name'])
            self.list.addTopLevelItem(item)
            if d['path'] == old:
                self.list.setCurrentItem(item)
        self.buttons()

    def buttons(self):
        a = self.adapter_data()
        d = self.selected()
        idle = self.action is None and self.dialog is None
        powered = a.get('powered', False)
        self.adapter.setEnabled(bool(a) and idle and not self.scan)
        self.power.setEnabled(bool(a) and idle and not self.scan)
        self.power.setText(tr('Ausschalten') if powered else tr('Einschalten'))
        self.list.setEnabled(idle)
        self.search.setEnabled(powered and idle)
        self.search.setText(tr('Suche beenden') if self.scan else tr('Geräte suchen'))
        self.use.setEnabled(bool(d) and powered and idle and not d.get('blocked'))
        self.use.setText(tr('Trennen') if d.get('connected') else tr('Verbinden') if d.get('paired') else tr('Koppeln'))
        self.forget.setEnabled(idle and d.get('paired', False))
        pairing = bool(self.action and self.action.property('operation') == 'pair')
        self.use.setVisible(not pairing)
        self.cancel.setVisible(pairing)

    def search_clicked(self):
        if self.scan:
            self.stop_scan()
        else:
            self.start('scan')

    def stop_scan(self):
        if self.scan:
            self.scan.write(b'{"cancel":true}\n')

    def use_clicked(self):
        d = self.selected()
        if d:
            self.start('disconnect' if d['connected'] else 'connect' if d['paired'] else 'pair', d)

    def cancel_pair(self):
        if self.action and self.action.property('operation') == 'pair':
            self.action.write(b'{"cancel":true}\n')

    def dismiss(self):
        if self.dialog:
            dialog, self.dialog = self.dialog, None
            dialog.reject()

    def confirm_forget(self):
        d = self.selected()
        if not d or self.dialog:
            return
        args = self.args('forget', d)
        box = QMessageBox(self)
        box.setWindowTitle(tr('Kopplung entfernen'))
        box.setTextFormat(Qt.PlainText)
        box.setText(tr('Kopplung mit {0} ({1}) entfernen? Zum erneuten Verbinden musst du das Gerät wieder koppeln.', d['name'], d['address']))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        self.dialog = box
        self.buttons()
        def done(_):
            confirmed = self.dialog is box and box.standardButton(box.clickedButton()) == QMessageBox.Yes
            self.dialog = None
            box.deleteLater()
            self.buttons()
            if confirmed and self.isVisible():
                self.launch('forget', args, d)
        box.finished.connect(done)
        box.open()

    def args(self, op, device=None):
        a = self.adapter_data()
        return [op, self.state['owner'], a['path'], a['address'], *([device['path'],device['address']] if device else [])]

    def start(self, op, device=None):
        if self.action or self.dialog or not self.adapter_data():
            return
        self.launch(op, self.args(op, device), device or {})

    def launch(self, op, args, device):
        try:
            binary = executable('lumen-bluetooth')
        except FileNotFoundError:
            self.status.setText(error_text('unavailable'))
            return
        job = worker_process(self)
        job.setProperty('operation', op)
        if op == 'scan':
            self.scan = job
            self.timer.setInterval(1200)
        else:
            self.action = job
        self.status.setText(tr('Geräte werden gesucht …') if op == 'scan' else tr('Bluetooth-Aktion läuft …'))
        self.buttons()
        result = {}
        def read():
            while job.canReadLine():
                try:
                    msg = json.loads(bytes(job.readLine()))
                except ValueError:
                    continue
                if msg.get('event') == 'searching':
                    self.found = True
                    self.rows()
                    self.refresh()
                elif msg.get('event') == 'prompt' and self.action is job and self.isVisible():
                    self.prompt(job, device, msg)
                elif msg.get('event') == 'clear' and self.action is job:
                    self.dismiss()
                    self.status.setText(tr('Kopplung läuft …'))
                elif 'event' not in msg:
                    result.update(msg)
        def done(*_):
            if job not in (self.action, self.scan):
                return
            read()
            if op == 'scan':
                self.scan = None
                self.timer.setInterval(4000)
            else:
                self.action = None
                self.dismiss()
            self.reader.cancel()
            self.render(result if 'adapters' in result else self.state)
            if self.action is None:
                self.status.setText(error_text(result.get('error')) if 'adapters' not in result else
                                    {'scan':tr('Suche beendet.'),'pair':tr('Gerät gekoppelt.'),'forget':tr('Kopplung entfernt.'),
                                     'connect':tr('Gerät verbunden.'),'disconnect':tr('Verbindung getrennt.')}.get(op,tr('Änderung übernommen.')))
            self.buttons()
            if self.isVisible():
                self.refresh()
            job.deleteLater()
        job.readyReadStandardOutput.connect(read)
        job.finished.connect(done)
        job.errorOccurred.connect(lambda error: done() if error == QProcess.FailedToStart else None)
        job.start(binary, args)

    def prompt(self, job, device, msg):
        kind = msg['kind']
        identity = f"{device['name']} ({device['address']})"
        if kind == 'display':
            self.status.setText(tr('Gib {0} auf {1} ein.', msg['value'], identity))
            return
        self.dismiss()
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Gerät koppeln'))
        layout = QFormLayout(dialog)
        question = plain_label()
        if kind == 'compare':
            question.setText(tr('Zeigen beide Geräte den Code {0} an?', f"{msg['value']:06d}"))
        elif kind == 'allow':
            question.setText(tr('Kopplung mit diesem Gerät zulassen?'))
        else:
            question.setText(tr('Gib den auf dem Gerät angezeigten Kopplungscode ein.'))
        name = plain_label()
        name.setText(identity)
        layout.addRow(name)
        layout.addRow(question)
        field = QLineEdit()
        if kind in ('pin','passkey'):
            field.setEchoMode(QLineEdit.Password)
            field.setMaxLength(6 if kind == 'passkey' else 16)
            if kind == 'passkey':
                field.setValidator(QRegularExpressionValidator(QRegularExpression('[0-9]{1,6}'), field))
            layout.addRow(tr('Code'), field)
        else:
            field.setParent(dialog)
            field.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        layout.addRow(buttons)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText(tr('Bestätigen'))
        ok.setDefault(False)
        buttons.button(QDialogButtonBox.Cancel).setDefault(True)
        if kind in ('pin','passkey'):
            ok.setEnabled(False)
            field.textChanged.connect(lambda s: ok.setEnabled(bool(s) and field.hasAcceptableInput()))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        self.dialog = dialog
        def done(result):
            if self.dialog is dialog:
                self.dialog = None
                if self.action is job:
                    job.write((json.dumps({'request':msg['request'],'accept':result == QDialog.Accepted,
                                           'value':field.text()})+'\n').encode())
            field.clear()
            dialog.deleteLater()
        dialog.finished.connect(done)
        dialog.open()
        (field if kind in ('pin','passkey') else buttons.button(QDialogButtonBox.Cancel)).setFocus()
