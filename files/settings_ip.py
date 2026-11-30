"""Address assignment for saved Ethernet and Wi-Fi connections."""
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QTabWidget, QWidget
from lumen_i18n import tr
from settings_ip_dialog import IpProfileDialog


class IpEditor(IpProfileDialog):
    def __init__(self, profile, parent):
        super().__init__(profile, parent)
        self.setWindowTitle(tr('IP-Adressen für {0}', profile['name']))
        self.body.setContentsMargins(24, 24, 24, 24)
        self.body.setSpacing(12)
        self.tabs = QTabWidget()
        self.body.addWidget(self.tabs)
        self.fields = {}
        self.notes = {}
        for key, title, example in [('ipv4', 'IPv4', '192.0.2.10/24'), ('ipv6', 'IPv6', '2001:db8::10/64')]:
            page = QWidget()
            form = QFormLayout(page)
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            mode = QComboBox()
            mode.addItem(tr('Automatisch'), 'auto')
            mode.addItem(tr('Automatisch mit festen Adressen'), 'auto-extra')
            mode.addItem(tr('Manuell'), 'manual')
            if key == 'ipv6':
                mode.addItem(tr('Nur DHCPv6'), 'dhcp')
            form.addRow(tr('Adressvergabe'), mode)
            addresses = QLineEdit()
            addresses.setPlaceholderText(example)
            form.addRow(tr('Adressen mit Präfix'), addresses)
            hint = QLabel(tr('Mehrere Adressen mit Leerzeichen trennen.'), wordWrap=True)
            form.addRow(hint)
            gateway = QLineEdit()
            gateway.setPlaceholderText(tr('Optional'))
            form.addRow(tr('Gateway'), gateway)
            self.fields[key] = mode, addresses, gateway
            note = QLabel(wordWrap=True)
            form.addRow(note)
            self.notes[key] = note, hint
            mode.currentIndexChanged.connect(self.validate)
            addresses.textChanged.connect(self.validate)
            gateway.textChanged.connect(self.validate)
            self.tabs.addTab(page, title)
        self.tabs.setEnabled(False)
        self.load_fields('ip', tr('IP-Einstellungen werden geladen …'), [self.tabs])

    def loaded(self, reply):
        state = reply.get('state')
        if not state:
            self.status.setText(self.error(reply))
            return
        for i, (key, (mode, addresses, gateway)) in enumerate(self.fields.items()):
            family = state[key]
            self.tabs.setTabEnabled(i, bool(family))
            if family is None:
                continue
            if family['method'] == 'disabled':
                mode.addItem(tr('Deaktiviert'), 'disabled')
            selected = family['method']
            if selected == 'auto' and (family['addresses'] or family['gateway']):
                selected = 'auto-extra'
            mode.setCurrentIndex(mode.findData(selected))
            addresses.setText(' '.join(family['addresses']))
            gateway.setText(family['gateway'])
        self.tabs.setEnabled(True)
        self.before = state
        self.validate()
        if not any(state[key] for key in self.fields):
            self.status.setText(tr('Für dieses Profil werden die IP-Adressen im erweiterten Netzwerkeditor verwaltet.'))
        else:
            self.status.setText(tr('Die Änderung gilt beim nächsten Verbindungsaufbau.'))
        self.adjustSize()

    def selection(self):
        result = {}
        for key, (mode, addresses, gateway) in self.fields.items():
            family = self.before[key]
            if family is None:
                result[key] = None
                continue
            choice = mode.currentData()
            fixed = choice not in ('auto', 'disabled')
            result[key] = {**family, 'method': 'auto' if choice == 'auto-extra' else choice,
                           'addresses': addresses.text().split() if fixed else [],
                           'gateway': gateway.text().strip() if fixed else ''}
        return result

    def validate(self):
        if self.before:
            for key, (mode, addresses, gateway) in self.fields.items():
                family = self.before[key]
                if family:
                    choice = mode.currentData()
                    fixed = choice not in ('auto', 'disabled')
                    form = mode.parentWidget().layout()
                    form.setRowVisible(addresses, fixed)
                    form.setRowVisible(gateway, fixed)
                    note, hint = self.notes[key]
                    form.setRowVisible(hint, fixed)
                    gateway.setEnabled(not family['neverDefault'])
                    if choice == 'auto' and (family['addresses'] or family['gateway']):
                        text = tr('Beim Speichern entfallen die bisherigen festen Adressen und das Gateway für diese IP-Version.')
                    elif choice == 'auto':
                        text = tr('Das Netzwerk vergibt die Adresse und das Gateway.')
                    elif choice == 'disabled':
                        text = tr('Diese IP-Version ist für das Profil deaktiviert.')
                    elif family['neverDefault']:
                        text = tr('Dieses Profil erlaubt keine Standardroute.')
                    else:
                        text = ''
                    note.setText(text)
                    note.setVisible(bool(text))
        super().validate()

    def error(self, reply):
        if reply.get('family') in self.fields:
            self.tabs.setCurrentIndex(list(self.fields).index(reply['family']))
        from settings_network_profiles import message
        reason = {'ip_address': 'Prüfe Adresse und Präfix im angegebenen IP-Bereich.',
                  'ip_required': 'Bei manueller Vergabe ist mindestens eine Adresse mit Präfix erforderlich.',
                  'ip_duplicate': 'Jede Adresse mit Präfix darf nur einmal vorkommen.',
                  'ip_gateway': 'Das Gateway braucht eine Adresse derselben IP-Version im Profil und eine erlaubte Standardroute.',
                  'unsupported': 'Für dieses Profil werden die IP-Adressen im erweiterten Netzwerkeditor verwaltet.'}
        return tr(reason[reply['error']]) if reply.get('error') in reason else message(reply)
