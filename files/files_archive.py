"""Inspect local ZIPs and hand selected members to Files or the private Reader library."""
import json
from pathlib import Path
import tempfile

from PySide6.QtCore import Qt, QLocale
from lumen_file_picker import choose_local_path
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox,
                               QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

from lumen_i18n import tr
from lumen_jobs import Job
from lumen_office import OFFICE, program

READABLE = {'.pdf', '.txt', '.md', '.html', '.htm', '.epub'} | OFFICE


def archive_command(job, arguments, timeout):
    # Bound central directory parsing as well as decompression in the child.
    return job.command(['prlimit', '--as=805306368', '--', program(),
                        'zip', *arguments], timeout=timeout, max_output=8*1024**2)


def extract(job, path, stamp, folder, indices):
    archive_command(job, ['extract', str(path), stamp, str(folder), *map(str, indices)], 180)


def export_selection(job, path, stamp, directory, indices):
    from drive_local import move
    parent = Path(directory).resolve(strict=True)
    stat = parent.stat()
    root = {'path': str(parent), 'identity': [stat.st_dev, stat.st_ino], 'native_names': True}
    with tempfile.TemporaryDirectory(prefix='.lumen-unpack-', dir=parent) as tmp:
        payload = Path(tmp) / 'files'
        extract(job, path, stamp, payload, indices)
        base = path.stem or 'ZIP'
        if base in ('.', '..'):
            base = 'ZIP'
        for i in range(1, 10001):
            job.check()
            name = base if i == 1 else f'{base} ({i})'
            try:
                move(root, payload.relative_to(parent), name)
                return str(parent / name)
            except FileExistsError:
                continue
    raise ValueError(tr('Kein freier Zielname gefunden.'))


class ArchiveDialog(QDialog):
    def __init__(self, window, path):
        super().__init__(window)
        self.host = window
        self.path = Path(path).resolve(strict=True)
        self.setWindowTitle(tr('ZIP-Vorschau'))
        self.resize(740, 490)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        title = QLabel(self.path.name)
        title.setTextFormat(Qt.PlainText)
        title.setObjectName('heading')
        layout.addWidget(title)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr('Name'), tr('Größe')])
        self.tree.setAccessibleName(tr('Archivinhalt'))
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.tree)
        self.status = QLabel(tr('Archiv wird gelesen …'))
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.reader = QPushButton(tr('Im Reader öffnen'))
        self.unpack = QPushButton(tr('Auswahl entpacken …'))
        for b in (self.reader, self.unpack):
            buttons.addButton(b, QDialogButtonBox.ActionRole)
        layout.addWidget(buttons)
        self.entries = []
        self.job = None
        self.closing = False
        buttons.rejected.connect(self.reject)
        self.reader.clicked.connect(self.read)
        self.unpack.clicked.connect(self.unpack_selected)
        self.tree.itemSelectionChanged.connect(self.selection_changed)
        self.tree.itemDoubleClicked.connect(lambda *_: self.read() if self.reader.isEnabled() else None)
        self.work(lambda job: json.loads(archive_command(job, ['list', str(self.path)], 30)), self.populate)

    def work(self, fn, done):
        job = self.job = Job(fn, self)
        self.selection_changed()
        def result(value):
            if not self.closing:
                done(value)
        def finished():
            self.job = None
            job.deleteLater()
            self.selection_changed()
            if self.closing:
                super(ArchiveDialog, self).reject()
        job.result.connect(result)
        job.failed.connect(self.status.setText)
        job.finished.connect(finished)
        job.start()

    def populate(self, data):
        self.stamp = data['stamp']
        self.entries = data['entries']
        folders = {'': self.tree.invisibleRootItem()}
        def folder(path):
            if path not in folders:
                parent, _, name = path.rpartition('/')
                folders[path] = QTreeWidgetItem(folder(parent), [name])
            return folders[path]
        for i, (path, directory, size, readable) in enumerate(self.entries):
            parent, _, name = path.rpartition('/')
            item = folder(path) if directory else QTreeWidgetItem(folder(parent), [name, QLocale().formattedDataSize(size)])
            item.setData(0, Qt.UserRole, i)
            if not readable:
                item.setText(1, tr('Nicht unterstützt'))
        self.tree.expandToDepth(0)
        self.status.setText('' if self.entries else tr('Dieses Archiv ist leer.'))

    def indices(self):
        pending = list(self.tree.selectedItems())
        found = set()
        visited = {}
        while pending:
            item = pending.pop()
            if id(item) in visited:
                continue
            visited[id(item)] = item
            index = item.data(0, Qt.UserRole)
            if index is not None:
                found.add(index)
            pending.extend(item.child(i) for i in range(item.childCount()))
        return sorted(found)

    def selection_changed(self):
        ids = self.indices()
        self.unpack.setEnabled(self.job is None and bool(ids) and all(self.entries[i][3] for i in ids))
        chosen = self.tree.selectedItems()
        index = chosen[0].data(0, Qt.UserRole) if len(chosen) == 1 else None
        self.reader.setEnabled(self.job is None and index is not None and self.entries[index][3]
                               and not self.entries[index][1] and Path(self.entries[index][0]).suffix.lower() in READABLE)

    def read(self):
        if not self.reader.isEnabled():
            return
        index = self.tree.selectedItems()[0].data(0, Qt.UserRole)
        try:
            self.host.reading_view().open_archive(self.path, self.stamp, index, self.entries[index][0])
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.accept()

    def unpack_selected(self):
        ids = self.indices()
        directory = choose_local_path(self, tr('Zielordner auswählen'), str(self.path.parent), mode='directory')
        if directory:
            self.status.setText(tr('Auswahl wird entpackt …'))
            self.work(lambda job: export_selection(job, self.path, self.stamp, directory, ids),
                      lambda path: self.status.setText(tr('Entpackt nach') + ' ' + path))

    def reject(self):
        if self.job:
            self.closing = True
            self.job.cancelled.set()
            return
        super().reject()
