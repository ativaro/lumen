"""Browse registered actions and edit one action's complete set of global shortcuts."""
import ctypes
import sqlite3
from collections import Counter
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, SIGNAL
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)
from shiboken6 import getCppPointer, wrapInstance

from desktop_design import PAGE_MARGIN
from desktop_settings import SHORTCUTS
from lumen_i18n import tr
from settings_autostart import ApplicationPicker
from settings_process import SettingsProcess


def label(value):
    widget = QLabel(wordWrap=True)
    widget.setTextFormat(Qt.PlainText)
    widget.setText(value)
    return widget


def key_string(keys):
    return ' · '.join(QKeySequence(*seq).toString(QKeySequence.NativeText) for seq in keys)


def name(row):
    app, _, action = row['id']
    return SHORTCUTS.get(app, row['app'] or app) if action == '_launch' else row['label'] or action


def problem(reply):
    if reply.get('error') == 'conflict':
        return tr('Schon vergeben für „{0}“ ({1}). Wähle ein anderes Kürzel.', reply['action'], reply['app'])
    return tr({
        'changed': 'Die Belegung wurde inzwischen geändert. Öffne die Aktion erneut.',
        'missing': 'Die Aktion ist nicht mehr registriert.',
        'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
        'duplicate': 'Die Kombinationen für diese Aktion überschneiden sich.',
        'invalid': 'Diese Tastenkombination ist ungültig.',
        'app-defaults': 'Die Anwendung bringt eigene Aktionskürzel mit. Prüfe die vorhandenen Belegungen.',
    }.get(reply.get('error'), 'Globale Tastenkürzel sind momentan nicht verfügbar.'))


@lru_cache(maxsize=1)
def factory():
    library = ctypes.CDLL(str(Path(__file__).with_name('liblumenshortcutcapture.so')))
    make = library.lumen_shortcut_capture
    make.argtypes = [ctypes.c_void_p]
    make.restype = ctypes.c_void_p
    return make


