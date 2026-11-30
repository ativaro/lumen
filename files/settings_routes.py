"""Static routes in saved NetworkManager profiles."""
from PySide6.QtCore import Qt, QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QHeaderView,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_ip_dialog import IpProfileDialog
from settings_network_profiles import message
from settings_process import SettingsProcess


def route_error(reply):
    errors = {
        'route_fields': 'Metrik und Tabelle müssen zwischen 0 und 4294967295 liegen.',
        'route_dest': 'Gib ein gültiges Ziel für diese IP-Version ein.',
        'route_network': 'Verwende die Netzadresse für das gewählte Präfix.',
        'route_via': 'Gib ein gültiges Gateway für diese IP-Version ein.',
        'route_table': 'Für die Standardtabelle lasse das Feld leer.',
        'route_duplicate': 'Diese Route ist bereits vorhanden.',
        'unsupported': 'Für dieses Profil lassen sich hier keine statischen Routen bearbeiten.',
    }
    error = reply.get('error')
    return tr(errors[error]) if error in errors else message(reply)


class RouteForm(QDialog):
    def __init__(self, family, route, parent):
        super().__init__(parent)
        self.result_route = None
        self.family = family
        self.setWindowTitle(tr('Route bearbeiten') if route else tr('Route hinzufügen'))
        self.worker = SettingsProcess(self, 'lumen-network-profiles')
        self.form = QFormLayout(self)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.fields = {}
        for key, label, hint in (
            ('destination', 'Zielnetz', '192.0.2.0/24' if family == 'ipv4' else '2001:db8::/64'),
            ('via', 'Gateway', tr('Direkt verbunden')),
            ('metric', 'Metrik', tr('Automatisch')),
            ('table', 'Routingtabelle', tr('Profilstandard')),
        ):
            field = QLineEdit()
            field.setPlaceholderText(hint)
            if key in ('metric', 'table'):
                field.setValidator(QRegularExpressionValidator(QRegularExpression('[0-9]{0,10}'), field))
            if route and route[key] is not None:
                field.setText(str(route[key]))
            self.fields[key] = field
            self.form.addRow(tr(label), field)
        self.status = QLabel(wordWrap=True)
        self.form.addRow(self.status)
        for field in self.fields.values():
            field.textChanged.connect(lambda _: self.status.clear())
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.apply = self.buttons.button(QDialogButtonBox.Ok)
        self.apply.setText(tr('Übernehmen'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.buttons.accepted.connect(self.check)
        self.buttons.rejected.connect(self.reject)
        self.form.addRow(self.buttons)
        self.fields['destination'].textChanged.connect(lambda text: self.apply.setEnabled(bool(text.strip())))
        self.apply.setEnabled(bool(route))
        self.resize(max(self.sizeHint().width(), parent.width() * 2 // 3), self.sizeHint().height())

    def check(self):
        data = {k: field.text().strip() for k, field in self.fields.items()}
        for key in ('metric', 'table'):
            data[key] = int(data[key]) if data[key] else None
        self.setEnabled(False)

        def done(reply):
            self.setEnabled(True)
            if 'route' in reply:
                self.result_route = reply['route']
                self.accept()
            else:
                self.status.setText(route_error(reply))
        self.worker.run(['--check-route', self.family], done, payload=data)


class RoutesEditor(IpProfileDialog):
    def __init__(self, profile, parent):
        super().__init__(profile, parent)
        self.setWindowTitle(tr('Statische Routen für {0}', profile['name']))
        self.body.setContentsMargins(24, 24, 24, 24)
        self.body.setSpacing(12)
        self.tabs = QTabWidget()
        self.body.addWidget(self.tabs)
        self.lists = {}
        for family in ('ipv4', 'ipv6'):
            tree = QTreeWidget()
            tree.setAccessibleName(tr('Statische Routen'))
            tree.setRootIsDecorated(False)
            tree.setHeaderLabels([tr('Zielnetz'), tr('Gateway'), tr('Metrik'), tr('Tabelle')])
            header = tree.header()
            header.setStretchLastSection(False)
            header.setSectionResizeMode(0, QHeaderView.Stretch)
            for column in (1, 2, 3):
                header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
            self.lists[family] = tree
            self.tabs.addTab(tree, 'IPv4' if family == 'ipv4' else 'IPv6')
            tree.itemSelectionChanged.connect(self.refresh)
            tree.itemActivated.connect(lambda *_: self.edit(True))
        self.details = QLabel(wordWrap=True)
        self.details.setTextFormat(Qt.PlainText)
        self.body.addWidget(self.details)
        self.actions = QWidget()
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.add_button = QPushButton(tr('Hinzufügen …'))
        self.edit_button = QPushButton(tr('Bearbeiten …'))
        self.remove_button = QPushButton(tr('Entfernen'))
        self.add_button.clicked.connect(lambda: self.edit(False))
        self.edit_button.clicked.connect(lambda: self.edit(True))
        self.remove_button.clicked.connect(self.remove)
        for button in (self.add_button, self.edit_button, self.remove_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        self.body.addWidget(self.actions)
        self.tabs.currentChanged.connect(self.refresh)
        self.tabs.setEnabled(False)
        self.actions.setEnabled(False)
        self.load_fields('routes', tr('Statische Routen werden geladen …'), [self.tabs, self.actions])
        self.resize(max(self.sizeHint().width(), parent.width() * 3 // 4), self.sizeHint().height())

    def loaded(self, reply):
        state = reply.get('state')
        if not state:
            self.status.setText(self.error(reply))
            return
        for i, (family, tree) in enumerate(self.lists.items()):
            rows = state[family]
            self.tabs.setTabEnabled(i, rows is not None)
            for entry in rows or []:
                self.display(tree, entry)
            if rows:
                tree.setCurrentItem(tree.topLevelItem(0))
        self.before = state
        available = any(state[k] is not None for k in self.lists)
        self.tabs.setEnabled(available)
        self.actions.setEnabled(available)
        self.status.setText(tr('Die Änderung gilt beim nächsten Verbindungsaufbau.') if available else
                            tr('Für dieses Profil lassen sich hier keine statischen Routen bearbeiten.'))
        self.refresh()

    @staticmethod
    def display(tree, entry, item=None):
        if item is None:
            item = QTreeWidgetItem(tree)
        route = entry['route']
        for col, key in enumerate(('destination', 'via', 'metric', 'table')):
            value = route[key]
            text = str(value) if value is not None and value != '' else '—'
            item.setText(col, text)
            item.setToolTip(col, text)
        item.setData(0, Qt.UserRole, entry)
        return item

    def refresh(self):
        tree = self.tabs.currentWidget()
        item = tree.currentItem()
        self.edit_button.setEnabled(item is not None)
        self.remove_button.setEnabled(item is not None)
        attrs = item.data(0, Qt.UserRole)['attributes'] if item else {}
        text = tr('Weitere Attribute: {0}', ', '.join(f'{k}={v}' for k, v in attrs.items())) if attrs else ''
        if self.before and self.tabs.isEnabled() and not tree.topLevelItemCount():
            text = tr('Keine statischen Routen.')
        self.details.setText(text)
        self.details.setVisible(bool(text))
        self.validate()

    def edit(self, existing):
        tree = self.tabs.currentWidget()
        family = self.tabs.tabText(self.tabs.currentIndex()).lower()
        item = tree.currentItem() if existing else None
        if existing and item is None:
            return
        entry = item.data(0, Qt.UserRole) if item else {'index': None, 'route': None, 'attributes': {}}
        form = RouteForm(family, entry['route'], self)
        if form.exec() == QDialog.Accepted:
            tree.setCurrentItem(self.display(tree, {**entry, 'route': form.result_route}, item))
            self.refresh()
        form.deleteLater()

    def remove(self):
        tree = self.tabs.currentWidget()
        item = tree.currentItem()
        if item is not None:
            tree.takeTopLevelItem(tree.indexOfTopLevelItem(item))
            self.refresh()

    def changes(self):
        patch = {}
        for family, tree in self.lists.items():
            originals = self.before[family] or []
            seen = set()
            edits = []
            for row in range(tree.topLevelItemCount()):
                entry = tree.topLevelItem(row).data(0, Qt.UserRole)
                index = entry['index']
                seen.add(index)
                if index is None or entry['route'] != originals[index]['route']:
                    edits.append({'index': index, 'route': entry['route']})
            edits.extend({'index': i, 'route': None} for i in range(len(originals)) if i not in seen)
            if edits:
                patch[family] = edits
        return patch

    def validate(self):
        self.save_button.setEnabled(bool(self.before and self.changes()) and not self.writing)

    def payload(self):
        return {'revision': self.before['revision'], 'changes': self.changes()}

    def error(self, reply):
        if reply.get('family') in self.lists:
            self.tabs.setCurrentWidget(self.lists[reply['family']])
        return route_error(reply)
