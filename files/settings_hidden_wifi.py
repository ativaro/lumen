"""Set up a hidden wireless network without collecting credentials in Lumen."""
from unicodedata import category
from uuid import uuid4

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from desktop_design import PAGE_MARGIN, PAGE_SPACING
from lumen_i18n import tr
from settings_network_profiles import message
from settings_process import SettingsProcess


class HiddenWifiDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.profile_id = str(uuid4())
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.ready = self.writing = False
        self.setWindowTitle(tr('Verstecktes WLAN hinzufügen'))
        form = QFormLayout(self)
        form.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        form.setHorizontalSpacing(PAGE_SPACING)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.ssid = QLineEdit()
        form.addRow(tr('Netzwerkname (SSID)'), self.ssid)
        self.security = QComboBox()
        for label, value in [('WPA2 / WPA3 Personal', 'wpa-psk'), ('WPA3 Personal', 'sae'),
                             (tr('Erweitert offen (OWE)'), 'owe'), (tr('Offenes Netzwerk'), 'open')]:
            self.security.addItem(label, value)
        form.addRow(tr('Sicherheit'), self.security)
        self.adapter = QComboBox()
        self.adapter.addItem(tr('Jeder WLAN-Adapter'), '')
        form.addRow(tr('WLAN-Adapter'), self.adapter)
        self.hint = QLabel(tr('Dieses Profil gehört deinem Benutzerkonto. Nach dem Speichern kannst du die Verbindung starten.'))
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        form.addRow(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = self.buttons.button(QDialogButtonBox.Save)
        self.save_button.setText(tr('Profil speichern'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        form.addRow(self.buttons)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.ssid.textChanged.connect(self.validate)
        self.validate()
        self.worker.run(['--wifi-adapters'], self.loaded)
        self.ssid.setFocus()

    def loaded(self, reply):
        self.ready = 'adapters' in reply
        for device in reply.get('adapters', []):
            self.adapter.addItem(device, device)
        self.adapter.setEnabled(self.adapter.count() > 1)
        if not self.ready:
            self.status.setText(message(reply))
            self.status.show()
        self.validate()

    def validate(self):
        value = self.ssid.text()
        valid = (bool(value.strip()) and len(value.encode('utf-8')) <= 32
                 and all(category(c) != 'Cc' for c in value))
        self.save_button.setEnabled(self.ready and valid and not self.writing)
        if self.ready and not self.writing:
            self.status.setVisible(bool(value) and not valid)
            if value and not valid:
                self.status.setText(tr('Der Netzwerkname darf bis zu 32 Byte lang sein und keine Steuerzeichen enthalten.'))

    def save(self):
        if not self.save_button.isEnabled():
            return
        self.writing = True
        self.buttons.setEnabled(False)
        self.ssid.setEnabled(False)
        self.security.setEnabled(False)
        self.adapter.setEnabled(False)
        self.status.setText(tr('Wird gespeichert …'))
        self.status.show()

        def done(reply):
            self.writing = False
            if reply.get('created') == self.profile_id:
                self.accept()
                return
            self.ssid.setEnabled(True)
            self.security.setEnabled(True)
            self.adapter.setEnabled(self.adapter.count() > 1)
            self.buttons.setEnabled(True)
            self.validate()
            self.status.setText(message(reply))
            self.status.show()

        self.worker.run(['--add-hidden', self.profile_id, self.ssid.text(),
                         self.security.currentData(), self.adapter.currentData()], done)

    def reject(self):
        if not self.writing:
            super().reject()
