"""Saved NetworkManager connections in the native Lumen settings."""
from pathlib import Path
from unicodedata import category
from uuid import uuid4

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QDialog, QDialogButtonBox, QFormLayout,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy, QStyledItemDelegate, QTreeWidget,
    QSpinBox, QTreeWidgetItem, QVBoxLayout, QWidget)

from desktop_design import PAGE_MARGIN
from lumen_file_picker import choose_local_path
from lumen_i18n import tr
from settings_process import SettingsProcess


def kind_label(kind):
    return {'wifi': tr('WLAN'), '802-11-wireless': tr('WLAN'), 'ethernet': tr('Ethernet'),
            '802-3-ethernet': tr('Ethernet'), 'vpn': 'VPN', 'wireguard': 'WireGuard',
            'bridge': tr('Netzwerkbrücke'), 'loopback': 'Loopback'}.get(kind, kind)


def message(reply):
    return tr({'unavailable': 'NetworkManager ist nicht erreichbar.',
               'activation': 'Verbindung fehlgeschlagen. Prüfe WLAN-Adapter, Reichweite und Anmeldung.',
               'denied': 'Du hast keine Berechtigung, dieses Profil zu speichern.',
               'invalid-wireguard': 'Diese Datei lässt sich nicht als WireGuard-Profil importieren. Prüfe die Konfiguration.',
               'wireguard-dns': 'NetworkManager kann die DNS-Einstellungen dieser Datei nicht vollständig übernehmen. Prüfe die Adressen und Suchdomänen.',
               'wireguard-hooks': 'Diese Datei enthält Start- oder Stoppbefehle oder SaveConfig. Lumen kann diese wg-quick-Einstellungen nicht übernehmen.',
               'wireguard-name': 'Benenne die Datei nach einer gültigen WireGuard-Schnittstelle, zum Beispiel wg0.conf.',
               'adapter': 'Der ausgewählte WLAN-Adapter ist nicht mehr verfügbar. Öffne den Dialog erneut.',
               'ssid': 'Der Netzwerkname darf bis zu 32 Byte lang sein und keine Steuerzeichen enthalten.',
               'password': 'Prüfe das WLAN-Passwort.',
               'security': 'Prüfe den WLAN-Schutz.',
               'unsupported': 'Für dieses Profil verwende die weiteren Netzwerkeinstellungen.',
               'readonly': 'Dieses Profil wird vom System verwaltet.',
               'missing': 'Das Profil wurde inzwischen entfernt.',
               'busy': 'Ein anderes Lumen-Fenster speichert gerade. Versuche es erneut.',
               'changed': 'Das Profil wurde inzwischen geändert. Öffne es erneut.',
               'name': 'Gib einen gültigen Profilnamen ein.',
               'timeout': 'NetworkManager antwortet zu spät. Bitte aktualisiere die Liste.'}
              .get(reply.get('error'), 'Netzwerkprofile konnten nicht verarbeitet werden. Prüfe den Zugriff auf NetworkManager.'))


class NewProfileDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.profile_id = str(uuid4())
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.writing = False
        self.submitted = False
        self.form = QFormLayout(self)
        self.form.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)

    def add_buttons(self, caption):
        self.status = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        self.status.hide()
        self.form.addRow(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText(caption)
        cancel = self.buttons.button(QDialogButtonBox.Cancel)
        cancel.setText(tr('Abbrechen'))
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.form.addRow(self.buttons)

    def reject(self):
        if not self.writing:
            super().reject()

    def submit(self, action, payload, name, kinds):
        if self.writing:
            return
        self.writing = self.submitted = True
        self.entry.setEnabled(False)
        self.buttons.setEnabled(False)
        self.status.setText(tr('Wird gespeichert …'))
        self.status.show()
        self.adjustSize()

        def done(reply):
            def finish(saved):
                self.writing = False
                if saved:
                    self.accept()
                else:
                    self.entry.setEnabled(True)
                    self.buttons.setEnabled(True)
                    self.status.setText(message(reply))
                    self.adjustSize()

            if not reply or reply.get('error') in ('timeout', 'changed', 'unavailable'):
                # A lost reply can follow a committed write. Check our UUID before allowing a retry.
                def checked(inventory):
                    rows = inventory.get('profiles', [])
                    finish(any(row.get('id') == self.profile_id and row.get('type') in kinds
                               and row.get('name') == name for row in rows))

                self.status.setText(tr('Netzwerkprofile werden geladen …'))
                self.adjustSize()
                self.worker.run(['--list'], checked)
                return
            finish(reply.get('saved') is True and reply.get('id') == self.profile_id)

        self.worker.run([action, self.profile_id], done, timeout_ms=60000, payload=payload)


class WireGuardImport(NewProfileDialog):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path
        self.setWindowTitle(tr('WireGuard importieren'))
        self.entry = QLineEdit(Path(path).name, readOnly=True)
        self.entry.setCursorPosition(0)
        self.form.addRow(tr('Dateiname'), self.entry)
        self.form.addRow(QLabel(tr('Das VPN-Profil wird für dein Benutzerkonto gespeichert. Die Verbindung bleibt getrennt.'),
                                wordWrap=True))
        self.add_buttons(tr('Importieren'))
        cancel = self.buttons.button(QDialogButtonBox.Cancel)
        cancel.setDefault(True)
        cancel.setFocus()

    def save(self):
        self.submit('--import-wireguard', {'path': self.path}, Path(self.path).stem, ('wireguard',))


class EthernetProfile(NewProfileDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Ethernet-Profil erstellen'))
        self.entry = QLineEdit()
        self.form.addRow(tr('Profilname'), self.entry)
        self.form.addRow(QLabel(tr('Das Profil gilt für dein Benutzerkonto. Beim Verbinden bezieht es IPv4 und IPv6 automatisch. Du startest die Verbindung selbst.'), wordWrap=True))
        self.add_buttons(tr('Erstellen'))
        self.entry.textChanged.connect(self.validate)
        self.entry.setFocus()
        self.validate()

    def validate(self):
        name = self.entry.text()
        valid = bool(name.strip()) and all(category(c) != 'Cc' for c in name)
        self.buttons.button(QDialogButtonBox.Save).setEnabled(valid and not self.writing)
        if not self.writing:
            self.status.setText('' if valid or not name else message({'error': 'name'}))
            self.status.setVisible(bool(self.status.text()))

    def save(self):
        if self.buttons.button(QDialogButtonBox.Save).isEnabled():
            name = self.entry.text()
            self.submit('--create-ethernet', {'name': name}, name, ('802-3-ethernet', 'ethernet'))


class ProfileEditor(QDialog):
    def __init__(self, profile, parent):
        super().__init__(parent)
        self.profile = profile
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.writing = False
        self.stale = False
        self.setWindowTitle(tr('Netzwerkprofil bearbeiten'))
        layout = QFormLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.name = QLineEdit(profile['name'])
        layout.addRow(tr('Profilname'), self.name)
        self.auto = QCheckBox(tr('Automatisch verbinden'))
        self.auto.setChecked(profile['auto'])
        self.auto.setEnabled(profile['type'] != 'vpn')
        layout.addRow(self.auto)
        self.priority = None
        if 'priority' in profile and profile['type'] in ('wifi', '802-11-wireless', 'ethernet', '802-3-ethernet'):
            self.priority = QSpinBox()
            self.priority.setRange(-999, 999)
            self.priority.setValue(profile['priority'])
            layout.addRow(tr('Verbindungspriorität'), self.priority)
            hint = tr('Für denselben Adapter wird das Profil mit der höheren Zahl bevorzugt. Bei Gleichstand gilt das zuletzt verwendete Profil.')
            self.priority.setAccessibleDescription(hint)
            layout.addRow(QLabel(hint, wordWrap=True))
            self.priority.valueChanged.connect(self.validate)
        self.status = QLabel(tr('VPN automatisch über das zugehörige Netzwerkprofil verbinden.') if profile['type'] == 'vpn' else '')
        self.status.setWordWrap(True)
        self.status.setVisible(bool(self.status.text()))
        layout.addRow(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText(tr('Speichern'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addRow(self.buttons)
        self.name.textChanged.connect(self.validate)
        self.auto.toggled.connect(self.validate)
        self.validate()
        self.resize(max(self.sizeHint().width(), parent.width()//2), self.sizeHint().height())

    def validate(self):
        name = self.name.text()
        renamed = name != self.profile['name']
        valid = not renamed or (bool(name.strip()) and all(category(c) != 'Cc' for c in name))
        if self.priority is not None:
            self.priority.setEnabled(self.auto.isChecked() and not self.writing and not self.stale)
        changed = bool(self.changes())
        self.buttons.button(QDialogButtonBox.Save).setEnabled(valid and changed and not self.writing and not self.stale)

    def changes(self):
        values = {'name': self.name.text(), 'auto': self.auto.isChecked()}
        if self.priority is not None and self.auto.isChecked():
            values['priority'] = self.priority.value()
        return {key: value for key, value in values.items() if value != self.profile[key]}

    def reject(self):
        if not self.writing:
            super().reject()

    def save(self):
        if not self.buttons.button(QDialogButtonBox.Save).isEnabled():
            return
        self.writing = True
        if self.priority is not None:
            self.priority.setEnabled(False)
        self.name.setEnabled(False)
        self.auto.setEnabled(False)
        self.buttons.setEnabled(False)
        self.status.setText(tr('Wird gespeichert …'))
        self.status.show()
        def done(reply):
            self.writing = False
            if reply.get('saved'):
                self.accept()
                return
            self.stale = reply.get('error') in ('missing', 'changed', 'readonly')
            self.status.setText(message(reply))
            self.name.setEnabled(not self.stale)
            self.auto.setEnabled(not self.stale and self.profile['type'] != 'vpn')
            self.buttons.setEnabled(True)
            self.validate()
        args = ['--save', self.profile['id'], self.profile['name'], self.name.text(),
                'yes' if self.profile['auto'] else 'no', 'yes' if self.auto.isChecked() else 'no']
        if self.priority is not None and 'priority' in self.changes():
            args.extend([str(self.profile['priority']), str(self.priority.value())])
        self.worker.run(args, done)


class NetworkProfiles(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.editor = None
        self.choosing_file = False
        self.connecting = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QTreeWidget()
        self.list.setAccessibleName(tr('Gespeicherte Netzwerkprofile'))
        self.list.setUniformRowHeights(True)
        self.list.setItemDelegate(ProfileCells(self.list))
        self.list.setRootIsDecorated(False)
        self.list.setHeaderLabels([tr('Profilname'), tr('Typ'), tr('Status'), tr('Automatisch')])
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 4):
            self.list.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.list.itemSelectionChanged.connect(self.selection)
        self.list.itemActivated.connect(self.edit)
        self.add_profile = QPushButton(tr('Profil hinzufügen'))
        self.add_profile.setAutoDefault(False)
        add_menu = QMenu(self.add_profile)
        add_menu.addAction(tr('Ethernet-Profil erstellen …'), self.add_ethernet)
        add_menu.addAction(tr('Verstecktes WLAN hinzufügen …'), self.add_hidden)
        add_menu.addAction(tr('WireGuard importieren …'), self.import_wireguard)
        self.add_profile.setMenu(add_menu)
        tools = QHBoxLayout()
        tools.addWidget(self.add_profile)
        tools.addStretch()
        self.reload = QPushButton(tr('Aktualisieren'))
        self.reload.clicked.connect(lambda: self.load())
        tools.addWidget(self.reload)
        layout.addLayout(tools)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        self.edit_button = QPushButton(tr('Profil bearbeiten …'))
        self.edit_button.setEnabled(False)
        self.edit_button.clicked.connect(self.edit)
        self.connect_button = QPushButton(tr('Verbinden'))
        self.connect_button.clicked.connect(self.connect_profile)
        self.connect_button.setAutoDefault(False)
        self.connect_button.hide()
        tools.insertWidget(1, self.connect_button)
        actions.addWidget(self.edit_button)
        self.vpn_button = QPushButton(tr('VPN automatisch verbinden …'))
        self.vpn_button.setAutoDefault(False)
        self.vpn_button.setEnabled(False)
        self.vpn_button.clicked.connect(lambda: self.edit_protocol('vpn-links'))
        actions.addWidget(self.vpn_button)
        protocol_actions = QHBoxLayout()
        self.ip_button = QPushButton(tr('IP-Adressen …'))
        self.ip_button.setAutoDefault(False)
        self.ip_button.setEnabled(False)
        self.ip_button.clicked.connect(lambda: self.edit_protocol('ip'))
        protocol_actions.addWidget(self.ip_button)
        self.dns_button = QPushButton(tr('DNS einstellen …'))
        self.dns_button.setAutoDefault(False)
        self.dns_button.clicked.connect(lambda: self.edit_protocol('dns'))
        self.dns_button.setEnabled(False)
        protocol_actions.addWidget(self.dns_button)
        self.routes_button = QPushButton(tr('Routen …'))
        self.routes_button.setAutoDefault(False)
        self.routes_button.clicked.connect(lambda: self.edit_protocol('routes'))
        self.routes_button.setEnabled(False)
        protocol_actions.addWidget(self.routes_button)
        action_bar = QWidget()
        action_bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.action_groups = QBoxLayout(QBoxLayout.TopToBottom, action_bar)
        self.action_groups.setContentsMargins(0, 0, 0, 0)
        for group in (actions, protocol_actions):
            group.addStretch()
            self.action_groups.addLayout(group)
        layout.addWidget(action_bar)
        for btn in (self.reload, self.edit_button):
            btn.setAutoDefault(False)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        groups = self.action_groups
        needed = sum(groups.itemAt(i).sizeHint().width() for i in range(groups.count())) + groups.spacing()
        groups.setDirection(QBoxLayout.LeftToRight if self.contentsRect().width() >= needed else QBoxLayout.TopToBottom)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.connecting:
            self.load()

    def current(self):
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item is not None else {}

    def selection(self):
        row = self.current()
        wifi = row.get('type') in ('wifi', '802-11-wireless')
        ethernet = row.get('type') in ('ethernet', '802-3-ethernet')
        self.connect_button.setVisible((wifi or ethernet) and not row.get('active'))
        self.connect_button.setEnabled(self.list.isEnabled() and not self.connecting)
        editable = bool(row) and not row['readonly'] and self.list.isEnabled()
        self.edit_button.setEnabled(editable)
        ip_profile = editable and (wifi or ethernet)
        self.vpn_button.setEnabled(ip_profile)
        self.ip_button.setEnabled(ip_profile)
        self.dns_button.setEnabled(ip_profile)
        self.routes_button.setEnabled(ip_profile)

    def connect_profile(self):
        row = self.current()
        if self.connecting or self.editor or not self.list.isEnabled() or row.get('active'):
            return
        if row.get('type') in ('ethernet', '802-3-ethernet'):
            from settings_ethernet import EthernetConnection
            dialog = EthernetConnection(row, self)
            self.editor = dialog
            def closed(_result):
                self.editor = None
                self.load()
                dialog.deleteLater()
            dialog.finished.connect(closed)
            dialog.open()
            return
        if row.get('type') not in ('wifi', '802-11-wireless'):
            return
        self.connecting = True
        self.add_profile.setEnabled(False)
        self.reload.setEnabled(False)
        self.list.setEnabled(False)
        self.selection()
        self.status.setText(tr('WLAN-Verbindung wird aufgebaut …'))
        self.status.show()
        def done(reply):
            self.connecting = False
            self.add_profile.setEnabled(True)
            self.load(notice=tr('Verbunden') if reply.get('connected') == row['id'] else message(reply))
        self.worker.run(['--connect-wifi', row['id']], done, timeout_ms=55000)

    def load(self, expected=None, selected_id=None, notice=''):
        selected = selected_id or self.current().get('id')
        self.reload.setEnabled(False)
        self.list.setEnabled(False)
        self.selection()
        self.status.setText(tr('Netzwerkprofile werden geladen …'))
        self.status.show()
        def done(reply):
            rows = sorted(reply.get('profiles', []), key=lambda p: (p['name'].casefold(), p['id']))
            self.list.clear()
            for row in rows:
                item = QTreeWidgetItem([row['name'], kind_label(row['type']),
                    tr('Verbunden') if row['active'] else tr('Nicht verbunden'),
                    '—' if row['type'] == 'vpn' else tr('Ja') if row['auto'] else tr('Nein')])
                item.setData(0, Qt.UserRole, row)
                icon = {'wifi': 'network-wireless', '802-11-wireless': 'network-wireless',
                        'vpn': 'network-vpn', 'wireguard': 'network-vpn'}.get(row['type'], 'network-wired')
                item.setIcon(0, QIcon.fromTheme(icon))
                item.setToolTip(0, row['name'] + '\n' + row['id'])
                if row['readonly']:
                    item.setText(2, item.text(2) + ' · ' + tr('Schreibgeschützt'))
                self.list.addTopLevelItem(item)
                if row['id'] == selected:
                    self.list.setCurrentItem(item)
            if not self.current() and rows:
                self.list.setCurrentItem(self.list.topLevelItem(0))
            self.list.setEnabled(True)
            self.reload.setEnabled(True)
            self.selection()
            if 'profiles' not in reply:
                status = message(reply)
            elif notice:
                status = notice
            elif selected_id:
                status = tr('Profil gespeichert.') if self.current().get('id') == selected_id else message({'error': 'missing'})
            elif expected is not None:
                row = next((p for p in rows if p['id'] == selected), {})
                status = tr('Gespeichert.') if all(row.get(k) == v for k, v in expected.items()) else message({'error': 'changed' if row else 'missing'})
            else:
                status = '' if rows else tr('Keine gespeicherten Netzwerkprofile.')
            self.status.setText(status)
            self.status.setVisible(bool(status))
        self.worker.run(['--list'], done)

    def edit_protocol(self, operation):
        if not self.ip_button.isEnabled() or self.editor:
            return
        from settings_dns import DnsEditor
        from settings_ip import IpEditor
        from settings_routes import RoutesEditor
        from settings_vpn_links import VpnLinksEditor
        editors = {'ip': IpEditor, 'dns': DnsEditor, 'routes': RoutesEditor, 'vpn-links': VpnLinksEditor}
        self.editor = editors[operation](self.current(), self)

        def closed(result):
            dialog, self.editor = self.editor, None
            notice = ''
            if result == QDialog.Accepted:
                notice = tr({'ip': 'IP-Adressen gespeichert. Die Änderung gilt beim nächsten Verbindungsaufbau.',
                             'dns': 'DNS gespeichert. Die Änderung gilt beim nächsten Verbindungsaufbau.',
                             'vpn-links': 'VPN-Zuordnung gespeichert.',
                             'routes': 'Routen gespeichert. Die Änderung gilt beim nächsten Verbindungsaufbau.'}[operation])
            self.load(notice=notice)
            dialog.deleteLater()

        self.editor.finished.connect(closed)
        self.editor.open()

    def add_hidden(self):
        from settings_hidden_wifi import HiddenWifiDialog
        if self.editor:
            return
        self.editor = HiddenWifiDialog(self)
        def closed(result):
            dialog, self.editor = self.editor, None
            if result == QDialog.Accepted:
                self.load(selected_id=dialog.profile_id)
            dialog.deleteLater()
        self.editor.finished.connect(closed)
        self.editor.open()

    def import_wireguard(self):
        if self.editor or self.choosing_file or self.connecting:
            return
        self.choosing_file = True
        try:
            path = choose_local_path(self, tr('WireGuard-Datei auswählen'),
                                     name_filter=tr('WireGuard-Konfiguration (*.conf)'))
        finally:
            self.choosing_file = False
        if not path:
            return
        self.open_new_profile(WireGuardImport(path, self))

    def add_ethernet(self):
        if not (self.editor or self.choosing_file or self.connecting):
            self.open_new_profile(EthernetProfile(self))

    def open_new_profile(self, dialog):
        self.editor = dialog

        def closed(result):
            self.editor = None
            if result == QDialog.Accepted:
                self.load(selected_id=dialog.profile_id)
            elif dialog.submitted:
                self.load()
            dialog.deleteLater()

        dialog.finished.connect(closed)
        dialog.open()

    def edit(self, *_):
        if not self.edit_button.isEnabled() or self.editor:
            return
        self.editor = ProfileEditor(self.current(), self)
        def closed(result):
            dialog, self.editor = self.editor, None
            self.load(dialog.changes() if result == QDialog.Accepted else None)
            dialog.deleteLater()
        self.editor.finished.connect(closed)
        self.editor.open()


class ProfileCells(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return super().sizeHint(option, index) + QSize(16, 10)