class ShortcutEditor(QDialog):
    def __init__(self, parent, row, owner, *, new_application=False):
        super().__init__(parent)
        self.setWindowTitle(tr('Tastenkürzel bearbeiten'))
        self.setWindowModality(Qt.WindowModal)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.worker = SettingsProcess(self, 'lumen-shortcuts')
        self.request = dict(owner=owner, id=row['id'])
        self.new_application = new_application
        self.before = None
        self.defaults = []
        self.captures = []
        self.writing = False
        self.stale = False
        self.row = row
        self.note = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        title = label(name(row))
        title.setObjectName('heading')
        layout.addWidget(title)
        source = row['app'] or row['id'][0]
        layout.addWidget(label(row['id'][0] if source == title.text() else source))
        if new_application:
            layout.addWidget(label(tr('Wähle das Tastenfeld und drücke die gewünschte Tastenkombination.')))
        self.viewport = QScrollArea(widgetResizable=True)
        self.viewport.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        self.rows = QVBoxLayout(body)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setAlignment(Qt.AlignTop)
        self.viewport.setWidget(body)
        layout.addWidget(self.viewport, 1)
        buttons = QHBoxLayout()
        self.add = QPushButton(tr('Kürzel hinzufügen'))
        self.restore = QPushButton(tr('Standardbelegung'))
        for button in (self.add, self.restore):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.status = label('')
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = self.buttons.button(QDialogButtonBox.Save)
        self.save_button.setText(tr('Speichern'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        layout.addWidget(self.buttons)
        self.add.clicked.connect(lambda: self.append([], focus=True))
        self.restore.clicked.connect(lambda: self.populate(self.defaults))
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.controls()
        self.resize(max(self.sizeHint().width(), parent.width() // 2), self.sizeHint().height())
        if self.new_application:
            self.loaded({'keys': [], 'defaults': []})
            if self.captures:
                self.captures[0].setFocus(Qt.OtherFocusReason)
        else:
            self.worker.run(['--get'], self.loaded, payload=self.request)

    def append(self, seq, focus=False):
        host = self.rows.parentWidget()
        widget = wrapInstance(factory()(getCppPointer(host)[0]), QWidget)
        widget.setAccessibleName(tr('Tastenkombination {0}', len(self.captures) + 1))
        widget.setProperty('keySequence', QKeySequence(*seq))
        self.captures.append(widget)
        self.rows.addWidget(widget)
        QObject.connect(widget, SIGNAL('keySequenceChanged(QKeySequence)'), self.controls)
        QObject.connect(widget, SIGNAL('recordingChanged()'), self.controls)
        if focus:
            QTimer.singleShot(0, self, self.fit_captures)
            widget.setFocus(Qt.OtherFocusReason)
            self.viewport.ensureWidgetVisible(widget)
        self.controls()

    def fit_captures(self):
        self.layout().activate()
        self.rows.activate()
        extra = self.rows.sizeHint().height() - self.viewport.viewport().height()
        if extra > 0:
            height = min(self.screen().availableGeometry().height(),
                         self.parentWidget().window().size().height(), self.height() + extra)
            self.resize(self.width(), max(self.height(), height))

    def populate(self, keys):
        for widget in self.captures:
            self.rows.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self.captures = []
        for seq in keys or [[]]:
            self.append(seq)
        QTimer.singleShot(0, self, self.fit_captures)
        self.controls()

    def loaded(self, reply):
        if 'keys' not in reply:
            self.status.setText(problem(reply))
            return
        self.before = reply['keys']
        self.defaults = reply['defaults']
        try:
            self.populate(self.before)
        except (OSError, AttributeError):
            self.stale = True
            self.status.setText(tr('Die Tastenaufnahme konnte nicht geladen werden.'))
            self.controls()

    def keys(self):
        sequences = [w.property('keySequence') for w in self.captures]
        return sorted([s[i].toCombined() for i in range(s.count())] for s in sequences if s.count())

    def controls(self, *_):
        ready = self.before is not None and not self.writing and not self.stale
        recording = any(w.property('recording') for w in self.captures)
        keys = self.keys()
        self.add.setEnabled(ready and not recording and len(keys) == len(self.captures))
        self.restore.setEnabled(ready and not recording and keys != self.defaults)
        self.save_button.setEnabled(ready and not recording and keys != self.before)

    def reject(self):
        if not self.writing:
            super().reject()

    def save(self):
        if not self.save_button.isEnabled():
            return
        self.writing = True
        self.controls()
        self.rows.parentWidget().setEnabled(False)
        command = '--add-application' if self.new_application else '--save'
        self.worker.run([command], self.saved, payload=dict(self.request, before=self.before, keys=self.keys()))

    def saved(self, reply):
        self.writing = False
        if 'keys' not in reply:
            self.stale = reply.get('error') in ('missing', 'changed', 'app-defaults')
            self.status.setText(problem(reply))
            self.rows.parentWidget().setEnabled(not self.stale)
            self.controls()
            self.fit_captures()
            return
        try:
            from lumen_store import Store
            from lumen_history import record
            record(Store(), tr('Tastenkürzel geändert: {0}', name(self.row)), 'global-shortcut',
                   self.before, reply['keys'], self.row['id'])
        except (RuntimeError, OSError, sqlite3.Error):
            self.note = tr('Gespeichert. Der Eintrag im Verlauf ist fehlgeschlagen.')
        self.accept()


class GlobalShortcuts(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-shortcuts')
        self.editor = None
        self.owner = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(placeholderText=tr('Aktion, Anwendung oder Kürzel suchen …'))
        self.search.setAccessibleName(tr('Tastenkürzel suchen'))
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QTreeWidget()
        self.list.setAccessibleName(tr('Globale Tastenkürzel'))
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setHeaderLabels([tr('Aktion'), tr('Anwendung'), tr('Tastenkürzel')])
        self.list.header().setStretchLastSection(False)
        for i in range(3):
            self.list.header().setSectionResizeMode(i, QHeaderView.Interactive)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.setColumnWidth(1, 135)
        self.list.setColumnWidth(2, 160)
        layout.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        self.edit = QPushButton(tr('Kürzel bearbeiten …'))
        self.add_application = QPushButton(tr('Anwendung hinzufügen …'))
        self.reload = QPushButton(tr('Neu laden'))
        for btn in (self.edit, self.add_application, self.reload):
            btn.setAutoDefault(False)
            buttons.addWidget(btn)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.status = label('')
        layout.addWidget(self.status)
        self.search.textChanged.connect(self.filter)
        self.list.currentItemChanged.connect(self.controls)
        self.list.itemActivated.connect(self.open_editor)
        self.edit.clicked.connect(self.open_editor)
        self.add_application.clicked.connect(self.choose_application)
        self.reload.clicked.connect(self.load)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if self.editor is None:
            self.load()

    def load(self, _=False, *, message='', selected=None):
        self.list.setEnabled(False)
        self.reload.setEnabled(False)
        self.controls()
        self.worker.run(['--list'], lambda reply: self.receive(reply, message, selected))

    def receive(self, reply, message, selected=None):
        current = self.list.currentItem()
        reveal = selected is not None
        if selected is None and current:
            selected = current.data(0, Qt.UserRole)['id']
        self.owner = reply.get('owner', '')
        self.list.clear()
        rows = sorted(reply.get('rows', []), key=lambda r: (
            r['id'][0] not in SHORTCUTS, (r['app'] or r['id'][0]).casefold(), name(r).casefold()))
        launches = Counter(name(row) for row in rows if row['id'][2] == '_launch')
        for row in rows:
            app, context, action = row['id']
            group = row['app'] or app
            if action == '_launch' and launches[name(row)] > 1:
                group = app
            if context != 'default':
                group += ' · ' + (row['scope'] or context)
            titles = [name(row), group, key_string(row['keys']) or '—']
            item = QTreeWidgetItem(titles)
            item.setData(0, Qt.UserRole, row)
            for column, title in enumerate(titles):
                item.setToolTip(column, title)
            self.list.addTopLevelItem(item)
            if row['id'] == selected:
                self.list.setCurrentItem(item)
        self.list.setEnabled(bool(self.owner))
        self.reload.setEnabled(True)
        item = self.list.currentItem()
        term = self.search.text().strip().casefold()
        reveal = reveal and item is not None and item.data(0, Qt.UserRole)['id'] == selected
        if reveal and not self.matches(item, term):
            self.search.clear()
        self.filter()
        if reveal:
            self.list.setFocus(Qt.OtherFocusReason)
            self.list.scrollToItem(item)
        if not self.owner:
            self.status.setText(problem(reply))
        elif message:
            self.status.setText(message)

    @staticmethod
    def matches(item, term):
        app_id = item.data(0, Qt.UserRole)['id'][0]
        return term in app_id.casefold() or any(term in item.text(c).casefold() for c in range(3))

    def filter(self):
        term = self.search.text().strip().casefold()
        first = None
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            hidden = not self.matches(item, term)
            item.setHidden(hidden)
            if first is None and not hidden:
                first = item
        current = self.list.currentItem()
        if not current or current.isHidden():
            self.list.setCurrentItem(first)
        self.status.setText(tr('Keine passenden Aktionen.') if first is None and self.owner else '')
        self.controls()

    def controls(self, *_):
        item = self.list.currentItem()
        self.edit.setEnabled(bool(self.list.isEnabled() and item and not item.isHidden() and self.editor is None))
        self.add_application.setEnabled(bool(self.owner and self.list.isEnabled() and self.editor is None))

    def choose_application(self):
        if not self.add_application.isEnabled():
            return
        picker = ApplicationPicker([], self)
        self.editor = picker
        self.controls()
        picker.setWindowTitle(tr('Anwendung hinzufügen'))
        picker.setAttribute(Qt.WA_DeleteOnClose)
        picker.layout().setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        picker.buttons.button(QDialogButtonBox.Ok).setText(tr('Kürzel festlegen …'))
        picker.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        search = picker.search
        search.setClearButtonEnabled(True)
        status = label(tr('Programme werden geladen …'))
        picker.layout().insertWidget(picker.layout().indexOf(picker.buttons), status)
        catalogue = {}

        def feedback():
            if catalogue:
                status.setText('' if picker.list.count() else tr('Keine passenden Anwendungen.'))
                status.setVisible(bool(status.text()))

        def loaded(reply):
            if self.editor is not picker:
                return
            if not reply.get('owner') or 'apps' not in reply:
                status.setText(tr('Programme konnten nicht geladen werden.'))
                return
            if reply['owner'] != self.owner:
                status.setText(problem({'error': 'changed'}))
                return
            catalogue.update((app['id'], app) for app in reply['apps'])
            if not catalogue:
                status.setText(tr('Keine passenden Anwendungen.'))
                return
            names = Counter(app['name'] for app in catalogue.values())
            picker.apps = sorted((app if names[app['name']] == 1 else
                                  dict(app, name=f"{app['name']} · {app['id']}")
                                  for app in catalogue.values()), key=lambda app: app['name'].casefold())
            picker.filter(search.text())
            feedback()

        def chosen(result):
            if self.editor is not picker:
                return
            self.editor = None
            self.controls()
            item = picker.list.currentItem()
            if result != QDialog.Accepted or item is None:
                return
            app = catalogue[item.data(Qt.UserRole)['id']]
            key = [app['id'], 'default', '_launch']
            for index in range(self.list.topLevelItemCount()):
                row = self.list.topLevelItem(index).data(0, Qt.UserRole)
                if row['id'] == key:
                    self.edit_row(row, from_picker=True)
                    return
            self.edit_row({'id': key, 'app': app['name'], 'label': app['name']},
                          new_application=True, from_picker=True)

        search.textChanged.connect(feedback)
        picker.finished.connect(chosen)
        picker.open()
        worker = SettingsProcess(picker, 'lumen-shortcuts')
        worker.run(['--applications'], loaded)

    def open_editor(self, *_):
        if not self.edit.isEnabled():
            return
        self.edit_row(self.list.currentItem().data(0, Qt.UserRole))

    def edit_row(self, row, *, new_application=False, from_picker=False):
        self.editor = ShortcutEditor(self, row, self.owner, new_application=new_application)
        self.controls()
        self.editor.finished.connect(lambda result: self.closed(result, from_picker))
        self.editor.open()

    def closed(self, result, from_picker=False):
        note = self.editor.note
        selected = self.editor.row['id'] if from_picker and result else None
        self.editor = None
        if selected is not None:
            self.search.setFocus(Qt.OtherFocusReason)
        self.load(message=(note or tr('Tastenkürzel gespeichert.')) if result else '', selected=selected)
