"""Choose which saved VPNs NetworkManager starts with a network profile."""
from collections import Counter
from html import escape
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem
from lumen_i18n import tr
from settings_ip_dialog import IpProfileDialog
from settings_network_profiles import message


class VpnLinksEditor(IpProfileDialog):
    def __init__(self, profile, parent):
        super().__init__(profile, parent)
        self.setWindowTitle(tr('VPN automatisch verbinden'))
        self.body.addWidget(QLabel(tr('Welche VPNs sollen zusammen mit „{0}“ starten?', profile['name']),
                                   textFormat=Qt.PlainText, wordWrap=True))
        self.choices = QListWidget()
        self.choices.setAccessibleName(tr('VPN-Profile'))
        self.choices.setEnabled(False)
        self.body.addWidget(self.choices)
        self.load_fields('vpn-links', tr('VPN-Profile werden geladen …'), [self.choices])
        self.choices.itemChanged.connect(self.validate)

    def loaded(self, reply):
        if 'profiles' not in reply:
            self.status.setText(self.error(reply))
            return
        linked = reply['linked']
        profiles = {row['id']: row['name'] for row in reply['profiles']}
        names = Counter(profiles.values())
        ids = list(dict.fromkeys([*linked, *sorted(profiles, key=lambda key: (profiles[key].casefold(), key))]))
        for key in ids:
            name = profiles.get(key)
            if name is None:
                label = tr('Nicht verfügbares Profil · {0}', key)
            else:
                label = name if names[name] == 1 else f'{name} · {key}'
            item = QListWidgetItem(label)
            item.setToolTip(f'<qt>{escape(label)}<br>{escape(key)}</qt>' if name is not None else key)
            item.setData(Qt.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if key in linked else Qt.Unchecked)
            self.choices.addItem(item)
        self.before = {'revision': reply['revision'], **self.selection()}
        self.choices.setVisible(bool(ids))
        self.choices.setEnabled(bool(ids))
        if ids:
            if len(ids) <= 6:
                height = sum(self.choices.sizeHintForRow(i) for i in range(len(ids)))
                self.choices.setMaximumHeight(height + 2 * self.choices.frameWidth())
            self.choices.setCurrentRow(0)
            self.status.setText(tr('Die Auswahl gilt beim nächsten Verbindungsaufbau für dieses Netzwerkprofil.'))
        else:
            self.status.setText(tr('Keine gespeicherten VPN-Profile. Ein VPN kannst du unter „Weitere Netzwerkeinstellungen“ hinzufügen.'))

        self.adjustSize()

    def selection(self):
        items = (self.choices.item(i) for i in range(self.choices.count()))
        return {'linked': [item.data(Qt.UserRole) for item in items if item.checkState() == Qt.Checked]}

    def payload(self):
        return {'revision': self.before['revision'], **self.selection()}

    @staticmethod
    def error(reply):
        if reply.get('error') == 'vpn_missing':
            return tr('Ein ausgewähltes VPN ist nicht mehr verfügbar. Öffne die Auswahl erneut.')
        return message(reply)
