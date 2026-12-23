"""Manage personal scripts for each desktop session phase."""
from pathlib import Path

from lumen_file_picker import choose_local_path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from desktop_design import FlowRow
from lumen_i18n import tr
from settings_process import SettingsProcess


class SessionScripts(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.apps = SettingsProcess(self, 'lumen-autostart')
        self.hooks = SettingsProcess(self, 'lumen-session-scripts')
        self.busy = self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.phase = QComboBox()
        for title, value in [(tr('Bei der Anmeldung'), 'login'), (tr('Bei der Abmeldung'), 'shutdown'),
                             (tr('Vor dem Sitzungsstart'), 'env')]:
            self.phase.addItem(title, value)
        bar = QHBoxLayout()
        label = QLabel(tr('Zeitpunkt'))
        label.setBuddy(self.phase)
        bar.addWidget(label)
        bar.addWidget(self.phase)
        bar.addStretch()
        layout.addLayout(bar)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.list = QListWidget()
        self.list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.list.setMinimumHeight(self.list.minimumSizeHint().height())
        self.list.setAccessibleName(tr('Sitzungsskripte'))
        layout.addWidget(self.list, 1)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.detail)
        actions = FlowRow()
        layout.addLayout(actions)
        self.add = QPushButton(tr('Skript hinzufügen …'))
        self.switch = QPushButton()
        self.remove = QPushButton(tr('Austragen …'))
        self.reload = QPushButton(tr('Aktualisieren'))
        for button in (self.add, self.switch, self.remove, self.reload):
            button.setAutoDefault(False)
            actions.addWidget(button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.phase.currentIndexChanged.connect(self.load)
        self.list.currentItemChanged.connect(self.selection)
        self.add.clicked.connect(self.choose)
        self.switch.clicked.connect(self.toggle)
        self.remove.clicked.connect(self.unregister)
        self.reload.clicked.connect(self.load)
        self.selection()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy:
            self.load()

    def current(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else {}

    def selection(self):
        row = self.current()
        self.detail.setText(row.get('path', ''))
        self.switch.setVisible(self.phase.currentData() == 'login' and bool(row))
        self.switch.setText(tr('Ausschalten') if row.get('enabled') else tr('Einschalten'))
        self.switch.setEnabled(bool(row.get('canToggle')) and not self.busy)
        self.remove.setEnabled(bool(row.get('canRemove')) and not self.busy)

    def set_busy(self, value):
        self.busy = value
        for control in (self.phase, self.list, self.add, self.reload):
            control.setEnabled(not value)
        self.selection()

    def run(self, op, args, callback):
        phase = self.phase.currentData()
        if phase == 'login':
            self.apps.run(['--add-script' if op == '--add' else op, *args], callback)
        else:
            self.hooks.run([op, phase, *args], callback)

    def load(self, *_, selected='', notice='', verify=None):
        if self.busy:
            return
        phase = self.phase.currentData()
        self.hint.setText({
            'login': tr('Diese Skripte starten nach deiner Anmeldung.'),
            'shutdown': tr('Diese Skripte laufen beim Abmelden, Neustarten und Ausschalten.'),
            'env': tr('Diese Shellskripte setzen Umgebungsvariablen vor dem Start der Sitzung.'),
        }[phase])
        self.set_busy(True)
        selected = selected or self.current().get('id')
        def loaded(reply):
            self.list.clear()
            rows = reply.get('entries', [])
            if phase == 'login':
                rows = [r for r in rows if r.get('script')]
            for row in sorted(rows, key=lambda r: r['name'].casefold()):
                title = row['name']
                if row.get('unsupported'):
                    title += ' · ' + tr('Pfad nicht unterstützt')
                elif row.get('missing') or row.get('reason') in ('unavailable', 'other-desktop'):
                    title += ' · ' + tr('Nicht verfügbar')
                elif row.get('enabled') is False:
                    title += ' · ' + tr('Aus')
                item = QListWidgetItem(title, self.list)
                item.setData(Qt.UserRole, row)
                item.setToolTip(row['path'])
                if row['id'] == selected:
                    self.list.setCurrentItem(item)
            if rows and not self.list.currentItem():
                self.list.setCurrentRow(0)
            self.set_busy(False)
            if 'entries' not in reply:
                notice_text = tr('Skripte konnten nicht gelesen werden.')
            elif verify and not verify(next((r for r in rows if r['id'] == selected), {})):
                notice_text = tr('Der Eintrag wurde erneut geändert. Prüfe den aktuellen Stand.')
            else:
                notice_text = notice or ('' if rows else tr('Für diesen Zeitpunkt sind keine persönlichen Skripte eingetragen.'))
            self.status.setText(notice_text)
        self.run('--list', [], loaded)

    def confirm(self, message):
        dialog = QMessageBox(QMessageBox.Question, tr('Sitzungsskripte'), '',
                             QMessageBox.Yes | QMessageBox.No, self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(message)
        dialog.setDefaultButton(QMessageBox.No)
        return dialog.exec() == QMessageBox.Yes

    def choose(self):
        phase = self.phase.currentData()
        file = choose_local_path(self, tr('Lokales Skript auswählen'), str(Path.home()),
                                 tr('Shellskripte (*.sh)') if phase == 'env' else '')
        if file and self.confirm(tr('„{0}“ für „{1}“ eintragen?', file, self.phase.currentText())):
            self.change('--add', [file])

    def unregister(self):
        row = self.current()
        if not row.get('canRemove'):
            return
        if row.get('retain'):
            msg = tr('„{0}“ austragen und die Skriptdatei hier aufbewahren?\n{1}', row['name'], row['retain'])
        elif row.get('inherited'):
            msg = tr('Persönlichen Eintrag für „{0}“ entfernen und die Systemvorgabe verwenden?', row['name'])
        else:
            msg = tr('„{0}“ austragen? Die verknüpfte Datei bleibt erhalten.', row['name'])
        if self.confirm(msg):
            args = [row['id'], row['token']]
            if self.phase.currentData() != 'login':
                args.append(row.get('retain') or '')
            self.change('--remove', args)

    def toggle(self):
        row = self.current()
        if row.get('canToggle'):
            self.change('--disable' if row['enabled'] else '--enable', [row['id'], row['token']])

    def change(self, op, args):
        self.writing = True
        self.set_busy(True)
        def saved(reply):
            self.writing = False
            self.set_busy(False)
            if reply.get('retained'):
                notice = tr('Skript aufbewahrt unter {0}', reply['retained'])
            elif reply.get('reloadPending'):
                notice = tr('Gespeichert. Der Sitzungsmanager konnte die Startliste noch nicht neu laden.')
            elif reply.get('saved'):
                notice = tr('Ausgetragen.') if op == '--remove' else tr('Gespeichert.')
            else:
                errors = {'exists': tr('Dieses Skript oder ein gleichnamiger Eintrag ist bereits registriert.'),
                          'changed': tr('Der Eintrag wurde erneut geändert. Prüfe den aktuellen Stand.'),
                          'executable': (tr('Wähle eine lesbare Shellskriptdatei.') if self.phase.currentData() == 'env'
                                         else tr('Wähle eine ausführbare Datei.')),
                          'login-path': tr('Der Anmeldedienst unterstützt diesen Pfad nicht. Wähle eine Datei ohne Dollarzeichen, Backtick, Rückstrich oder Steuerzeichen im Pfad.'),
                          'config-path': tr('Der Sitzungslader unterstützt diesen Konfigurationspfad nicht.'),
                          'name': tr('Dieser Dateiname ist für den gewählten Zeitpunkt ungeeignet.')}
                notice = errors.get(reply.get('error'), tr('Die Autostart-Einstellung konnte nicht gespeichert werden.'))
            def verified(row):
                if op == '--remove':
                    return not row
                if op in ('--enable', '--disable'):
                    return bool(row) and row.get('enabled') == (op == '--enable')
                return bool(row)
            self.load(selected=reply.get('id') or args[0], notice=notice,
                      verify=verified if reply.get('saved') else None)
        self.run(op, args, saved)
