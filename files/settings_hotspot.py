"""Create and edit saved Wi-Fi access points in Lumen Settings."""
from collections import Counter
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_network_profiles import message
from settings_process import SettingsProcess


class HotspotSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.state = None
        self.available = self.busy = self.visited = self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.profile = QComboBox()
        self.ssid = QLineEdit()
        self.security = QComboBox()
        for label, key in [('WPA Personal', 'wpa-psk'), ('WPA3 Personal', 'sae'), (tr('Offenes Netzwerk'), 'open')]:
            self.security.addItem(label, key)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setMaxLength(64)
        self.password.setInputMethodHints(Qt.ImhHiddenText | Qt.ImhSensitiveData | Qt.ImhNoPredictiveText)
        form.addRow(tr('Hotspot-Profil'), self.profile)
        form.addRow(tr('Netzwerkname (SSID)'), self.ssid)
        form.addRow(tr('Sicherheit'), self.security)
        form.addRow(tr('WLAN-Passwort'), self.password)
        self.form = form
        layout.addLayout(form)
        self.hint = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.hint)
        actions = QHBoxLayout()
        self.save = QPushButton(tr('Hotspot speichern'))
        self.save.setObjectName('primary')
        self.reload = QPushButton(tr('Aktualisieren'))
        self.save.clicked.connect(self.submit)
        self.reload.clicked.connect(lambda: self.load(self.current_id()))
        actions.addWidget(self.save)
        actions.addWidget(self.reload)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.profile.currentIndexChanged.connect(self.select)
        self.security.currentIndexChanged.connect(self.validate)
        self.ssid.textChanged.connect(self.validate)
        self.password.textChanged.connect(self.validate)
        self.validate()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.visited:
            self.load()

    def current_id(self):
        return (self.profile.currentData() or {}).get('id', '')

    def load(self, selected='', notice=''):
        self.visited = self.busy = True
        self.validate()
        def loaded(reply):
            self.available = 'profiles' in reply
            self.profile.blockSignals(True)
            self.profile.clear()
            self.profile.addItem(tr('Neuer Hotspot'), {})
            index = 0
            profiles = reply.get('profiles', [])
            names = Counter(p['name'] for p in profiles)
            for row in sorted(profiles, key=lambda item: (item['name'].casefold(), item['id'])):
                label = row['name'] if names[row['name']] == 1 else f"{row['name']} · {row['id']}"
                caption = tr('{0} · Aktiv', label) if row['active'] else label
                self.profile.addItem(caption, row)
                if row['id'] == selected:
                    index = self.profile.count() - 1
            self.profile.setCurrentIndex(index)
            self.profile.blockSignals(False)
            self.select(notice=notice if self.available else message(reply))
        self.worker.run(['--hotspots'], loaded)

    def select(self, *_args, notice=''):
        self.busy = True
        self.state = None
        self.new_id = str(uuid4())
        self.ssid.clear()
        self.password.clear()
        self.security.setCurrentIndex(0)
        self.status.setText(notice)
        profile = self.profile.currentData() or {}
        if not profile or profile.get('readonly'):
            self.busy = False
            self.state = None if profile else {}
            if profile:
                self.status.setText(message({'error': 'readonly'}))
            self.validate()
            return
        self.validate()
        def loaded(reply):
            self.state = reply.get('state')
            if self.state is None:
                self.status.setText(message(reply))
            else:
                self.ssid.setText(self.state['ssid'])
                self.security.setCurrentIndex(self.security.findData(self.state['security']))
                if self.security.currentIndex() < 0:
                    self.status.setText(tr('Für diesen WLAN-Schutz verwende die weiteren Netzwerkeinstellungen.'))
            self.busy = False
            self.validate()
        self.worker.run(['--hotspot', profile['id']], loaded)

    def validate(self):
        profile = self.profile.currentData() or {}
        previous = self.state or {}
        security = self.security.currentData()
        enabled = self.available and not self.busy and self.state is not None and self.security.currentIndex() >= 0
        self.profile.setEnabled(self.available and not self.busy)
        self.reload.setEnabled(not self.busy)
        self.ssid.setEnabled(enabled)
        self.security.setEnabled(enabled)
        secured = security != 'open'
        self.form.setRowVisible(self.password, secured)
        self.password.setEnabled(enabled and secured)
        password = self.password.text() if secured else ''
        required = secured and previous.get('security') != security
        self.password.setPlaceholderText(tr('8–63 Zeichen') if required else tr('Leer lassen, um das Passwort zu behalten'))
        valid_pass = (not required and not password or 8 <= len(password) <= 63 and all(' ' <= c <= '~' for c in password)
                      or security == 'wpa-psk' and len(password) == 64 and all(c in '0123456789abcdefABCDEF' for c in password))
        name = self.ssid.text()
        valid_name = bool(name.strip()) and len(name.encode()) <= 32 and name.isprintable()
        dirty = name != previous.get('ssid') or security != previous.get('security') or bool(password)
        self.save.setEnabled(bool(enabled and valid_name and valid_pass and dirty))
        if not secured:
            hint = tr('Ein offener Hotspot ist für Personen in Funkreichweite ohne Passwort zugänglich.')
        elif name and not valid_name:
            hint = message({'error': 'ssid'})
        elif password and not valid_pass:
            hint = tr('Verwende 8–63 druckbare ASCII-Zeichen oder bei WPA Personal 64 Hexadezimalzeichen.')
        elif profile.get('active'):
            hint = tr('Der Hotspot ist aktiv. Änderungen gelten beim nächsten Start des Profils.')
        else:
            hint = tr('Starte den gespeicherten Hotspot im Netzwerkmenü, wenn du deine Verbindung teilen möchtest.')
        self.hint.setText(hint)

    def submit(self):
        if not self.save.isEnabled():
            return
        profile_id = self.current_id()
        security = self.security.currentData()
        previous = self.state or {}
        confirm = security == 'open' and previous.get('security') != 'open'
        if confirm and QMessageBox.question(self, tr('Offenen Hotspot speichern?'),
                tr('Personen in Funkreichweite können sich ohne Passwort verbinden, sobald du den Hotspot einschaltest.'),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self.busy = self.writing = True
        self.validate()
        target = profile_id or self.new_id
        request = {'ssid': self.ssid.text(), 'security': security, 'confirmOpen': confirm,
                   'password': self.password.text() if security != 'open' else ''}
        if profile_id:
            request['revision'] = previous['revision']
        self.status.setText(tr('Wird gespeichert …'))
        def saved(reply):
            self.writing = False
            if reply.get('saved') == target or reply.get('created') == target:
                self.password.clear()
                self.load(target, tr('Hotspot-Profil gespeichert.'))
            else:
                self.busy = False
                if reply.get('error') in ('changed', 'missing', 'readonly'):
                    self.state = None
                self.status.setText(message(reply))
                self.validate()
        self.worker.run(['--save-hotspot' if profile_id else '--create-hotspot', target], saved, payload=request)
