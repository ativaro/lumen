"""Standard application selection in the existing desktop settings."""

from PySide6.QtCore import QMimeDatabase, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class DefaultApps(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-default-apps')
        self.writing = False
        self.pending_folder = ''
        self.token = ''
        self.current = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.role = QComboBox()
        for title, key in [(tr('Weblinks'), 'browser'), (tr('E-Mail-Links'), 'x-scheme-handler/mailto'),
                           (tr('Ordner'), 'inode/directory'), (tr('PDF-Dokumente'), 'application/pdf'),
                           (tr('Textdateien'), 'text/plain'), (tr('Bilder'), 'images'), (tr('Musik'), 'music'),
                           (tr('Videos'), 'video'), (tr('Archive'), 'archives'), (tr('Kalenderdateien'), 'text/calendar'),
                           (tr('Telefonnummern'), 'x-scheme-handler/tel'), (tr('Kartenlinks'), 'x-scheme-handler/geo'),
                           (tr('Terminal'), 'terminal'), (tr('Anderer Dateityp …'), 'custom')]:
            self.role.addItem(title, key)
        form.addRow(tr('Öffnen von'), self.role)
        self.custom = QLineEdit()
        self.custom.setPlaceholderText(tr('Dateiendung oder MIME-Typ, z. B. .epub'))
        self.custom.setAccessibleName(tr('Dateityp'))
        self.custom.setClearButtonEnabled(True)
        form.addRow('', self.custom)
        self.custom.hide()
        layout.addLayout(form)
        self.description = QLabel()
        self.description.setTextFormat(Qt.PlainText)
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.apps = QListWidget()
        self.apps.setAccessibleName(tr('Passende Programme'))
        self.apps.setAlternatingRowColors(False)
        layout.addWidget(self.apps, 1)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Als Standard festlegen'))
        self.apply.setAutoDefault(False)
        self.apply.setEnabled(False)
        self.apply.clicked.connect(self.save)
        actions.addWidget(self.apply)
        actions.addStretch()
        self.reload = QPushButton(tr('Aktualisieren'))
        self.reload.setAutoDefault(False)
        self.reload.clicked.connect(self.load)
        actions.addWidget(self.reload)
        layout.addLayout(actions)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.delay = QTimer(self, singleShot=True, interval=180)
        self.delay.timeout.connect(self.load)
        self.role.currentIndexChanged.connect(self.role_changed)
        self.custom.textChanged.connect(self.typing)
        self.apps.currentItemChanged.connect(self.selection_changed)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.writing:
            self.load()

    def role_changed(self):
        custom = self.role.currentData() == 'custom'
        self.custom.setVisible(custom)
        if custom:
            self.custom.setFocus()
        self.load()

    def typing(self):
        self.clear_read()
        self.delay.start()

    def key(self):
        if self.role.currentData() != 'custom':
            return self.role.currentData()
        value = self.custom.text().strip().lower()
        db = QMimeDatabase()
        if '/' in value:
            mime = db.mimeTypeForName(value)
        elif value.strip('.') and not any(c.isspace() for c in value):
            mime = db.mimeTypeForFile('example.' + value.lstrip('.'), QMimeDatabase.MatchExtension)
        else:
            return ''
        return mime.name() if mime.isValid() and not mime.isDefault() else ''

    def clear_read(self):
        if not self.writing:
            self.worker.cancel()
        self.token = ''
        self.apps.clear()
        self.current.clear()
        self.apply.setEnabled(False)
        self.description.clear()
        self.message.clear()

    def load(self, checked=False, *, expected='', notice=''):
        if self.writing: return
        self.delay.stop()
        self.clear_read()
        key = self.key()
        if not key:
            if self.custom.text().strip(): self.message.setText(tr('Dieser Dateityp ist nicht bekannt.'))
            return
        self.message.setText(tr('Programme werden geladen …'))

        def loaded(data):
            if not data.get('token') or not data.get('current'):
                self.message.setText(tr('Die Programmzuordnungen konnten nicht gelesen werden.'))
                return
            self.token = data['token']
            state = data['current']
            self.current = {entry['id'] for entry in state}
            mixed = len(self.current) > 1
            names = [entry['type'].removeprefix('x-scheme-handler/') for entry in state]
            if key == 'terminal':
                summary = tr('Terminalfenster')
            elif key == 'inode/directory':
                summary = tr('Mit Lumen Files als Ordnerstandard wechselt auch der Dateidialog kompatibler Apps beim nächsten Portalstart. Eine eigene Dialogwahl hat Vorrang.')
            else:
                summary = ', '.join(names) if not mixed else ' · '.join(
                    f"{name} → {entry['name'] or tr('Kein Standard')}" for name, entry in zip(names, state))
            self.description.setText(summary)
            for app in sorted(data['choices'], key=lambda row: row['name'].casefold()):
                active = self.current == {app['id']}
                item = QListWidgetItem(QIcon.fromTheme(app['icon']), app['name'] + (' · ' + tr('Standard') if active else ''))
                item.setData(Qt.UserRole, app['id'])
                item.setToolTip(app['id'])
                self.apps.addItem(item)
                if active: self.apps.setCurrentItem(item)
            if expected and self.current != {expected}:
                status = tr('Die wirksame Zuordnung weicht ab. Prüfe die aktuelle Auswahl.')
            elif key == 'inode/directory' and self.pending_folder and self.current == {self.pending_folder}:
                self.description.setText(tr('Ordnerstandard gespeichert. Die Dateiauswahl konnte nicht umgestellt werden. Versuche es erneut.'))
                status = ''
            elif expected:
                status = tr('Standardprogramm gespeichert.')
            elif notice:
                status = notice
            elif not self.apps.count():
                status = tr('Kein installiertes Programm meldet Unterstützung für diese Auswahl.')
            elif not mixed and self.apps.currentItem() is None:
                status = state[0]['name'] or tr('Kein Standard')
            else:
                status = ''
            self.message.setText(status)
            self.selection_changed()
        self.worker.run(['--list', key], loaded)

    def selection_changed(self, *_):
        item = self.apps.currentItem()
        selected = item.data(Qt.UserRole) if item else ''
        same = self.current == {selected}
        adjust_picker = self.role.currentData() == 'inode/directory' and same
        label = tr('Als Standard festlegen')
        if adjust_picker:
            label = tr('Erneut versuchen') if self.pending_folder == selected else tr('Dateiauswahl abgleichen')
        self.apply.setText(label)
        self.apply.setEnabled(bool(not self.writing and self.token and selected and (not same or adjust_picker)))

    def save(self):
        if not self.apply.isEnabled(): return
        selected = self.apps.currentItem().data(Qt.UserRole)
        self.writing = True
        for widget in (self.role, self.custom, self.apps, self.apply, self.reload): widget.setEnabled(False)
        self.message.setText(tr('Zuordnung wird gespeichert …'))

        def saved(result):
            self.writing = False
            if self.key() == 'inode/directory' and result.get('saved'):
                self.pending_folder = selected if result.get('fileIntegrationPending') else ''
            for widget in (self.role, self.custom, self.apps, self.reload): widget.setEnabled(True)
            errors = {'busy': tr('Eine weitere Änderung läuft. Versuche es erneut.'),
                      'changed': tr('Die Zuordnung wurde inzwischen geändert. Wähle das gewünschte Programm erneut.'),
                      'missing': tr('Das gewählte Programm ist für diese Auswahl nicht mehr verfügbar.')}
            self.load(expected=selected if result.get('saved') else '',
                      notice=errors.get(result.get('error'), tr('Die Zuordnung konnte nicht gespeichert werden.')))
        self.worker.run(['--set', self.key(), selected, self.token], saved)
