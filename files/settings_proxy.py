"""Edit the proxy used by applications that follow desktop network settings."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess

MODES = [('direct', 'Direkte Verbindung'), ('manual', 'Manuell einrichten'),
         ('pac', 'Konfigurationsskript (PAC)'), ('discover', 'Automatisch erkennen (WPAD)'),
         ('environment', 'Umgebungsvariablen verwenden')]
PROTOCOLS = [('httpProxy', 'HTTP'), ('httpsProxy', 'HTTPS'), ('ftpProxy', 'FTP'),
             ('socksProxy', 'SOCKS'), ('NoProxyFor', 'Ausnahmen')]
ERRORS = {
    'changed': 'Die Einstellungen wurden inzwischen geändert. Lade den aktuellen Stand.',
    'busy': 'Die Einstellungen werden gerade gespeichert. Versuche es gleich erneut.',
    'locked': 'Diese Einstellung wird zentral verwaltet.',
    'endpoint': 'Gib eine Proxy-Adresse ohne Anmeldedaten ein, etwa proxy.example:8080.',
    'pac': 'Gib eine HTTP-, HTTPS- oder lokale Dateiadresse für das Skript ein.',
    'variable': 'Gib den Namen der Umgebungsvariablen ein, zum Beispiel https_proxy.',
    'exceptions': 'Gib die Ausnahmen als kommagetrennte Liste von Zielen ein.',
    'protected': 'Ersetze zuerst die geschützten Adressen, bevor du zwischen manueller Einrichtung und Umgebungsvariablen wechselst.',
    'preset': 'Die vorhandene zweite Proxy-Konfiguration hat ein unbekanntes Format.',
}


class ProxySettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-proxy')
        self.state = {}
        self.busy = False
        self.fields = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.form = QFormLayout()
        root.addLayout(self.form)
        self.mode = QComboBox()
        for key, title in MODES:
            self.mode.addItem(tr(title), key)
        self.form.addRow(tr('Verbindung'), self.mode)
        for kind in ('manual', 'environment'):
            for key, title in PROTOCOLS:
                editor = QLineEdit()
                editor.setMaxLength(4096)
                self.fields[f'{kind}.{key}'] = editor
                self.form.addRow(tr(title), editor)
                editor.textChanged.connect(self.controls)
        self.copy_http = QPushButton(tr('HTTP-Adresse für alle Protokolle einsetzen'))
        self.copy_http.setAutoDefault(False)
        self.form.insertRow(2, self.copy_http)
        self.copy_http.clicked.connect(self.copy_http_address)
        self.reverse = QCheckBox(tr('Proxy nur für die aufgeführten Ziele verwenden'))
        self.fields['manual.ReversedException'] = self.reverse
        self.form.addRow(self.reverse)
        script = QLineEdit()
        script.setMaxLength(4096)
        self.fields['pac'] = script
        self.form.addRow(tr('Skriptadresse'), script)
        script.textChanged.connect(self.controls)
        self.hint = QLabel(wordWrap=True)
        root.addWidget(self.hint)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.reload = QPushButton(tr('Neu laden'))
        for btn in (self.apply, self.reload):
            btn.setAutoDefault(False)
            actions.addWidget(btn)
        actions.addStretch()
        root.addLayout(actions)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        root.addStretch()
        self.mode.currentIndexChanged.connect(self.controls)
        self.reverse.toggled.connect(self.controls)
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and not self.changes():
            self.load()

    def applicable(self, field):
        return self.mode.currentData() == field.split('.')[0]

    def changes(self):
        values = self.state.get('values', {})
        if not values:
            return {}
        changes = {}
        mode = self.mode.currentData()
        if mode != values['mode']:
            changes['mode'] = mode
        for key, editor in self.fields.items():
            if self.applicable(key):
                if editor is self.reverse:
                    if editor.isChecked() != (values[key] == '1'):
                        changes[key] = '1' if editor.isChecked() else '0'
                elif editor.text() != values[key]:
                    changes[key] = editor.text()
        return changes

    def http_address(self):
        address = self.fields['manual.httpProxy'].text()
        if address and '://' not in address:
            address = 'http://' + address.strip()
        return address

    def copy_http_address(self):
        address = self.http_address()
        for key in ('httpsProxy', 'ftpProxy', 'socksProxy'):
            self.fields['manual.' + key].setText(address)

    def controls(self):
        ready = bool(self.state) and not self.busy
        locked = self.state.get('locked', [])
        self.mode.setEnabled(ready and 'ProxyType' not in locked)
        for key, editor in self.fields.items():
            self.form.setRowVisible(editor, self.applicable(key))
            storage_key = 'Proxy Config Script' if key == 'pac' else key.split('.')[1]
            editor.setEnabled(ready and storage_key not in locked)
        manual = self.mode.currentData() == 'manual'
        self.form.setRowVisible(self.copy_http, manual)
        address = self.http_address()
        targets = ('httpsProxy', 'ftpProxy', 'socksProxy')
        protected = self.state.get('protected', [])
        self.copy_http.setEnabled(ready and bool(address)
                                  and not any(k in locked or 'manual.' + k in protected for k in targets)
                                  and any(self.fields['manual.' + k].text() != address for k in targets))
        self.reload.setEnabled(not self.busy)
        self.apply.setEnabled(ready and bool(self.changes()))
        hint = {
            'manual': 'Trenne Ausnahmen durch Kommas, zum Beispiel localhost,.firma.ch.',
            'environment': 'Trage die Namen der Variablen ein. Ihre Werte liest die jeweilige Anwendung aus ihrer Umgebung.',
            'discover': 'Die Anwendung sucht die Proxy-Konfiguration beim Verbindungsaufbau im Netzwerk.',
            'pac': 'Das Skript bestimmt den Proxy für jede Zieladresse.',
        }.get(self.mode.currentData())
        self.hint.setVisible(bool(hint))
        if hint:
            self.hint.setText(tr(hint))

    def load(self):
        self.busy = True
        self.controls()
        self.worker.run(['--read'], self.receive)

    def save(self):
        changes = self.changes()
        if self.busy or not changes:
            return
        self.busy = True
        self.controls()
        self.worker.run(['--save'], lambda reply: self.receive(reply, saving=True),
                        payload={'revision': self.state['revision'], 'changes': changes})

    def receive(self, reply, saving=False):
        if 'values' not in reply:
            if not saving:
                self.state = {}
            self.busy = False
            self.status.setText(tr(ERRORS.get(reply.get('error'), 'Proxy-Einstellungen sind momentan nicht verfügbar.')))
            self.controls()
            return
        self.state = reply
        values = reply['values']
        extra = self.mode.findData('unknown')
        if extra >= 0:
            self.mode.removeItem(extra)
        if values['mode'] == 'unknown':
            self.mode.addItem(tr('Vorhandene Konfiguration'), 'unknown')
        self.mode.setCurrentIndex(self.mode.findData(values['mode']))
        for key, editor in self.fields.items():
            if editor is self.reverse:
                editor.setChecked(values[key] == '1')
                continue
            editor.setText(values[key])
            hint = ''
            if key in reply['protected']:
                hint = tr('Geschützter Wert vorhanden')
            elif key == 'pac':
                hint = 'https://proxy.example/proxy.pac'
            elif key.startswith('manual.') and not key.endswith('NoProxyFor'):
                hint = 'proxy.example:8080'
            editor.setPlaceholderText(hint)
        self.busy = False
        if saving and reply.get('notified') is False:
            message = tr('Gespeichert. Öffne betroffene Anwendungen erneut.')
        elif saving:
            message = tr('Proxy-Einstellungen gespeichert.')
        elif reply.get('locked'):
            message = tr('Gesperrte Felder werden zentral verwaltet.')
        else:
            message = ''
        self.status.setText(message)
        self.controls()
