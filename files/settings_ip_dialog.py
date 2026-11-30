"""Common asynchronous save flow for IP and DNS fields of a single profile."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout
from lumen_i18n import tr
from settings_process import SettingsProcess


class IpProfileDialog(QDialog):
    def __init__(self, profile, parent):
        super().__init__(parent)
        self.profile_id = profile['id']
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.before = None
        self.writing = False
        self.body = QVBoxLayout(self)

    def load_fields(self, operation, loading, controls):
        self.operation = operation
        self.controls = controls
        self.status = QLabel(loading, wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        self.body.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = self.buttons.button(QDialogButtonBox.Save)
        self.save_button.setText(tr('Speichern'))
        self.save_button.setEnabled(False)
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.save)
        self.body.addWidget(self.buttons)
        self.worker.run(['--' + operation, self.profile_id], self.loaded)

    def validate(self):
        changed = self.before and any(value != self.before[key] for key, value in self.selection().items())
        self.save_button.setEnabled(bool(changed) and not self.writing)

    def payload(self):
        return {'before': self.before, 'families': self.selection()}

    def reject(self):
        if not self.writing:
            super().reject()

    def save(self):
        if not self.save_button.isEnabled():
            return
        self.writing = True
        self.buttons.setEnabled(False)
        for widget in self.controls:
            widget.setEnabled(False)
        self.status.setText(tr('Wird gespeichert …'))

        def done(reply):
            self.writing = False
            if reply.get('saved'):
                self.accept()
                return
            self.status.setText(self.error(reply))
            self.buttons.setEnabled(True)
            if reply.get('error') in ('changed', 'readonly', 'missing'):
                self.before = None
            for widget in self.controls:
                widget.setEnabled(bool(self.before))
            self.validate()

        self.worker.run(['--save-' + self.operation, self.profile_id], done,
                        payload=self.payload())
