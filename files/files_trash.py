"""Browse deleted folders, inspect, recover and permanently delete entries through Lumen Files."""
import json
from pathlib import Path
from urllib.parse import quote, unquote

from PySide6.QtCore import QDateTime, QLocale, Qt, QProcess
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from lumen_file_picker import choose_local_path
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from files_reveal import normalize_place
from lumen_i18n import tr, worker_process
from lumen_launch import executable


def trash_command(parent, args, callback, data=None):
    proc = worker_process(parent)

    def done(code):
        out = bytes(proc.readAllStandardOutput())
        error = bytes(proc.readAllStandardError()).decode(errors='replace').strip()
        proc.deleteLater()
        callback(code, out, error or tr('Papierkorb ist nicht erreichbar.'))

    proc.finished.connect(lambda code, state: done(code if state == QProcess.NormalExit else 1))
    proc.errorOccurred.connect(lambda error: done(1) if error == QProcess.FailedToStart else None)
    try:
        program = executable('lumen-trash')
    except OSError:
        proc.deleteLater()
        raise
    proc.start(program, args)
    if data is not None:
        proc.write(data)
        proc.closeWriteChannel()
    return proc


def date_text(row):
    date = QDateTime.fromString(row.get('deleted', ''), Qt.ISODate)
    return QLocale().toString(date, QLocale.ShortFormat) if date.isValid() else '—'


def trash_details(parent, rows, after=None):
    view = QDialog(parent)
    view.setAttribute(Qt.WA_DeleteOnClose)
    view.setWindowTitle(tr('Eigenschaften'))
    view.resize(560, 300)
    layout = QVBoxLayout(view)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.setSpacing(12)
    names = QComboBox() if len(rows) > 1 else QLabel()
    if isinstance(names, QComboBox):
        names.setAccessibleName(tr('Gelöschte Dateien'))
    else:
        names.setObjectName('heading')
        names.setTextFormat(Qt.PlainText)
        names.setWordWrap(True)
    layout.addWidget(names)
    form = QFormLayout()
    layout.addLayout(form)
    labels = []
    for key in ('Ursprünglicher Ort', 'Typ', 'Größe', 'Gelöscht am'):
        value = QLabel()
        value.setTextFormat(Qt.PlainText)
        value.setWordWrap(True)
        value.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        form.addRow(tr(key), value)
        labels.append(value)
    layout.addStretch()
    close = QDialogButtonBox(QDialogButtonBox.Close)
    close.rejected.connect(view.reject)
    layout.addWidget(close)
    kinds = {'root': tr('Papierkorb'), 'folder': tr('Ordner'), 'file': tr('Datei'), 'link': tr('Verknüpfung')}
    def show(index):
        row = rows[index]
        size = QLocale().formattedDataSize(row['size']) if row['kind'] == 'file' and row['size'] >= 0 else '—'
        for label, text in zip(labels, (row['path'], kinds.get(row['kind'], tr('Sonstige')), size, date_text(row))):
            label.setText(text)
    titles = [tr('Papierkorb') if row['kind'] == 'root' else Path(row['path']).name for row in rows]
    if isinstance(names, QComboBox):
        names.addItems(titles)
        for i, row in enumerate(rows):
            names.setItemData(i, row['path'], Qt.ToolTipRole)
        names.currentIndexChanged.connect(show)
    else:
        names.setText(titles[0])
    show(0)
    if after:
        view.finished.connect(lambda _: after())
    view.open()


def inspect_trash(window, urls, after=None):
    def finish(code, data, reason):
        if code:
            window.error(tr('Eintrag nicht mehr verfügbar.'), reason)
            return
        try:
            rows = json.loads(data)
            if len(rows) != len(urls):
                raise ValueError()
            trash_details(window, rows, after)
        except (ValueError, KeyError, TypeError):
            window.error(tr('Papierkorb konnte nicht gelesen werden.'))
    try:
        trash_command(window, ['inspect', *urls], finish)
    except OSError as error:
        window.error(str(error))


