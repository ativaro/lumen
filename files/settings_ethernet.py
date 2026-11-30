"""Confirm which Ethernet adapter should use a saved profile."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

from desktop_design import PAGE_MARGIN
from lumen_i18n import tr
from settings_network_profiles import message
from settings_process import SettingsProcess


def ethernet_error(reply):
    explanations = {
        'adapter': 'Der Adapter ist nicht mehr für dieses Profil verfügbar.',
        'activation': 'Die Ethernet-Verbindung ist fehlgeschlagen. Prüfe Kabel und Anschluss.',
        'denied': 'Du hast keine Berechtigung, diese Verbindung zu aktivieren.',
        'changed': 'Die Verbindung auf dem Adapter hat sich geändert. Prüfe die Auswahl erneut.',
    }
    code = reply.get('error')
    return tr(explanations[code]) if code in explanations else message(reply)


class EthernetConnection(QDialog):
    def __init__(self, profile, parent):
        super().__init__(parent)
        self.profile_id = profile['id']
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.writing = self.retry = False
        self.attempted = None
        self.setWindowTitle(tr('Ethernet verbinden'))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.addWidget(QLabel(tr('Profil „{0}“', profile['name']), textFormat=Qt.PlainText, wordWrap=True))
        label = QLabel(tr('Ethernet-Adapter'))
        self.adapters = QComboBox()
        self.adapters.setAccessibleName(label.text())
        self.adapters.setPlaceholderText(tr('Adapter auswählen …'))
        self.adapters.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        label.setBuddy(self.adapters)
        layout.addWidget(label)
        layout.addWidget(self.adapters)
        self.status = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.action = buttons.button(QDialogButtonBox.Ok)
        self.action.setAutoDefault(False)
        self.cancel = buttons.button(QDialogButtonBox.Cancel)
        self.cancel.setText(tr('Abbrechen'))
        self.cancel.setDefault(True)
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.adapters.currentIndexChanged.connect(self.selection)
        self.load()

    def reject(self):
        if not self.writing:
            self.worker.cancel()
            super().reject()

    def load(self):
        self.retry = False
        with QSignalBlocker(self.adapters):
            self.adapters.clear()
        self.adapters.setEnabled(False)
        self.action.setText(tr('Verbinden'))
        self.action.setEnabled(False)
        self.show_status(tr('Ethernet-Adapter werden gesucht …'))
        self.worker.run(['--ethernet-devices', self.profile_id], self.loaded)

    def loaded(self, reply):
        if not isinstance(reply.get('devices'), list):
            self.offer_reload(ethernet_error(reply))
            return
        with QSignalBlocker(self.adapters):
            for row in reply['devices']:
                if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in
                                                        ('id', 'name', 'active_id', 'active_name')) or not row['id']:
                    continue
                if row['id'] == self.attempted and row['active_id'] == self.profile_id:
                    self.accept()
                    return
                name = row['name'] or row['id']
                self.adapters.addItem(name if name == row['id'] else f"{name} · {row['id']}", row)
            self.adapters.setCurrentIndex(0 if self.adapters.count() == 1 else -1)
        self.attempted = None
        if not self.adapters.count():
            self.offer_reload(tr('Kein passender Ethernet-Adapter verfügbar.'))
            return
        self.adapters.setEnabled(True)
        self.selection()

    def selection(self):
        row = self.adapters.currentData()
        connected = bool(row and row['active_id'] == self.profile_id)
        self.action.setEnabled(bool(row) and not connected)
        if not row:
            text = ''
        elif connected:
            text = tr('Dieses Profil ist auf {0} bereits verbunden.', row['id'])
        elif row['active_id']:
            text = tr('Beim Verbinden wird „{0}“ auf {1} getrennt.', row['active_name'] or row['active_id'], row['id'])
        else:
            text = tr('Auf {0} ist keine Verbindung aktiv.', row['id'])
        self.show_status(text)

    def show_status(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.action.setAccessibleDescription(text)
        if self.isVisible():
            self.layout().activate()
            self.resize(self.width(), max(self.height(), self.layout().totalHeightForWidth(self.width())))

    def offer_reload(self, text):
        self.retry = True
        self.adapters.setEnabled(False)
        self.action.setText(tr('Aktualisieren'))
        self.action.setEnabled(True)
        self.show_status(text)

    def submit(self):
        if not self.action.isEnabled() or self.writing:
            return
        if self.retry:
            self.load()
            return
        row = self.adapters.currentData()
        self.attempted = row['id']
        self.writing = True
        self.adapters.setEnabled(False)
        self.action.setEnabled(False)
        self.cancel.setEnabled(False)
        self.show_status(tr('Verbindung wird hergestellt …'))
        self.worker.run(['--connect-ethernet', self.profile_id, row['id'], row['active_id']],
                        self.completed, timeout_ms=45000)

    def completed(self, reply):
        self.writing = False
        self.cancel.setEnabled(True)
        if reply.get('connected') == self.profile_id:
            self.accept()
            return
        code = reply.get('error', 'timeout')
        if code not in ('timeout', 'unavailable'):
            self.attempted = None
        text = (tr('Die Verbindung wurde noch nicht bestätigt. Prüfe den aktuellen Adapterstatus.')
                if code == 'timeout' else ethernet_error(reply))
        self.offer_reload(text)
