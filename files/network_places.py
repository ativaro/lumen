"""Saved network folders and opt-in service discovery in Lumen Files."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMenu, QMessageBox, QPushButton, QTabBar, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from files_reveal import entry_parts, is_device_place, normalize_place
from lumen_i18n import tr, worker_process
from lumen_launch import executable
from network import normalize_url, server_label

ROOTS = ('remote:/', 'network:/')


def is_network_place(path):
    return isinstance(path, str) and path.startswith(('remote:', 'network:'))


def root_title(root):
    return tr('Orte und Geräte') if root == ROOTS[0] else tr('Im Netzwerk')


def destination(target, tail=''):
    if not target:
        raise ValueError(tr('Dieser Ort hat keine unterstützte Dateiadresse.'))
    if tail:
        normalize_place('remote:/' + tail)
    url = QUrl(target, QUrl.StrictMode)
    if not url.isValid() or url.hasQuery() or url.hasFragment() or ':' in url.userInfo():
        raise ValueError(tr('Ungültige Adresse.'))
    device = is_device_place(target)
    if device:
        normalize_place(target)
    local = url.isLocalFile() and not url.authority() and Path(url.toLocalFile()).is_absolute()
    if not (device or local):
        target = normalize_url(target)
        entry_parts(target)
        url = QUrl(target)
    if tail:
        url.setPath(url.path(QUrl.FullyEncoded).rstrip('/') + '/' + tail, QUrl.StrictMode)
    if local:
        return 'file', url.toLocalFile()
    return ('device' if device else 'server'), url.toString(QUrl.FullyEncoded)


def load(window, parent, root, callback):
    """Read one catalog per request. Listing never opens or mounts its entries."""
    proc = worker_process(parent)
    timer = QTimer(proc, singleShot=True, interval=9000)
    timer.timeout.connect(proc.kill)
    delivered = False

    def finish(code):
        nonlocal delivered
        if delivered:
            return
        delivered = True
        timer.stop()
        try:
            data = json.loads(bytes(proc.readAllStandardOutput())) if code == 0 else {}
            rows = {row['id']: row for row in data.get('rows', [])}
        except (ValueError, KeyError, TypeError):
            data, rows = {}, {}
        if root == ROOTS[0]:
            targets = {r['target'] for r in rows.values()}
            for url in window.saved_servers():
                if url not in targets:
                    key = 'lumen-' + sha256(url.encode()).hexdigest()
                    while key in rows:
                        key += '-'
                    rows[key] = {'id': key, 'title': server_label(url), 'target': url}
        callback(rows, data.get('status', 'unavailable'))
        proc.deleteLater()

    proc.finished.connect(finish)
    proc.errorOccurred.connect(lambda error: finish(1) if error == QProcess.FailedToStart else None)
    try:
        helper = executable('lumen-file-integration')
    except FileNotFoundError:
        QTimer.singleShot(0, proc, lambda: finish(1))
    else:
        proc.start(helper, ['--network-places', root])
        timer.start()
    return proc


def detail(row):
    url = QUrl(row['target'])
    url.setUserInfo(None)
    return url.toDisplayString() if row['target'] else tr('Adresse nicht unterstützt')


def properties(window, descriptions, finished=None):
    dialog = QMessageBox(window)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setWindowTitle(tr('Eigenschaften'))
    dialog.setText('\n\n'.join(descriptions))
    if finished:
        dialog.finished.connect(lambda _: QTimer.singleShot(0, window, finished))
    dialog.open()


def device_action(window, action, urls):
    try:
        helper = executable('lumen-file-integration')
        targets = [normalize_place(url) for url in dict.fromkeys(urls)]
        if all(is_device_place(url) for url in targets):
            from lumen_activation import present
            present(window)
            if QProcess.startDetached(helper, ['--device-view', action, *targets])[0]:
                return
    except (FileNotFoundError, ValueError):
        pass
    window.error(tr('Die Geräteansicht konnte nicht geöffnet werden.'))


def dispatch(window, paths, action, next_action):
    groups = defaultdict(list)
    passthrough = {}
    devices = []
    for index, path in enumerate(paths):
        if is_device_place(path):
            devices.append(normalize_place(path))
            continue
        if not is_network_place(path):
            passthrough[index] = path
            continue
        scheme, rest = normalize_place(path).split(':/', 1)
        first, _, tail = rest.partition('/')
        groups[scheme + ':/'].append((index, unquote(first), tail))
    catalogs = iter(groups.items())
    views, descriptions = {}, []

    def advance():
        group = next(catalogs, None)
        if group:
            root, members = group
            virtual_only = all(not name or (action == 'items' and not tail) for _, name, tail in members)
            if virtual_only:
                if action == 'properties':
                    descriptions.append(root_title(root) + '\n' + root)
                else:
                    views[root] = [name for _, name, _ in members if name]
                advance()
                return

            def resolved(rows, _status):
                try:
                    for index, name, tail in members:
                        if not name:
                            if action == 'properties':
                                descriptions.append(root_title(root) + '\n' + root)
                            else:
                                views.setdefault(root, [])
                            continue
                        row = rows[name]
                        if action == 'items' and not tail:
                            views.setdefault(root, []).append(name)
                        elif action == 'properties' and not tail:
                            descriptions.append(row['title'] + '\n' + detail(row))
                        else:
                            kind, path = destination(row['target'], tail)
                            if kind == 'device':
                                devices.append(path)
                            else:
                                passthrough[index] = path
                except KeyError:
                    window.error(tr('Der Netzwerkort ist nicht mehr verfügbar.'))
                    return
                except ValueError as error:
                    window.error(str(error))
                    return
                advance()
            load(window, window, root, resolved)
            return

        def complete():
            if passthrough:
                from lumen_activation import present
                present(window)
                next_action(window, [passthrough[i] for i in sorted(passthrough)])
            if devices:
                device_action(window, action, devices)
            for root, names in views.items():
                open_view(window, root, names)

        if descriptions:
            properties(window, descriptions, complete)
        else:
            complete()
    advance()


def open_view(window, root, names=()):
    from lumen_activation import present
    view = next((v for v in window.findChildren(NetworkPlaces) if v.root == root and v.isVisible()), None)
    if view is None:
        view = NetworkPlaces(window, root, names)
    elif names:
        view.refresh(names)
    present(view)


class NetworkPlaces(QDialog):
    def __init__(self, window, root, names):
        super().__init__(window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.window = window
        self.proc = None
        self.generation = 0
        self.root = root
        self.state = ''
        self.setWindowTitle(tr('Netzwerk') + ' · Lumen Files')
        self.resize(740, 490)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        top = QHBoxLayout()
        title = QLabel(tr('Netzwerk'))
        title.setObjectName('heading')
        top.addWidget(title, 1)
        connect = QPushButton(tr('Server verbinden'))
        connect.clicked.connect(self.connect_manually)
        top.addWidget(connect)
        layout.addLayout(top)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        for key in ROOTS:
            self.tabs.addTab(root_title(key))
        self.tabs.setCurrentIndex(ROOTS.index(root))
        self.tabs.currentChanged.connect(self.switch)
        layout.addWidget(self.tabs)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Name oder Adresse suchen'))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        layout.addWidget(self.search)
        self.table = QTreeWidget()
        self.table.setAccessibleName(tr('Netzwerkorte'))
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setHeaderLabels([tr('Name'), tr('Adresse')])
        self.table.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemActivated.connect(lambda row, _: self.open_row(row))
        self.table.itemSelectionChanged.connect(self.buttons)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        bottom = QHBoxLayout()
        self.open_button = QPushButton(tr('Öffnen'))
        self.bookmark = QPushButton(tr('Ort merken'))
        self.bookmark.clicked.connect(self.toggle_bookmark)
        self.info = QPushButton(tr('Eigenschaften'))
        self.open_button.clicked.connect(lambda: self.open_row(next(iter(self.table.selectedItems()), None)))
        self.info.clicked.connect(self.inspect)
        for button in (self.open_button, self.bookmark, self.info):
            button.setAutoDefault(False)
            bottom.addWidget(button)
        bottom.addStretch()
        reload = QPushButton(QIcon.fromTheme('view-refresh'), '')
        reload.setAccessibleName(tr('Aktualisieren'))
        reload.setToolTip(tr('Aktualisieren') + ' (F5)')
        reload.clicked.connect(lambda: self.refresh())
        bottom.addWidget(reload)
        layout.addLayout(bottom)
        copy = QShortcut(QKeySequence.Copy, self.table, activated=self.copy_addresses)
        copy.setContext(Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence.Refresh, self, activated=self.refresh)
        QShortcut(QKeySequence.Find, self, activated=self.search.setFocus)
        self.refresh(names)
        self.table.setFocus()

    def switch(self, index):
        self.root = ROOTS[index]
        self.search.clear()
        self.refresh()

    def cancel(self):
        self.generation += 1
        if self.proc:
            self.proc.kill()
            self.proc = None

    def refresh(self, names=()):
        wanted = set(names) or {i.data(0, Qt.UserRole)['id'] for i in self.table.selectedItems()}
        self.cancel()
        generation = self.generation
        self.table.clear()
        self.buttons()
        self.status.setText(tr('Netzwerkdienste werden gesucht …') if self.root == ROOTS[1] else tr('Einträge werden geladen …'))
        def loaded(rows, status):
            if generation != self.generation:
                return
            self.proc = None
            self.state = status
            def order(row):
                system_device = is_device_place(row['target'])
                return not bool(row['target']), system_device, row['title'].casefold()
            for row in sorted(rows.values(), key=order):
                item = QTreeWidgetItem([row['title'], detail(row)])
                item.setData(0, Qt.UserRole, row)
                item.setIcon(0, QIcon.fromTheme('folder-remote'))
                item.setToolTip(0, row['title'])
                item.setToolTip(1, item.text(1))
                self.table.addTopLevelItem(item)
                if row['id'] in wanted:
                    if not self.table.selectedItems(): self.table.setCurrentItem(item)
                    item.setSelected(True)
                    self.table.scrollToItem(item)
            self.filter_rows()
            if set(names) - rows.keys() and not status:
                self.status.setText(tr('Der Netzwerkort ist nicht mehr verfügbar.'))
        self.proc = load(self.window, self, self.root, loaded)

    def filter_rows(self):
        query = self.search.text().strip().casefold()
        count = 0
        for index in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(index)
            hidden = not any(query in item.text(col).casefold() for col in (0, 1))
            if hidden: item.setSelected(False)
            item.setHidden(hidden)
            count += not hidden
        if self.proc: return
        if self.state == 'offline':
            text = tr('Netzwerkerkennung ist ausgeschaltet. Du kannst einen Server direkt verbinden.')
        elif self.state in ('partial', 'unavailable'):
            text = tr('Einige Netzwerkorte konnten nicht geladen werden.')
        elif not count:
            text = tr('Keine Treffer') if query else tr('Keine Dateidienste gefunden.') if self.root == ROOTS[1] else tr('Keine gespeicherten Orte.')
        else:
            text = tr('1 Eintrag') if count == 1 else tr('{0:,} Einträge', count)
        self.status.setText(text)
        self.buttons()

    def buttons(self):
        items = self.table.selectedItems()
        self.open_button.setEnabled(len(items) == 1 and bool(items[0].data(0, Qt.UserRole)['target']))
        self.info.setEnabled(bool(items))
        target = self.selected_server(items)
        self.bookmark.setEnabled(bool(target))
        self.bookmark.setText(tr('Ort vergessen') if target and target in self.window.saved_servers() else tr('Ort merken'))

    @staticmethod
    def selected_server(items):
        if len(items) == 1:
            try:
                kind, target = destination(items[0].data(0, Qt.UserRole)['target'])
                if kind == 'server':
                    return target
            except ValueError:
                pass
        return None

    def toggle_bookmark(self):
        items = self.table.selectedItems()
        target = self.selected_server(items)
        if not target:
            return
        saved = self.window.saved_servers()
        if target in saved:
            self.window.settings.setValue('network_servers', [address for address in saved if address != target])
            self.window.populate_places()
        else:
            self.window.remember_server(target)
        self.refresh()

    def copy_addresses(self):
        addresses = [item.data(0, Qt.UserRole)['target'] for item in self.table.selectedItems()]
        if addresses and all(addresses):
            QApplication.clipboard().setText('\n'.join(addresses))

    def context_menu(self, point):
        item = self.table.itemAt(point)
        if not item:
            return
        if not item.isSelected():
            self.table.clearSelection()
            self.table.setCurrentItem(item)
            item.setSelected(True)
        menu = QMenu(self)
        copy = menu.addAction(tr('Adresse kopieren'), self.copy_addresses)
        copy.setEnabled(all(i.data(0, Qt.UserRole)['target'] for i in self.table.selectedItems()))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def open_row(self, item):
        if not item or item.isHidden(): return
        try:
            kind, path = destination(item.data(0, Qt.UserRole)['target'])
        except ValueError as error:
            self.status.setText(str(error))
            return
        if kind == 'device':
            device_action(self.window, 'folders', [path])
        elif kind == 'file' and not Path(path).is_dir():
            self.status.setText(tr('Der Ordner ist nicht verfügbar.'))
            return
        else:
            self.window.navigate(path)
        self.accept()

    def inspect(self):
        properties(self, [i.text(0) + '\n' + i.text(1) for i in self.table.selectedItems()])

    def connect_manually(self):
        self.accept()
        self.window.connect_dialog()

    def done(self, result):
        self.cancel()
        super().done(result)
