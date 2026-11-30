"""Manage application startup in the Lumen settings window."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class ApplicationPicker(QDialog):
    def __init__(self, apps, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Programm hinzufügen'))
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Installierte Programme suchen …'))
        self.search.setAccessibleName(tr('Installierte Programme suchen'))
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setAccessibleName(tr('Installierte Programme'))
        layout.addWidget(self.list)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(tr('Hinzufügen'))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.list.itemActivated.connect(self.accept)
        self.list.currentItemChanged.connect(self.selection_changed)
        self.apps = sorted(apps, key=lambda row: row['name'].casefold())
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(lambda: self.accept() if self.list.currentItem() else None)
        self.filter('')
        self.search.setFocus()

    def selection_changed(self):
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(self.list.currentItem() is not None)

    def filter(self, query):
        self.list.clear()
        for app in self.apps:
            if query.casefold() in (app['name'] + ' ' + app['id']).casefold():
                item = QListWidgetItem(QIcon.fromTheme(app['icon']), app['name'], self.list)
                item.setData(Qt.UserRole, app)
                item.setToolTip(app['id'])
        if self.list.count():
            self.list.setCurrentRow(0)
        self.selection_changed()


class StartupApps(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-autostart')
        self.busy = False
        self.writing = False
        self.entries = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        tools = QHBoxLayout()
        self.add = QPushButton(tr('Programm hinzufügen …'))
        self.add.clicked.connect(self.choose_app)
        tools.addWidget(self.add)
        tools.addStretch()
        self.system = QCheckBox(tr('Systemeinträge anzeigen'))
        self.system.toggled.connect(lambda: self.render())
        tools.addWidget(self.system)
        layout.addLayout(tools)
        self.list = QTreeWidget()
        self.list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.list.setMinimumHeight(self.list.minimumSizeHint().height())
        self.list.setAccessibleName(tr('Autostart-Programme'))
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setIconSize(QSize(22, 22))
        self.list.setHeaderLabels([tr('Programm'), tr('Bei Anmeldung')])
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.list.currentItemChanged.connect(self.selection)
        layout.addWidget(self.list, 1)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        self.switch = QPushButton(tr('Einschalten'))
        self.switch.clicked.connect(self.toggle)
        actions.addWidget(self.switch)
        self.remove = QPushButton(tr('Entfernen …'))
        self.remove.clicked.connect(self.confirm_remove)
        actions.addWidget(self.remove)
        actions.addStretch()
        self.reload = QPushButton(tr('Aktualisieren'))
        self.reload.clicked.connect(self.load)
        actions.addWidget(self.reload)
        layout.addLayout(actions)
        for button in (self.add, self.switch, self.remove, self.reload):
            button.setAutoDefault(False)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.selection()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy:
            self.load()

    def current(self):
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def selection(self):
        row = self.current()
        self.switch.setText(tr('Ausschalten') if row.get('enabled') else tr('Einschalten'))
        self.switch.setEnabled(bool(row.get('canToggle')) and not self.busy)
        self.remove.setText(tr('Zurücksetzen …') if row.get('inherited') else tr('Entfernen …'))
        self.remove.setToolTip(tr('Systemvorgabe verwenden …') if row.get('inherited') else '')
        self.remove.setVisible(bool(row.get('canRemove')) and not row.get('systemMask'))
        self.remove.setEnabled(not self.busy)
        reasons = {'managed': tr('Diese Vorgabe ist geschützt.'), 'session': tr('Die Sitzung verwaltet diesen Eintrag separat.'),
                   'other-desktop': tr('Dieser Eintrag gilt für eine andere Desktop-Umgebung.'),
                   'unavailable': tr('Das für diesen Eintrag benötigte Programm ist nicht verfügbar.'),
                   'override': tr('Eine persönliche Vorgabe überdeckt den Systemeintrag.')}
        detail = reasons.get(row.get('reason'))
        if row and not detail:
            detail = tr('Persönlicher Eintrag') if row['personal'] else tr('Systemvorgabe')
            if row['conditional']:
                detail += ' · ' + tr('Startet nur, wenn die Bedingung des Programms erfüllt ist.')
        self.detail.setText(detail or '')

    def set_busy(self, busy):
        self.busy = busy
        for control in (self.add, self.reload, self.list, self.system):
            control.setEnabled(not busy)
        self.selection()

    def render(self, selected=''):
        selected = selected or self.current().get('id')
        self.list.clear()
        for row in self.entries:
            if row.get('script') or (row['internal'] and not self.system.isChecked()):
                continue
            if row['reason'] in ('session', 'other-desktop', 'unavailable'):
                label = tr('Separat verwaltet') if row['reason'] == 'session' else tr('Nicht verfügbar')
            else:
                label = tr('Ein') if row['enabled'] else tr('Aus')
            item = QTreeWidgetItem([row['name'], label])
            item.setSizeHint(0, QSize(0, max(self.list.fontMetrics().height(), self.list.iconSize().height()) + 8))
            item.setIcon(0, QIcon.fromTheme(row['icon']))
            item.setToolTip(0, row['id'])
            item.setData(0, Qt.UserRole, row)
            self.list.addTopLevelItem(item)
            if row['id'] == selected:
                self.list.setCurrentItem(item)
        if not self.list.currentItem() and self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self.selection()
        if not self.list.topLevelItemCount():
            self.detail.setText(tr('Hier sind keine Autostart-Programme eingetragen.'))

    def load(self, checked=False, *, selected='', notice='', verify=None):
        if self.busy:
            return
        self.set_busy(True)
        def loaded(data):
            self.set_busy(False)
            self.entries = sorted(data.get('entries', []), key=lambda row: row['name'].casefold())
            self.render(selected)
            if 'entries' not in data:
                message = tr('Autostart konnte nicht gelesen werden.')
            elif verify and not verify(next((r for r in self.entries if r['id'] == selected), {})):
                message = tr('Der Eintrag wurde erneut geändert. Prüfe den aktuellen Stand.')
            else:
                message = notice
            self.status.setText(message)
        self.worker.run(['--list'], loaded)

    def choose_app(self):
        self.set_busy(True)
        def loaded(data):
            self.set_busy(False)
            if not data.get('apps'):
                self.status.setText(tr('Keine weiteren Programme verfügbar.') if 'apps' in data else tr('Programme konnten nicht geladen werden.'))
                return
            dialog = ApplicationPicker(data['apps'], self)
            if dialog.exec() == QDialog.Accepted and dialog.list.currentItem():
                self.change('--add', dialog.list.currentItem().data(Qt.UserRole))
            dialog.deleteLater()
        self.worker.run(['--apps'], loaded)

    def toggle(self):
        row = self.current()
        if row.get('canToggle'):
            self.change('--disable' if row['enabled'] else '--enable', row)

    def confirm_remove(self):
        row = self.current()
        if not row.get('canRemove'):
            return
        prompt = (tr('Persönlichen Eintrag für „{0}“ entfernen und die Systemvorgabe verwenden?', row['name'])
                  if row['inherited'] else tr('„{0}“ aus dem Autostart entfernen?', row['name']))
        if QMessageBox.question(self, tr('Autostart'), prompt, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.change('--remove', row)

    def change(self, action, row):
        self.writing = True
        self.set_busy(True)
        def saved(reply):
            self.writing = False
            self.set_busy(False)
            if reply.get('saved'):
                def verify(current):
                    if action == '--remove':
                        return not current.get('personal')
                    return bool(current) and current['enabled'] == (action != '--disable')
                notice = (tr('Gespeichert. Der Sitzungsmanager konnte die Startliste noch nicht neu laden.')
                          if reply.get('reloadPending') else tr('Für die nächste Anmeldung gespeichert.'))
                self.load(selected=row['id'], notice=notice, verify=verify)
            else:
                message = (tr('Der Eintrag wurde erneut geändert. Prüfe den aktuellen Stand.') if reply.get('error') == 'changed'
                           else tr('Die Autostart-Einstellung konnte nicht gespeichert werden.'))
                self.load(selected=row['id'], notice=message)
        self.worker.run([action, row['id'], row['token']], saved)
