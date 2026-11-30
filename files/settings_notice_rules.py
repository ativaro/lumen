"""Choose how an app appears in the Lumen desktop notification host."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


class NoticeRules(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-notice-settings')
        self.sources = []
        self.writing = False
        self.loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('App oder Dienst suchen …'))
        self.search.setAccessibleName(tr('Apps und Dienste durchsuchen'))
        self.search.setClearButtonEnabled(True)
        self.list = QListWidget()
        self.list.setAccessibleName(tr('Apps und Dienste'))
        self.list.setMinimumHeight(130)
        layout.addWidget(self.search)
        layout.addWidget(self.list, 1)
        self.controls = {}
        for field, label in [('ShowPopups', tr('Pop-up anzeigen')),
                             ('ShowInHistory', tr('In der Mitteilungszentrale anzeigen'))]:
            control = QCheckBox(label)
            control.clicked.connect(lambda checked, key=field: self.change(key, checked))
            layout.addWidget(control)
            self.controls[field] = control
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.search.textChanged.connect(lambda: self.render(self.selection()))
        self.list.currentItemChanged.connect(self.update_controls)
        self.update_controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not (self.writing or self.loading):
            self.load(self.selection())

    def current(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else {}

    def selection(self):
        row = self.current()
        return row.get('kind'), row.get('id')

    def render(self, selection):
        query = self.search.text().strip().casefold()
        self.list.blockSignals(True)
        self.list.clear()
        index = 0
        for row in self.sources:
            if query not in (row['name'] + ' ' + row['id']).casefold():
                continue
            if (row['kind'], row['id']) == selection:
                index = self.list.count()
            item = QListWidgetItem(QIcon.fromTheme(row['icon']), row['name'], self.list)
            item.setData(Qt.UserRole, row)
            item.setToolTip(row['id'] if row['id'] != '@other' else row['name'])
        if self.list.count():
            self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        self.update_controls()

    def update_controls(self):
        if self.writing or self.loading:
            for control in self.controls.values():
                control.setEnabled(False)
            return
        row = self.current()
        for field, control in self.controls.items():
            value = row.get(field, 0)
            control.setTristate(value == -1)
            control.setCheckState({-1: Qt.PartiallyChecked, 0: Qt.Unchecked, 1: Qt.Checked}[value])
            control.setEnabled(bool(row) and not row[field + 'Locked'])
        if not row:
            hint = tr('Keine passende App gefunden.') if self.sources else tr('Keine Apps verfügbar.')
        elif any(row[key+'Locked'] for key in self.controls):
            hint = tr('Gesperrte Vorgaben werden vom System verwaltet.')
        elif any(row[key] == -1 for key in self.controls):
            hint = tr('App und zugehörige Dienste haben unterschiedliche Vorgaben.')
        else:
            hint = ''
        self.status.setText(hint)

    def load(self, selection, message='', verify=None):
        self.loading = True
        self.update_controls()
        self.status.setText(tr('Apps und Dienste werden geladen …'))
        def loaded(reply):
            self.loading = False
            self.sources = reply.get('sources', [])
            for row in self.sources:
                if row['id'] == '@other' and row['kind'] == 'Applications':
                    row['name'] = tr('Apps ohne Kennung')
            self.sources.sort(key=lambda row: (row['name'].casefold(), row['kind'], row['id']))
            self.render(selection)
            if 'sources' not in reply:
                self.status.setText(tr('Die Mitteilungseinstellungen konnten nicht geladen werden.'))
            elif verify and (self.selection() != selection or self.current().get(verify[0]) != verify[1]):
                self.status.setText(tr('Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.'))
            elif message:
                self.status.setText(message)
            self.search.setEnabled(True)
            self.list.setEnabled(True)
        self.worker.run(['--list'], loaded)

    def change(self, field, checked):
        row = self.current()
        if not row or self.loading or self.writing or row[field + 'Locked']:
            return
        selected = self.selection()
        self.writing = True
        self.list.setEnabled(False)
        self.search.setEnabled(False)
        self.update_controls()
        self.status.setText(tr('Wird gespeichert …'))
        def saved(reply):
            self.writing = False
            if reply.get('saved'):
                self.load(selected, tr('Gespeichert.'), (field, int(checked)))
            else:
                message = (tr('Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.')
                           if reply.get('error') == 'changed' else tr('Die Vorgabe konnte nicht gespeichert werden.'))
                self.load(selected, message)
        self.worker.run(['--set', *selected, field, str(int(checked)), row['token']], saved)
