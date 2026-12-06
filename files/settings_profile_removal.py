"""Confirm removal of one saved NetworkManager profile."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QSizePolicy, QVBoxLayout

from desktop_design import PAGE_MARGIN
from lumen_i18n import tr
from settings_network_profiles import kind_label, message, profile_kind
from settings_process import SettingsProcess


def removal_error(reply):
    reasons = {
        'active': 'Das Profil wird gerade verwendet.',
        'in-use': 'Ein anderes Netzwerkprofil verwendet dieses Profil.',
        'protected': 'Nur ein Profil, das allein deinem Benutzerkonto gehört, kann hier entfernt werden.',
        'unsupported': 'Dieses Profil kann hier nicht sicher entfernt werden.',
        'denied': 'Du hast keine Berechtigung, dieses Profil zu entfernen.',
    }
    code = reply.get('error')
    return tr(reasons[code]) if code in reasons else message(reply)


class ProfileRemoval(QDialog):
    def __init__(self, profile, duplicate, parent):
        super().__init__(parent)
        self.identity = (profile['id'], profile['name'], profile_kind(profile['type']))
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.revision = None
        self.writing = False
        self.outcome = ''
        self.notice = ''
        self.setWindowTitle(tr('Profil entfernen'))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        self.summary = QLabel(tr('{0} · „{1}“', kind_label(profile['type']), profile['name']),
                              textFormat=Qt.PlainText, wordWrap=True)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.summary)
        if duplicate:
            identity = QLabel(tr('Profil-ID: {0}', profile['id']), textFormat=Qt.PlainText, wordWrap=True)
            identity.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            layout.addWidget(identity)
        self.status = QLabel(tr('Das Profil wird geprüft …'), textFormat=Qt.PlainText, wordWrap=True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.remove_button = buttons.addButton(tr('Entfernen'), QDialogButtonBox.DestructiveRole)
        self.remove_button.setAutoDefault(False)
        self.remove_button.setEnabled(False)
        self.cancel_button = buttons.button(QDialogButtonBox.Cancel)
        self.cancel_button.setText(tr('Abbrechen'))
        self.cancel_button.setDefault(True)
        self.remove_button.clicked.connect(self.submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.cancel_button.setFocus()
        self.resize(min(440, max(280, parent.width())), self.sizeHint().height())
        self.worker.run(['--prepare-removal', self.identity[0]], self.prepared)

    def set_status(self, text):
        self.status.setText(text)
        self.remove_button.setAccessibleDescription(text)
        self.fit_height()

    def fit_height(self):
        height = self.layout().totalHeightForWidth(self.width())
        if height > 0:
            self.setMinimumHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_height()

    def prepared(self, reply):
        row = reply.get('profile')
        revision = reply.get('revision')
        if 'error' in reply:
            self.notice = removal_error(reply)
        elif (not isinstance(row, dict) or not isinstance(revision, dict) or not revision
              or not all(isinstance(row.get(k), str) for k in ('id', 'name', 'type'))):
            self.notice = tr('Das Profil konnte nicht geprüft werden.')
        elif (row['id'], row['name'], profile_kind(row['type'])) != self.identity:
            self.notice = message({'error': 'changed'})
        else:
            self.revision = revision
            self.set_status(tr('Lumen entfernt dieses gespeicherte Netzwerkprofil. Um es später zu nutzen, musst du es erneut einrichten.'))
            self.remove_button.setEnabled(True)
            return
        self.set_status(self.notice)
        self.cancel_button.setText(tr('Schließen'))

    def reject(self):
        if not self.writing:
            self.worker.cancel()
            super().reject()

    def submit(self):
        if not self.revision or self.writing:
            return
        self.writing = True
        self.remove_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.set_status(tr('Das Profil wird entfernt …'))
        self.worker.run(['--remove', self.identity[0]], self.completed,
                        payload={'revision': self.revision}, timeout_ms=60000)

    def completed(self, reply):
        self.writing = False
        self.revision = None
        if reply.get('id') == self.identity[0] and 'error' not in reply:
            if reply.get('removed') is True and not reply.get('pending'):
                self.outcome = 'removed'
                self.accept()
                return
            if reply.get('pending') is True and not reply.get('removed'):
                self.outcome = 'pending'
                self.notice = tr('Die Entfernung ist vorgemerkt. Das Profil bleibt bis zum Trennen der Verbindung aktiv.')
                self.accept()
                return
        self.outcome = 'unconfirmed'
        self.notice = (tr('Die Entfernung wurde nicht bestätigt. Prüfe den aktuellen Profilstatus.')
                       if reply.get('error') in (None, 'unknown', 'timeout', 'unavailable') else removal_error(reply))
        self.reject()
