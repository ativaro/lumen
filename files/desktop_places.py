"""Files view of the desktop's current activity history and indexed file tags."""
import json
from pathlib import Path

from PySide6.QtCore import QDateTime, QLocale, QProcess, QTimer, QUrl, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QMenu, QDialog, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from files_reveal import normalize_place, show_items
from lumen_i18n import tr, worker_process
from lumen_launch import executable


def title_for(url):
    titles = {'recentlyused:/': 'Zuletzt verwendet', 'recentlyused:/files': 'Zuletzt verwendete Dateien',
              'recentlyused:/locations': 'Zuletzt verwendete Ordner', 'tags:/': 'Schlagwörter'}
    return tr(titles[url]) if url in titles else QUrl(url).path(QUrl.FullyDecoded).strip('/')


def open_place(window, url, names=()):
    url = normalize_place(url)
    dialog = getattr(window, 'desktop_places_dialog', None)
    if dialog is None:
        dialog = window.desktop_places_dialog = DesktopPlaces(window)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.finished.connect(lambda _: setattr(window, 'desktop_places_dialog', None))
    dialog.visit(url, names)
    from lumen_activation import present
    present(dialog)


class DesktopPlaces(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.process = None
        self.selections = {}
        self.wanted_ids = {}
        self.location = ''
        self.limited = False
        self.loaded_filter = ''
        self.resize(790, 510)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.PlainText)
        self.heading.setObjectName('heading')
        self.heading.setWordWrap(True)
        top.addWidget(self.heading, 1)
        switch = QToolButton()
        switch.setText(tr('Ansicht wechseln'))
        switch.setPopupMode(QToolButton.InstantPopup)
        self.places = QMenu(switch)
        switch.setMenu(self.places)
        self.places.triggered.connect(lambda action: self.visit(action.data()))
        for url in ('recentlyused:/', 'recentlyused:/files', 'recentlyused:/locations', 'tags:/'):
            self.add_place(url)
        top.addWidget(switch)
        layout.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Name oder Herkunftsordner suchen'))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_changed)
        layout.addWidget(self.search)
        self.table = QTreeWidget()
        self.table.setColumnCount(3)
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setAccessibleName(tr('Dateien und Schlagwörter'))
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.header().setStretchLastSection(False)
        self.table.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.itemActivated.connect(lambda item, _: self.open_row(item))
        self.table.itemSelectionChanged.connect(self.buttons)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        bottom = QHBoxLayout()
        self.open_button = QPushButton(tr('Öffnen'))
        self.reveal = QPushButton(tr('Im Ordner anzeigen'))
        self.properties = QPushButton(tr('Eigenschaften'))
        self.open_button.clicked.connect(self.open_selected)
        self.reveal.clicked.connect(self.reveal_selected)
        self.properties.clicked.connect(self.inspect_selected)
        for b in (self.open_button, self.reveal, self.properties):
            b.setAutoDefault(False)
            bottom.addWidget(b)
        bottom.addStretch()
        refresh = QPushButton(QIcon.fromTheme('view-refresh'), '')
        refresh.setAccessibleName(tr('Aktualisieren'))
        refresh.setToolTip(tr('Aktualisieren') + ' (F5)')
        refresh.setAutoDefault(False)
        refresh.clicked.connect(self.reload)
        bottom.addWidget(refresh)
        layout.addLayout(bottom)
        self.debounce = QTimer(self, singleShot=True, interval=220)
        self.debounce.timeout.connect(self.reload)
        QShortcut(QKeySequence.Refresh, self, activated=self.reload)
        QShortcut(QKeySequence.Find, self, activated=self.search.setFocus)

    def add_place(self, url):
        if not any(a.data() == url for a in self.places.actions()):
            action = self.places.addAction(title_for(url))
            action.setData(url)
            action.setCheckable(True)

    def visit(self, url, names=()):
        if self.location and not self.process:
            self.remember_selection()
        self.location = normalize_place(url)
        if names:
            self.wanted_ids[self.location] = set(names)
            self.selections.pop(self.location, None)
        if self.location.startswith('tags:/'):
            parent = self.location
            while parent != 'tags:/':
                parent = normalize_place(parent.rpartition('/')[0])
                self.add_place(parent)
        self.add_place(self.location)
        for action in self.places.actions():
            action.setChecked(action.data() == self.location)
        title = title_for(self.location)
        self.setWindowTitle(title + ' · Lumen Files')
        self.heading.setText(title)
        self.search.clear()
        self.table.setHeaderLabels([tr('Name'), tr('Ort') if self.location.startswith('tags:') else tr('Herkunftsordner'),
                                    tr('Zuletzt verwendet')])
        self.table.setColumnHidden(2, self.location.startswith('tags:'))
        self.reload(preserve=False)
        self.table.setFocus()

    def stop(self):
        self.debounce.stop()
        proc, self.process = self.process, None
        if proc:
            proc.kill()

    def remember_selection(self):
        self.selections[self.location] = {r['path'] or r['id'] for r in self.selected()}

    def reload(self, checked=False, *, preserve=True):
        if preserve and not self.process:
            self.remember_selection()
        self.stop()
        self.table.clear()
        self.buttons()
        self.status.setText(tr('Einträge werden geladen …'))
        self.loaded_filter = self.search.text().strip()
        self.limited = False
        proc = self.process = worker_process(self)
        timer = QTimer(proc, singleShot=True, interval=20000)
        timer.timeout.connect(proc.kill)
        def finish(code):
            if proc is not self.process:
                proc.deleteLater()
                return
            self.process = None
            timer.stop()
            try:
                if code:
                    raise ValueError(bytes(proc.readAllStandardError()).decode(errors='replace').strip())
                data = json.loads(bytes(proc.readAllStandardOutput()))
                self.limited = data['limited']
                for row in data['rows']:
                    self.add_row(row)
                self.wanted_ids.pop(self.location, None)
                self.filter_changed()
            except (ValueError, KeyError, TypeError) as error:
                self.status.setText(tr('Ansicht konnte nicht geladen werden.') + ' ' + str(error))
            proc.deleteLater()
        proc.finished.connect(finish)
        proc.errorOccurred.connect(lambda e: finish(1) if e == QProcess.FailedToStart else None)
        try:
            program = executable('lumen-file-integration')
        except FileNotFoundError:
            self.process = None
            proc.deleteLater()
            self.status.setText(tr('Dateiintegration ist nicht installiert.'))
            return
        proc.start(program, ['--list-place', self.location, self.loaded_filter, *self.wanted_ids.get(self.location, ())])
        timer.start()

    def add_row(self, row):
        path = row['path']
        stamp = QDateTime.fromSecsSinceEpoch(row['accessed'])
        directory = Path(path).parent if path else None
        if directory is None:
            detail = tr('Schlagwort')
        elif directory.is_relative_to(Path.home()):
            detail = str(Path('~') / directory.relative_to(Path.home()))
        else:
            detail = str(directory)
        item = QTreeWidgetItem([row['title'], detail,
                                QLocale().toString(stamp, QLocale.ShortFormat) if row['accessed'] else ''])
        item.setData(0, Qt.UserRole, row)
        item.setIcon(0, QIcon.fromTheme('tag' if row['tag'] else 'folder' if row['directory'] else 'text-x-generic'))
        item.setToolTip(0, path or row['title'])
        item.setToolTip(1, str(directory) if directory else detail)
        self.table.addTopLevelItem(item)
        if (row['id'] in self.wanted_ids.get(self.location, ())
                or (path or row['id']) in self.selections.get(self.location, ())):
            item.setSelected(True)
            self.table.scrollToItem(item)

    def filter_changed(self):
        query = self.search.text().strip().casefold()
        count = 0
        for i in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(i)
            row = item.data(0, Qt.UserRole)
            hidden = query not in row['title'].casefold() and query not in row['path'].casefold()
            if hidden: item.setSelected(False)
            item.setHidden(hidden)
            count += not hidden
        if not self.process:
            if self.limited:
                msg = tr('Weitere Einträge vorhanden. Suche eingrenzen.')
            else:
                msg = tr('1 Eintrag') if count == 1 else tr('{0:,} Einträge', count)
                if not count:
                    msg = tr('Keine Treffer') if query else tr('Keine Einträge.')
            self.status.setText(msg)
        # A narrower query is complete locally unless the provider result was capped.
        loaded = self.loaded_filter.casefold()
        if (self.limited and query != loaded) or loaded not in query:
            self.debounce.start()
        self.buttons()

    def selected(self):
        return [item.data(0, Qt.UserRole) for item in self.table.selectedItems() if not item.isHidden()]

    def buttons(self):
        rows = self.selected()
        self.open_button.setEnabled(len(rows) == 1)
        files = bool(rows) and all(r['path'] for r in rows)
        self.reveal.setEnabled(files)
        self.properties.setEnabled(files)

    def open_selected(self):
        items = self.table.selectedItems()
        if len(items) == 1: self.open_row(items[0])

    def open_row(self, item):
        row = item.data(0, Qt.UserRole)
        if row['tag']:
            url = QUrl(self.location)
            url.setPath(url.path(QUrl.FullyDecoded).rstrip('/') + '/' + row['id'], QUrl.DecodedMode)
            self.visit(url.toString(QUrl.FullyEncoded))
        elif row['path']:
            self.accept()
            self.window.open_path(row['path'])

    def reveal_selected(self):
        paths = [r['path'] for r in self.selected()]
        if paths:
            self.accept()
            show_items(self.window, paths)

    def inspect_selected(self):
        paths = [r['path'] for r in self.selected()]
        if paths:
            self.window.show_properties(paths)

    def done(self, result):
        self.stop()
        super().done(result)


