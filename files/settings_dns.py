"""Configure DNS for one saved NetworkManager profile."""
from PySide6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QLineEdit
from lumen_i18n import tr
from settings_ip_dialog import IpProfileDialog


class DnsEditor(IpProfileDialog):
    def __init__(self, profile, parent):
        super().__init__(profile, parent)
        self.setWindowTitle(tr('DNS für {0}', profile['name']))
        self.fields = {}
        for key in ('ipv4', 'ipv6'):
            box = QGroupBox('IPv4' if key == 'ipv4' else 'IPv6')
            form = QFormLayout(box)
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
            automatic = QCheckBox(tr('DNS-Server und Suchdomänen vom Netzwerk übernehmen'))
            servers = QLineEdit()
            servers.setPlaceholderText(tr('Adressen mit Leerzeichen trennen'))
            form.addRow(automatic)
            form.addRow(tr('DNS-Server'), servers)
            self.fields[key] = box, automatic, servers
            automatic.toggled.connect(self.validate)
            servers.textChanged.connect(self.validate)
            box.hide()
            self.body.addWidget(box)
        self.load_fields('dns', tr('DNS-Einstellungen werden geladen …'), [v[0] for v in self.fields.values()])

    def loaded(self, reply):
        state = reply.get('state')
        if not state:
            self.status.setText(self.error(reply))
            return
        for key, (box, automatic, servers) in self.fields.items():
            family = state[key]
            if family is None:
                continue
            automatic.setChecked(family['automatic'])
            automatic.setVisible(family['method'] != 'manual')
            servers.setText(' '.join(family['servers']))
            box.show()
        self.before = state
        if not any(state[key] for key in self.fields):
            self.status.setText(tr('Dieses Profil verwendet keine konfigurierbaren DNS-Server.'))
        else:
            self.status.setText(tr('Die Änderung gilt beim nächsten Verbindungsaufbau.'))
        self.adjustSize()

    @staticmethod
    def error(reply):
        from settings_network_profiles import message
        if reply.get('error') == 'address':
            return tr('Prüfe die DNS-Adressen. Jede Adresse muss zur IP-Version ihres Feldes passen.')
        if reply.get('error') == 'unsupported':
            return tr('Dieses Profil unterstützt die DNS-Bearbeitung in Lumen nicht.')
        return message(reply)

    def selection(self):
        result = {}
        for key, (_, automatic, servers) in self.fields.items():
            family = self.before[key]
            result[key] = None if family is None else {
                **family, 'automatic': automatic.isChecked(), 'servers': servers.text().split()}
        return result