def confirm_delete(parent, rows):
    """The one confirmation before entries are gone for good: how many and which. „Abbrechen“ has the focus."""
    names = [Path(row['path']).name for row in rows]
    box = QDialog(parent)
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.setWindowTitle(tr('Endgültig löschen'))
    box.resize(480, 180 if len(rows) == 1 else 380)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.setSpacing(12)
    heading = QLabel()
    heading.setObjectName('heading')
    heading.setTextFormat(Qt.PlainText)
    heading.setWordWrap(True)
    heading.setText(tr('{0} Einträge endgültig löschen?', len(rows)) if len(rows) > 1 else tr(
        '„{0}“ endgültig löschen?', heading.fontMetrics().elidedText(names[0], Qt.ElideMiddle, 260)))
    layout.addWidget(heading)
    warning = QLabel(tr('Das lässt sich nicht zurücknehmen.'))
    warning.setWordWrap(True)
    layout.addWidget(warning)
    listing = QListWidget()
    listing.setAccessibleName(tr('Gelöschte Dateien'))
    listing.setTextElideMode(Qt.ElideMiddle)
    listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    listing.addItems(names)
    for i, row in enumerate(rows):
        listing.item(i).setToolTip(row['path'])
    layout.addWidget(listing, 1)
    buttons = QDialogButtonBox()
    cancel = buttons.addButton(tr('Abbrechen'), QDialogButtonBox.RejectRole)
    accept = buttons.addButton(tr('Endgültig löschen'), QDialogButtonBox.AcceptRole)
    accept.setObjectName('danger')
    accept.setAutoDefault(False)
    cancel.setDefault(True)
    buttons.accepted.connect(box.accept)
    buttons.rejected.connect(box.reject)
    layout.addWidget(buttons)
    cancel.setFocus()
    return box