def inspect_places(window, paths, show_files):
    """Resolve a FileManager1 properties request before showing any of its contents."""
    from collections import defaultdict
    from PySide6.QtWidgets import QMessageBox
    from files_reveal import is_place, place_member

    groups = defaultdict(dict)
    resolved = {}
    for path in paths:
        if not is_place(path):
            resolved[path] = path
            continue
        parent, name = place_member(path)
        if name:
            groups[parent].setdefault(name, []).append(path)
        else:
            resolved[path] = None
    queue = iter(groups.items())

    def advance():
        group = next(queue, None)
        if group:
            parent, wanted = group
            proc = worker_process(window)
            timer = QTimer(proc, singleShot=True, interval=20000)
            timer.timeout.connect(proc.kill)

            def finish(code):
                timer.stop()
                try:
                    if code:
                        raise ValueError(bytes(proc.readAllStandardError()).decode(errors='replace').strip())
                    rows = {row['id']: row for row in json.loads(bytes(proc.readAllStandardOutput()))['rows']}
                    for name, originals in wanted.items():
                        for path in originals:
                            resolved[path] = rows[name]['path'] or None
                except (ValueError, KeyError, TypeError):
                    QTimer.singleShot(0, window, lambda: window.error(tr('Eintrag nicht mehr verfügbar.')))
                else:
                    QTimer.singleShot(0, window, advance)
                proc.deleteLater()

            proc.finished.connect(finish)
            proc.errorOccurred.connect(lambda e: finish(1) if e == QProcess.FailedToStart else None)
            try:
                program = executable('lumen-file-integration')
            except FileNotFoundError:
                proc.deleteLater()
                window.error(tr('Dateiintegration ist nicht installiert.'))
                return
            proc.start(program, ['--place-members', parent, *wanted])
            timer.start()
            return
        files = [resolved[path] for path in paths if resolved[path]]
        collections = [path for path in paths if not resolved[path]]
        if collections:
            info = QMessageBox(window)
            info.setAttribute(Qt.WA_DeleteOnClose)
            info.setWindowTitle(tr('Eigenschaften'))
            info.setTextFormat(Qt.PlainText)
            info.setText('\n'.join(title_for(normalize_place(url)) + '\n' + url for url in collections))
            if files:
                info.finished.connect(lambda _: QTimer.singleShot(0, window, lambda: show_files(files)))
            info.open()
        elif files:
            show_files(files)

    advance()