class TrashDialog(QDialog):
    def __init__(self, parent, location='trash:/', names=()):
        super().__init__(parent)
        self.resize(740, 490)
        self.proc = None
        self.location = normalize_place(location)
        self.pending = set(names)
        self.omitted = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        head = QHBoxLayout()
        self.up = QPushButton(QIcon.fromTheme('go-up'), '')
        self.up.setAccessibleName(tr('Übergeordneter Ordner'))
        self.up.setToolTip(self.up.accessibleName() + ' (Alt+↑)')
        self.up.clicked.connect(self.go_up)
        head.addWidget(self.up)
        self.title = QLabel()
        self.title.setObjectName('heading')
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        head.addWidget(self.title, 1)
        self.empty_trash = QPushButton(tr('Papierkorb leeren'))
        self.empty_trash.setObjectName('danger')
        self.empty_trash.clicked.connect(lambda: self.ask_delete(self.all_rows()))
        head.addWidget(self.empty_trash)
        self.reload = QPushButton(QIcon.fromTheme('view-refresh'), '')
        self.reload.setAccessibleName(tr('Aktualisieren'))
        self.reload.setToolTip(self.reload.accessibleName() + ' (F5)')
        self.reload.clicked.connect(lambda: self.refresh())
        head.addWidget(self.reload)
        layout.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Name oder Herkunftsordner suchen'))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QTreeWidget()
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setHeaderLabels([tr('Name'), tr('Herkunftsordner'), tr('Gelöscht am')])
        self.list.header().setStretchLastSection(False)
        for col in (0, 1):
            self.list.header().setSectionResizeMode(col, QHeaderView.Stretch)
        self.list.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.list.setAccessibleName(tr('Gelöschte Dateien'))
        layout.addWidget(self.list)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.open_folder = QPushButton(tr('Ordner öffnen'))
        self.properties = QPushButton(tr('Eigenschaften'))
        self.restore = QPushButton(tr('Wiederherstellen'))
        self.copy = QPushButton(tr('Kopie speichern …'))
        self.delete = QPushButton(tr('Endgültig löschen'))
        self.delete.setObjectName('danger')
        for button in (self.open_folder, self.properties, self.restore, self.copy, self.delete):
            buttons.addButton(button, QDialogButtonBox.ActionRole)
        for button in [*buttons.buttons(), self.up, self.reload, self.empty_trash]:
            button.setAutoDefault(False)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self.filter)
        self.list.itemSelectionChanged.connect(self.selection_changed)
        self.list.itemActivated.connect(self.activate)
        self.open_folder.clicked.connect(self.open_selected_folder)
        self.properties.clicked.connect(self.details)
        self.restore.clicked.connect(self.restore_selected)
        self.copy.clicked.connect(self.save_copy)
        self.delete.clicked.connect(lambda: self.ask_delete(self.rows()))
        QShortcut(QKeySequence('Alt+Up'), self, activated=self.go_up)
        QShortcut(QKeySequence.Refresh, self, activated=lambda: self.refresh())
        QShortcut(QKeySequence.Find, self, activated=self.search.setFocus)
        self.refresh()

    def rows(self):
        return [item.data(0, Qt.UserRole) for item in self.list.selectedItems() if not item.isHidden()]

    def all_rows(self):
        return [self.list.topLevelItem(i).data(0, Qt.UserRole) for i in range(self.list.topLevelItemCount())]

    def selection_changed(self):
        rows = self.rows()
        one = rows[0] if len(rows) == 1 and self.proc is None else {}
        self.open_folder.setEnabled(one.get('kind') == 'folder')
        self.properties.setEnabled(bool(rows) and self.proc is None)
        self.restore.setEnabled(bool(one))
        self.copy.setEnabled(one.get('kind') == 'file')
        self.up.setEnabled(self.proc is None)
        self.reload.setEnabled(self.proc is None)
        self.delete.setEnabled(bool(rows) and self.proc is None)
        self.empty_trash.setEnabled(self.location == 'trash:/' and bool(self.list.topLevelItemCount())
                                    and self.proc is None)

    def run(self, arguments, finished, data=None):
        def done(code, data, reason):
            self.proc = None
            self.list.setEnabled(True)
            self.search.setEnabled(True)
            self.selection_changed()
            # A broken deletion may have removed part: its caller reads the list again.
            if code not in (0, 3, 4) and arguments[0] != 'delete':
                self.status.setText(reason)
            else:
                finished(code, data)
            if arguments[0] == 'save-copy' and self.pending:
                self.request_selection(self.pending)
        try:
            self.proc = trash_command(self, arguments, done, data)
        except OSError as error:
            self.status.setText(str(error))
            return
        self.list.setEnabled(False)
        self.search.setEnabled(False)
        self.selection_changed()

    def refresh(self, message=''):
        if self.proc:
            return
        if not self.pending:
            self.pending.update(row['id'] for row in self.rows())
        self.list.clear()
        root = self.location == 'trash:/'
        part = unquote(self.location.rsplit('/', 1)[-1])
        if self.location.count('/') == 1:
            part = part.partition('-')[2]
        title = tr('Papierkorb') if root else part
        self.setWindowTitle(tr('Papierkorb') if root else title + ' · ' + tr('Papierkorb'))
        self.title.setText(title)
        self.up.setVisible(not root)
        self.restore.setVisible(root)
        self.copy.setVisible(not root)
        self.delete.setVisible(root)
        self.empty_trash.setVisible(root)
        self.status.setText(tr('Papierkorb wird geladen …'))
        def loaded(code, data):
            if code:
                self.status.setText(tr('Eintrag nicht mehr verfügbar.'))
                return
            try:
                listing = json.loads(data)
                self.omitted = 0 if root else listing['omitted']
                rows = listing if root else listing['rows']
                if root:
                    rows.sort(key=lambda row: row['deleted'], reverse=True)
                else:
                    rows.sort(key=lambda row: (row['kind'] != 'folder', row['id'].casefold()))
                for row in rows:
                    path = Path(row['path'])
                    parent = path.parent
                    where = str(Path('~') / parent.relative_to(Path.home())) if parent.is_relative_to(Path.home()) else str(parent)
                    item = QTreeWidgetItem([path.name, where, date_text(row)])
                    item.setData(0, Qt.UserRole, row)
                    icon = {'folder': 'folder', 'link': 'emblem-symbolic-link'}.get(row['kind'], 'text-x-generic')
                    item.setIcon(0, QIcon.fromTheme(icon))
                    item.setToolTip(0, str(path))
                    item.setToolTip(1, str(parent))
                    self.list.addTopLevelItem(item)
            except (ValueError, KeyError, TypeError):
                self.status.setText(tr('Papierkorb konnte nicht gelesen werden.'))
                return
            self.filter()
            self.selection_changed()
            self.request_selection(self.pending)
            if message:
                self.status.setText(message)
        self.run(['list'] if root else ['children', self.location], loaded)

    def request_selection(self, names):
        self.pending = set(names)
        if self.proc or not self.pending:
            return
        self.search.clear()
        self.list.clearSelection()
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            if item.data(0, Qt.UserRole)['id'] in self.pending:
                item.setSelected(True)
                self.list.scrollToItem(item)
        if len(self.list.selectedItems()) != len(self.pending):
            self.status.setText(tr('Eintrag nicht mehr verfügbar.'))
        self.pending.clear()

    def filter(self):
        term = self.search.text().casefold().strip()
        hits = 0
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            hidden = term not in (item.text(0) + ' ' + item.data(0, Qt.UserRole)['path']).casefold()
            if hidden:
                item.setSelected(False)
            item.setHidden(hidden)
            hits += not hidden
        empty = tr('Der Papierkorb ist leer.') if self.location == 'trash:/' else tr('Der Ordner ist leer.')
        message = '' if hits else tr('Keine Treffer') if term else empty
        if self.omitted:
            message = tr('Einträge mit nicht lesbarem Dateinamen: {0}', self.omitted)
        self.status.setText(message)

    def visit(self, url, names=()):
        if not self.proc:
            self.list.clearSelection()
            self.pending = set(names)
            self.location = normalize_place(url)
            self.search.clear()
            self.refresh()
            self.list.setFocus()

    def child_url(self, row):
        return self.location.rstrip('/') + '/' + quote(row['id'], safe='')

    def activate(self, item, column=0):
        if item is not None and not self.proc:
            row = item.data(0, Qt.UserRole)
            if row['kind'] == 'folder':
                self.visit(self.child_url(row))
            else:
                trash_details(self, [row])

    def open_selected_folder(self):
        rows = self.rows()
        if len(rows) == 1 and rows[0]['kind'] == 'folder':
            self.visit(self.child_url(rows[0]))

    def go_up(self):
        if self.location != 'trash:/':
            parent, _, member = self.location.rpartition('/')
            self.visit(parent, [unquote(member)])

    def details(self):
        if self.rows():
            trash_details(self, self.rows())

    def save_copy(self):
        rows = self.rows()
        if self.proc or len(rows) != 1 or rows[0]['kind'] != 'file' or self.location == 'trash:/':
            return
        row = rows[0]
        target = choose_local_path(self, tr('Kopie speichern …'), str(Path.home() / row['id']),
                                                mode='save', confirm_overwrite=False)
        if target:
            def copied(code, _):
                self.status.setText(tr('Kopie gespeichert.') if code == 0 else tr('Name bereits vorhanden') if code == 4
                                    else tr('Der Eintrag hat sich geändert. Bitte erneut auswählen.'))
            self.run(['save-copy', self.child_url(row), row['identity'], target], copied)

    def restore_selected(self, checked=False, name=None):
        items = self.list.selectedItems()
        if self.proc or len(items) != 1 or self.location != 'trash:/':
            return
        row = items[0].data(0, Qt.UserRole)
        self.status.setText(tr('Datei wird wiederhergestellt …'))
        def restored(code, _):
            if code == 4:
                alternative, ok = QInputDialog.getText(self, tr('Name bereits vorhanden'),
                    tr('Unter welchem Namen möchtest du die Datei wiederherstellen?'),
                    text=name or Path(row['path']).name)
                if ok and alternative and alternative not in ('.', '..') and '/' not in alternative:
                    self.restore_selected(name=alternative)
                else:
                    self.filter()
            else:
                self.refresh(tr('Wiederhergestellt.') if code == 0 else tr('Der Eintrag hat sich geändert. Bitte erneut auswählen.'))
        self.run(['restore', row['id'], row['path'], row['deleted']] + ([name] if name else []), restored)

    def ask_delete(self, rows):
        """Deletes exactly these rows, as the confirmation names them; what arrives in the meantime stays."""
        if self.proc or not rows or self.location != 'trash:/':
            return
        box = confirm_delete(self, rows)
        box.accepted.connect(lambda: self.delete_entries(rows))
        box.open()

    def delete_entries(self, rows):
        if self.proc:
            return
        def deleted(code, data):
            try:
                if code:
                    raise ValueError()
                stays = set(json.loads(data))
                names = [Path(row['path']).name for row in rows if row['id'] in stays]
                message = tr('Endgültig gelöscht: {0}', len(rows) - len(names))
                if names:
                    message += '\n' + (tr('Nicht oder nur zum Teil gelöscht: {0}', ', '.join(names)) if len(names) < 5 else
                                       tr('Nicht oder nur zum Teil gelöscht: {0} und {1} weitere', ', '.join(names[:3]), len(names) - 3))
            except (ValueError, TypeError):
                message = tr('Das Löschen wurde unterbrochen. Die Liste zeigt, was noch im Papierkorb ist.')
            self.list.clearSelection()
            self.refresh(message)
        self.status.setText(tr('Wird endgültig gelöscht …'))
        wanted = [{key: row[key] for key in ('id', 'path', 'deleted')} for row in rows]
        self.run(['delete'], deleted, json.dumps(wanted).encode())

    def working(self):
        """Something changes right now; ending it here would leave part of it without a word."""
        return bool(self.proc) and self.proc.arguments()[0] in ('restore', 'save-copy', 'delete')

    def reject(self):
        if self.working():
            return
        if self.proc:
            self.proc.kill()
            self.proc.waitForFinished(1000)
        super().reject()
