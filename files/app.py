#!/usr/bin/python3
"""Lumen Files — a preview-first native file manager for Linux."""
import os
import sys
from pathlib import Path

if __name__ == '__main__':
    from lumen_crash import supervise
    supervise('files')

from lumen_i18n import tr
from lumen_application import apply_system_appearance, create_app

from PySide6.QtCore import (QDir, QEvent, QFileInfo, QItemSelectionModel, QMimeData, QModelIndex, QRect, QRectF,
                          QSettings, QSize, QSortFilterProxyModel, QStandardPaths,
                          QStorageInfo, Qt, QTimer, QUrl, QObject)
from PySide6.QtGui import (QDesktopServices, QIcon, QKeySequence, QPalette, QFont, QPainterPath,
    QStandardItem, QStandardItemModel)
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QDockWidget, QFileSystemModel, QFrame,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle,
    QStyleOptionViewItem, QStyledItemDelegate, QTabBar, QTreeView, QVBoxLayout, QWidget)
from core import FileWorker, SearchWorker, file_kind, size_text, valid_name
from desktop_design import PAGE_MARGIN, PAGE_SPACING, NAV_WIDTH
from network import Network, ConnectDialog, display_url, is_network_address, normalize_url, server_label
from files_devices import Devices, DEVICE_ROLE
from file_rename import RenameDelegate
from google_drive import GoogleDrive
from online_accounts import CloudAccounts, open_accounts
from preview import Preview, label
from gallery import Gallery, ImageLoader
from disk_analysis import DiskAnalysis
from file_spaces import LIBRARY, SHELF, virtual
from file_spaces_ui import FileSpaces, ShelfButton
from folder_icons import folder_icons
from files_reveal import is_device_place, is_place, normalize_place, resolve_desktop_location
from drive_browser import Browser as DriveBrowser, is_drive

ROOT = Path(__file__).resolve().parent


def button(text, callback, icon=None, tip=None):
    widget = QPushButton(text)
    if icon:
        widget.setIcon(QIcon.fromTheme(icon))
    widget.clicked.connect(callback)
    widget.setCursor(Qt.PointingHandCursor)
    widget.setToolTip(tip or text)
    widget.setAccessibleName(tip or text)
    return widget


class FileFilter(QSortFilterProxyModel):
    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 0 and self.path(index):
            return flags | Qt.ItemIsEditable
        return flags & ~Qt.ItemIsEditable

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind = 'all'
        self.folder_sizes = {}
        self.folder_icons = folder_icons()
        self.setSortCaseSensitivity(Qt.CaseInsensitive)
        self.setDynamicSortFilter(True)

    def data(self, index, role=Qt.DisplayRole):
        if index.column() == 0 and role == Qt.DecorationRole and self.directory(index):
            source = self.sourceModel()
            if isinstance(source, QFileSystemModel) and source.fileInfo(self.mapToSource(index)).isSymLink():
                return super().data(index, role)
            return self.folder_icons.get(self.path(index), self.folder_icons[''])
        if index.column() == 1 and role in (Qt.DisplayRole, Qt.ToolTipRole, Qt.ForegroundRole) and self.directory(index):
            value = self.folder_sizes.get(self.path(index))
            if is_drive(self.path(index)):
                return '' if role == Qt.DisplayRole else None
            if role == Qt.DisplayRole:
                return size_text(value) if value is not None else tr('Berechnen')
            if role == Qt.ToolTipRole:
                return (tr('Klick: Ordnergröße einschließlich Unterordnern berechnen. Berechnete Werte sind eine Momentaufnahme; F5 setzt sie zurück.'))
            if value is None:
                return QApplication.palette().brush(QPalette.Link)
        if role == Qt.DisplayRole and index.column() == 3 and isinstance(self.sourceModel(), QFileSystemModel):
            return self.sourceModel().fileInfo(self.mapToSource(index)).lastModified().toString('dd.MM.yy HH:mm')
        return super().data(index, role)

    def path(self, index):
        index = self.mapToSource(index.sibling(index.row(), 0))
        model = self.sourceModel()
        return model.filePath(index) if isinstance(model, QFileSystemModel) else index.data(Qt.UserRole)

    def directory(self, index):
        if not index.isValid(): return False
        source = self.mapToSource(index)
        model = self.sourceModel()
        return model.isDir(source) if isinstance(model, QFileSystemModel) else bool(source.sibling(source.row(), 0).data(Qt.UserRole + 3))

    def filterAcceptsRow(self, row, parent):
        if self.kind == 'all':
            return True
        model = self.sourceModel()
        index = model.index(row, 0, parent)
        if isinstance(model, QFileSystemModel):
            if model.isDir(index):
                return True
            path = model.filePath(index)
        else:
            path = index.data(Qt.UserRole)
            if bool(index.sibling(row, 0).data(Qt.UserRole + 3)):
                return True
        kind = file_kind(path)
        return kind in {'pdf', 'text'} if self.kind == 'document' else kind == self.kind

    def lessThan(self, left, right):
        model = self.sourceModel()
        if isinstance(model, QFileSystemModel):
            a, b = model.fileInfo(left), model.fileInfo(right)
            if a.isDir() != b.isDir():
                return a.isDir() if self.sortOrder() == Qt.AscendingOrder else b.isDir()
            if left.column() == 1:
                if a.isDir():
                    return self.folder_sizes.get(model.filePath(left), -1) < self.folder_sizes.get(model.filePath(right), -1)
                return a.size() < b.size()
            if left.column() == 3:
                return a.lastModified() < b.lastModified()
        else:
            a, b = left.data(Qt.UserRole + 1), right.data(Qt.UserRole + 1)
            if left.column() == 1:
                if bool(left.sibling(left.row(), 0).data(Qt.UserRole + 3)):
                    a = self.folder_sizes.get(left.sibling(left.row(), 0).data(Qt.UserRole), -1)
                if bool(right.sibling(right.row(), 0).data(Qt.UserRole + 3)):
                    b = self.folder_sizes.get(right.sibling(right.row(), 0).data(Qt.UserRole), -1)
            if a is not None and b is not None:
                return a < b
        return super().lessThan(left, right)


class PlacesDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setWidth(self.parent().viewport().width())
        return size


class FileDropMixin:
    def __init__(self, window):
        super().__init__()
        self.main_window = window
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setDropIndicatorShown(True)

    def startDrag(self, supported):
        from PySide6.QtGui import QDrag
        if QApplication.mouseButtons() != Qt.LeftButton:
            return
        paths = self.main_window.selected_paths()
        if not paths:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setUrls([QUrl(path) if is_drive(path) else QUrl.fromLocalFile(path) for path in paths])
        drag.setMimeData(mime)
        # Copy-only external dragging avoids accidental destructive drop actions.
        drag.exec(Qt.CopyAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(u.isLocalFile() or is_drive(u.toString()) for u in event.mimeData().urls()):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        if any(is_drive(u.toString()) for u in event.mimeData().urls()):
            index = self.indexAt(event.pos())
            target = self.main_window.proxy.path(index) if index.isValid() and self.main_window.proxy.directory(index) else None
            self.main_window.drive.paste(event.mimeData(), target)
            event.setDropAction(Qt.CopyAction); event.accept(); return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if is_drive(self.main_window.current_location):
            index = self.indexAt(event.pos())
            address = self.main_window.proxy.path(index) if index.isValid() else None
            folder = self.main_window.drive.entries.get(address)
            self.main_window.drive.upload(paths, folder[1]['id'] if folder and folder[0] == 'folder' else None)
            event.setDropAction(Qt.CopyAction); event.accept(); return
        index = self.indexAt(event.pos())
        target = None if virtual(self.main_window.current_location) else self.main_window.current_path
        if index.isValid():
            path = self.main_window.proxy.path(index)
            if Path(path).is_dir():
                target = path
        if paths:
            target = target or self.main_window.spaces.choose_target()
            if not target: return
            self.main_window.run_operation('copy', paths, target)
            event.setDropAction(Qt.CopyAction)
            event.accept()


class FileView(FileDropMixin, QTreeView):
    pass


class ThumbnailDelegate(RenameDelegate):
    def caption_rect(self, rect):
        return QRect(rect.x()+10, rect.bottom()-49, rect.width()-20, 20)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(self.caption_rect(option.rect).adjusted(-2, -2, 2, 2))

    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        grid = self.parent()
        path = grid.model().path(index)
        cached = grid.loader.cache.get(path)
        if cached:
            grid.loader.cache.move_to_end(path)
            option.icon = QIcon(cached[0])
        elif (not is_drive(path) and file_kind(path) == 'image' and path not in grid.failed
              and path != grid.loader.loading and path not in grid.loader.pending):
            if len(grid.loader.pending) < grid.loader.cache_limit:
                grid.loader.pending.append(path)
                grid.load_timer.start()

    def paint(self, painter, option, index):
        grid = self.parent()
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        # Qt exposes a borrowed QIcon here; copy before clearing the option.
        icon, name = QIcon(opt.icon), index.data(Qt.DisplayRole) or ''
        opt.text, opt.icon = '', QIcon()
        opt.state &= ~QStyle.State_HasFocus
        opt.rect = option.rect.adjusted(5, 3, -5, -3)
        grid.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, grid)
        rect = option.rect.adjusted(10, 8, -10, -8)
        photo = QRect(rect.x(), rect.y(), rect.width(), rect.height() - 48)
        path = grid.model().path(index)
        cached = grid.loader.cache.get(path)
        painter.save()
        if cached:
            clip = QPainterPath(); clip.addRoundedRect(QRectF(photo), 5, 5)
            painter.setClipPath(clip)
            painter.fillRect(photo, option.palette.alternateBase())
            pixmap = cached[0].scaled(photo.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap(photo.x() + (photo.width() - pixmap.width()) // 2,
                               photo.y() + (photo.height() - pixmap.height()) // 2, pixmap)
            painter.setClipping(False)
        else:
            # Ordinary files/folders keep their native icon, without a photo tile.
            side = min(100, photo.width() - 24, photo.height() - 8)
            icon.paint(painter, QRect(photo.center().x() - side // 2,
                                     photo.bottom() - side + 4, side, side), Qt.AlignCenter)
        font = QFont(option.font); font.setBold(False); painter.setFont(font)
        painter.setPen(option.palette.color(QPalette.Text))
        text_rect = self.caption_rect(option.rect)
        alignment = Qt.AlignLeft if cached else Qt.AlignHCenter
        painter.drawText(text_rect, alignment | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(name, Qt.ElideMiddle, text_rect.width()))
        if option.state & QStyle.State_HasFocus:
            # A quiet caption underline keeps keyboard focus visible without a giant tile.
            painter.fillRect(text_rect.x() + 8, text_rect.bottom() + 2,
                             text_rect.width() - 16, 1, option.palette.color(QPalette.Link))
        local_model = isinstance(grid.model().sourceModel(), QFileSystemModel)
        remote = grid.main_window.network.remote(path)
        origin = (QUrl(remote).host() if remote else '') if local_model else index.data(Qt.UserRole + 2) or ''
        amount = (size_text(grid.model().folder_sizes[path]) if path in grid.model().folder_sizes
                  else index.sibling(index.row(), 1).data(Qt.DisplayRole) if not grid.model().directory(index) else '')
        if amount:
            origin = ' · '.join(part for part in (origin, str(amount)) if part)
        font.setBold(False); font.setPointSizeF(max(9, font.pointSizeF() - 1)); painter.setFont(font)
        painter.setPen(option.palette.color(QPalette.Dark))
        painter.drawText(text_rect.translated(0, 21), alignment | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(origin, Qt.ElideMiddle, text_rect.width()))
        painter.restore()


class FileGrid(FileDropMixin, QListView):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('fileGrid')
        self.setAccessibleName(tr('Dateien als Bildraster'))
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setEditTriggers(QAbstractItemView.SelectedClicked)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setItemDelegate(ThumbnailDelegate(self))
        self.loader = ImageLoader(self, max_side=256, cache_limit=256)
        self.failed = set()
        self.load_timer = QTimer(self)
        self.load_timer.setSingleShot(True)
        self.load_timer.setInterval(20)
        self.load_timer.timeout.connect(self.loader.advance)
        self.redraw_timer = QTimer(self)
        self.redraw_timer.setSingleShot(True)
        self.redraw_timer.setInterval(40)
        self.redraw_timer.timeout.connect(self.viewport().update)
        self.loader.ready.connect(self.thumbnail_ready)
        self.loader.failed.connect(self.load_failed)

    def thumbnail_ready(self, *_):
        if not self.redraw_timer.isActive():
            self.redraw_timer.start()

    def load_failed(self, path, _message):
        if len(self.failed) >= self.loader.cache_limit:
            self.failed.clear()
        self.failed.add(path)

    def reset_thumbnails(self, *_):
        self.redraw_timer.stop()
        self.load_timer.stop()
        self.loader.pending.clear()
        self.loader.cancel()
        self.loader.cache.clear()
        self.failed.clear()
        self.viewport().update()

    def paintEvent(self, event):
        # Queue only visible items; scrolling abandons work that has not started.
        self.loader.pending.clear()
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_metrics()

    def update_metrics(self):
        desired = self.iconSize().width() + 32
        width = max(desired, self.viewport().width())
        columns = max(1, round((width - 12) / desired))
        cell = max(80, (width - 12) // columns)
        self.setGridSize(QSize(cell, int(desired * .50) + 62))

    def hideEvent(self, event):
        self.redraw_timer.stop()
        self.load_timer.stop()
        self.loader.pending.clear()
        self.loader.cancel()
        super().hideEvent(event)


class Window(QMainWindow):
    def __init__(self, start=None, settings=None, catalog=None):
        super().__init__()
        self.settings = settings or QSettings('Lumen', 'Files')
        self.setWindowTitle('Lumen Files')
        self.setObjectName('filesWindow')
        from window_frost import prepare_frost_window
        prepare_frost_window(self)
        from studio_design import font
        self.setFont(font(14))
        self.setWindowIcon(QIcon(str(ROOT / 'lumen-files.svg')))
        self.resize(1380, 860)
        self.setMinimumSize(1000, 640)
        self.tabs_data = []
        self.search_job = None
        self.search_jobs = []
        self.file_job = None
        self.search_errors = 0
        self.search_total = 0
        self.current_path = str(Path.home())
        self.current_location = self.current_path
        self.network = Network(self)
        self.cloud = CloudAccounts(self, GoogleDrive(self))
        self.cloud.refresh()
        self.spaces = FileSpaces(self, catalog)
        self.connection_request = None
        self.hidden = self.settings.value('hidden', False, type=bool)
        from file_icons import FileIcons
        self.icon_provider = FileIcons()
        self.fs = QFileSystemModel(self)
        self.fs.setIconProvider(self.icon_provider)
        self.fs.setReadOnly(True)
        self.fs.setOption(QFileSystemModel.DontUseCustomDirectoryIcons, True)
        self.apply_hidden()
        self.fs.setRootPath(str(Path.home()))
        self.fs.directoryLoaded.connect(lambda _path: self.update_count())
        self.fs.directoryLoaded.connect(self.spaces.directory_loaded)
        self.results = QStandardItemModel(self)
        self.results.setHorizontalHeaderLabels([tr('Name'), tr('Größe'), tr('Typ'), tr('Geändert'), tr('Ordner')])
        self.proxy = FileFilter(self)
        self.proxy.setSourceModel(self.fs)
        self.devices = Devices(self)
        self.build_ui()
        NavigationFilter.install(self)
        self.drive = DriveBrowser(self)
        from offline_ui import Offline
        self.offline = Offline(self)
        self.offline.catalogChanged.connect(self.populate_places)
        self.server_grants = frozenset()
        self.server_job = None
        self.server_timer = QTimer(self)
        self.server_timer.setInterval(5000)
        self.server_timer.timeout.connect(self.refresh_server)
        self.server_timer.start()
        QTimer.singleShot(0, self.refresh_server)
        self.network.connected.connect(self.network_connected)
        self.network.failed.connect(self.network_failed)
        self.network.busy.connect(self.cancel_connect_button.setVisible)
        self.install_shortcuts()
        QShortcut(QKeySequence("Ctrl+J"), self, activated=lambda: self.ask_lumen("open", self.context_paths()))
        from transfer_panel import toggle
        QShortcut(QKeySequence('Ctrl+Shift+J'), self, activated=lambda: toggle(self))
        QShortcut(QKeySequence('Ctrl+Shift+F'), self, activated=self.search_contents)
        QShortcut(QKeySequence('Ctrl+,'), self, activated=self.show_settings)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(max(100, min(1500, self.settings.value('searchDelay', 250, type=int))))
        self.debounce.timeout.connect(self.start_search)
        self.search.textChanged.connect(self.queue_search)
        self.preview_delay = QTimer(self)
        self.preview_delay.setSingleShot(True)
        self.preview_delay.setInterval(100)
        self.preview_delay.timeout.connect(self.preview_selection)
        self.session_save = QTimer(self)
        self.session_save.setSingleShot(True)
        self.session_save.setInterval(500)
        self.session_save.timeout.connect(self.save_session)
        resume = self.settings.value('restoreLastFolder', True, type=bool)
        saved_paths = self.settings.value('session/tabs', [], type=list) if resume and not start else []
        paths = []
        saved_active = self.settings.value('session/activeTab', 0, type=int)
        restored_active = 0
        for position, path in enumerate(saved_paths):
            if isinstance(path, str):
                try:
                    if virtual(path) or is_drive(path):
                        pass
                    elif is_network_address(path):
                        path = normalize_url(path)
                    elif not self.cloud.contains(path) and not Path(path).is_dir():
                        continue
                    if position == saved_active:
                        restored_active = len(paths)
                    paths.append(path)
                except ValueError:
                    pass
        for path in paths:
            self.new_tab(path, activate=False)
        if paths:
            index = restored_active
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(index)
            self.tabs.blockSignals(False)
            self.switch_tab(index)
        else:
            startup_key = 'last_path' if resume else 'startFolder'
            self.new_tab(start or self.settings.value(startup_key, str(Path.home())))
        self.preview_button.setChecked(self.settings.value('previewVisible', True, type=bool))
        self.preview.setVisible(self.preview_button.isChecked())
        geometry = self.settings.value('geometry')
        if geometry:
            self.restoreGeometry(geometry)
        splitter = self.settings.value('session/splitter')
        if splitter:
            self.splitter.restoreState(splitter)
        self.view.sortByColumn(max(0, min(3, self.settings.value('session/sortColumn', 0, type=int))),
                               Qt.DescendingOrder if self.settings.value('session/sortDescending', False, type=bool) else Qt.AscendingOrder)
        self.view.header().sortIndicatorChanged.connect(lambda *_: self.session_save.start())
        self.splitter.splitterMoved.connect(lambda *_: self.session_save.start())
        from transfer_panel import panel
        transfer_view = panel(self)
        transfer_view.setVisible(self.settings.value('transfersVisible', False, type=bool))
        transfer_view.visibilityChanged.connect(lambda visible: self.settings.setValue('transfersVisible', visible))
        self.set_view_mode(self.settings.value('viewMode', 'list'))

    def build_ui(self):
        central = QWidget()
        central.setObjectName('filesSurface')
        from reader_view import ReadingView
        self.reader_stack = ReadingView(self, files=central)
        self.reader_stack.setObjectName('filesStack')
        font = QFont(self.font()); font.setPixelSize(14); central.setFont(font)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        tabstrip = QFrame(); tabstrip.setObjectName('tabStrip')
        tabrow = QHBoxLayout(tabstrip)
        tabrow.setContentsMargins(PAGE_MARGIN, 8, PAGE_MARGIN, 8)
        brand = label(tr('Lumen Files'), 'desktopAppTitle')
        brand.setFixedWidth(202)
        tabrow.addWidget(brand)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setTabsClosable(True)
        self.tabs.currentChanged.connect(self.switch_tab)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        tabrow.addWidget(self.tabs)
        new_tab = button('+', lambda: self.new_tab(self.current_location), tip=tr('Neuer Tab · Strg+T'))
        new_tab.setObjectName('toolButton'); new_tab.setFixedSize(30, 30)
        tabrow.addWidget(new_tab)
        tabrow.addStretch()
        settings_button = button('', self.show_settings, 'configure', tr('Einstellungen · Strg+Komma'))
        settings_button.setObjectName('toolButton')
        tabrow.addWidget(settings_button)
        layout.addWidget(tabstrip)
        header = QFrame()
        header.setObjectName('appHeader')
        row = QHBoxLayout(header)
        row.setContentsMargins(PAGE_MARGIN, 8, PAGE_MARGIN, 8)
        row.setSpacing(8)
        navigation = QWidget()
        navigation.setFixedWidth(112)
        nav_buttons = QHBoxLayout(navigation)
        nav_buttons.setContentsMargins(0, 0, 0, 0)
        nav_buttons.setSpacing(4)
        self.back_button = button('', lambda: self.history(-1), 'go-previous', tr('Zurück · Alt+Links'))
        self.forward_button = button('', lambda: self.history(1), 'go-next', tr('Vorwärts · Alt+Rechts'))
        for item in (self.back_button, self.forward_button,
                     button('', self.up, 'go-up', tr('Übergeordneter Ordner · Alt+Hoch'))):
            item.setObjectName('iconButton')
            item.setFixedSize(32, 32)
            nav_buttons.addWidget(item)
        nav_buttons.addStretch()
        row.addWidget(navigation)
        self.heading = label('', 'heading')
        self.heading.setWordWrap(False)
        self.heading.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.heading.setParent(header); self.heading.hide()
        self.path_stack = QStackedWidget()
        self.crumbs = QScrollArea()
        self.crumbs.setFrameShape(QFrame.NoFrame)
        self.crumbs.setFixedHeight(36)
        self.crumbs.setWidgetResizable(True)
        self.crumbs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.crumbs.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.crumbs.horizontalScrollBar().rangeChanged.connect(
            lambda _minimum, maximum: self.crumbs.horizontalScrollBar().setValue(maximum))
        crumb_content = QWidget()
        self.crumbs.setWidget(crumb_content)
        self.crumbs.viewport().setAutoFillBackground(False)
        crumb_content.setAutoFillBackground(False)
        self.crumb_layout = QHBoxLayout(crumb_content)
        self.crumb_layout.setContentsMargins(6, 0, 0, 0)
        self.crumb_layout.setSpacing(0)
        self.path_edit = QLineEdit()
        self.path_edit.setAccessibleName(tr('Ordnerpfad'))
        self.path_edit.returnPressed.connect(lambda: self.navigate(self.path_edit.text()))
        self.path_stack.addWidget(self.crumbs)
        self.path_stack.addWidget(self.path_edit)
        self.path_stack.setMinimumWidth(80)
        self.path_stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.path_stack, 1)
        edit_path = button('', self.edit_path, 'document-edit', tr('Pfad eingeben · Strg+L'))
        edit_path.setObjectName('toolButton'); row.addWidget(edit_path)
        self.search = QLineEdit()
        self.search.setObjectName('search')
        self.search.setAccessibleName(tr('Dateien im aktuellen Ordner und Unterordnern suchen'))
        self.search.setPlaceholderText(tr('Suchen'))
        self.search.setToolTip(tr('Dateinamen in diesem Ordner und Unterordnern suchen · Strg+F'))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(180)
        self.search.setMaximumWidth(280)
        self.search.addAction(QIcon.fromTheme('edit-find'), QLineEdit.LeadingPosition)
        row.addWidget(self.search, 1)
        contents = self.search.addAction(QIcon.fromTheme('edit-find-replace'), QLineEdit.TrailingPosition)
        contents.setToolTip(tr('In Dateiinhalten suchen · Strg+Umschalt+F'))
        contents.triggered.connect(self.search_contents)
        new_folder = button('', self.mkdir, 'folder-new', tr('Neuer Ordner · Strg+Umschalt+N'))
        new_folder.setObjectName('toolButton'); row.addWidget(new_folder)
        self.preview_button = button('', self.toggle_preview, 'view-preview', tr('Vorschauleiste ein-/ausblenden'))
        self.preview_button.setObjectName('toolButton')
        self.preview_button.setCheckable(True)
        self.preview_button.setChecked(True)
        row.addWidget(self.preview_button)
        lumen = button('Lumen', lambda: self.ask_lumen('open', self.context_paths()), tip=tr('Lumen öffnen · Strg+J'))
        lumen.setObjectName('assistantButton')
        row.addWidget(lumen)
        menu_button = button('···', self.show_menu, tip=tr('Weitere Aktionen und Ansicht'))
        menu_button.setObjectName('iconButton')
        row.addWidget(menu_button)
        layout.addWidget(header)
        body = QHBoxLayout()
        body.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(NAV_WIDTH)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 14, 14, 10)
        side.setSpacing(4)
        side.addWidget(label(tr('Favoriten'), 'eyebrow'))
        self.places = QListWidget()
        self.places.setObjectName('places')
        self.places.setIconSize(QSize(20, 20))
        self.places.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.places.setTextElideMode(Qt.ElideRight)
        self.places.setUniformItemSizes(True)
        self.places.setItemDelegate(PlacesDelegate(self.places))
        self.places.itemClicked.connect(self.activate_place)
        self.places.itemActivated.connect(self.activate_place)
        self.places.setContextMenuPolicy(Qt.CustomContextMenu)
        self.places.customContextMenuRequested.connect(self.place_menu)
        self.populate_places()
        side.addWidget(self.places, 1)
        self.device_action = button('', self.devices.remove_selected, 'media-eject')
        self.device_action.setObjectName('sideAction')
        self.device_action.hide()
        self.places.itemSelectionChanged.connect(self.devices.update_button)
        self.places.currentItemChanged.connect(lambda *_: self.devices.update_button())
        side.addWidget(self.device_action)
        connections = QHBoxLayout()
        connections.setSpacing(6)
        connect = button(tr('Server verbinden'), self.connect_dialog, 'network-server')
        favorite = button('', self.add_favorite, 'bookmark-new', tr('Diesen Ort merken'))
        favorite.setFixedWidth(30)
        analysis = button(tr('Speicheranalyse'), self.open_analysis, 'drive-harddisk')
        for action in (connect, favorite, analysis):
            action.setObjectName('sideAction')
        connections.addWidget(connect, 1)
        connections.addWidget(favorite)
        side.addLayout(connections)
        side.addWidget(analysis)
        side.addWidget(button(tr('Lesebibliothek'), self.open_reading_library, 'application-pdf'))
        self.disk_label = label('', 'muted')
        side.addWidget(self.disk_label)
        self.location_badge = label(tr('LOKAL AUF DEINEM RECHNER'), 'tiny')
        side.addWidget(self.location_badge)
        body.addWidget(sidebar)
        content = QVBoxLayout()
        content.setSpacing(0)
        self.source_bar = QWidget()
        source_row = QHBoxLayout(self.source_bar)
        source_row.setContentsMargins(18, 4, 16, 4)
        self.sources_button = button(tr('Quellen …'), self.spaces.sources_action)
        self.source_status = button('', self.spaces.source_details)
        self.source_status.setObjectName('crumb')
        source_row.addWidget(self.sources_button)
        source_row.addWidget(self.source_status, 1)
        self.stop_sources = button(tr('Stoppen'), self.spaces.stop_loading)
        source_row.addWidget(self.stop_sources)
        self.source_bar.hide()
        content.addWidget(self.source_bar)
        self.splitter = QSplitter()
        file_area = QWidget()
        file_area.setObjectName('fileArea')
        files = QVBoxLayout(file_area)
        files.setContentsMargins(PAGE_MARGIN, PAGE_SPACING, PAGE_MARGIN, PAGE_SPACING)
        files.setSpacing(8)
        self.subtitle = label('', 'muted')
        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.filter_buttons = {}
        for text, kind in [(tr('Alles'), 'all'), (tr('Bilder'), 'image'), (tr('Dokumente'), 'document'), (tr('Videos'), 'video'), ('Audio', 'audio')]:
            item = button(text, lambda _checked=False, k=kind: self.set_kind(k))
            item.setObjectName('chip')
            item.setCheckable(True)
            item.setChecked(kind == 'all')
            self.filter_buttons[kind] = item
            filters.addWidget(item)
        filters.addStretch()
        files.addLayout(filters)
        view_actions = QHBoxLayout()
        view_actions.setSpacing(8)
        from transfer_panel import toggle
        view_actions.addWidget(button(tr('Übertragungen'), lambda: toggle(self), 'folder-download', tr('Kopierfortschritt · Strg+Umschalt+J')))
        view_actions.addStretch()
        self.view_buttons = {}
        for mode, icon, tip in [('list', 'view-list-details', tr('Listenansicht · Strg+1')),
                                ('grid', 'view-list-icons', tr('Bildraster · Strg+2'))]:
            item = button('', lambda _=False, m=mode: self.set_view_mode(m), icon, tip)
            item.setObjectName('toolButton')
            item.setCheckable(True)
            item.setFixedWidth(32)
            self.view_buttons[mode] = item
            view_actions.addWidget(item)
        self.hidden_button = button('', self.toggle_hidden, 'view-hidden', tr('Versteckte Dateien · Strg+H'))
        self.hidden_button.setObjectName('toolButton')
        self.hidden_button.setCheckable(True)
        self.hidden_button.setChecked(self.hidden)
        view_actions.addWidget(self.hidden_button)
        files.addLayout(view_actions)
        self.view = FileView(self)
        self.view.setObjectName('files')
        self.view.setAccessibleName(tr('Dateiliste'))
        self.view.setRootIsDecorated(False)
        self.view.setItemsExpandable(False)
        self.view.setUniformRowHeights(True)
        self.view.setIconSize(QSize(20, 20))
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.setEditTriggers(QAbstractItemView.SelectedClicked)
        self.view.setItemDelegate(RenameDelegate(self.view))
        self.view.setAlternatingRowColors(False)
        self.view.setSortingEnabled(True)
        self.view.setModel(self.proxy)
        self.view.sortByColumn(0, Qt.AscendingOrder)
        self.view.doubleClicked.connect(self.open_index)
        self.view.clicked.connect(self.size_clicked)
        self.view.selectionModel().selectionChanged.connect(self.selection_changed)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.configure_columns()
        self.grid = FileGrid(self)
        self.grid.setModel(self.proxy)
        self.grid.setSelectionModel(self.view.selectionModel())
        self.grid.doubleClicked.connect(self.open_index)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.context_menu)
        self.proxy.dataChanged.connect(self.grid.reset_thumbnails)
        self.fs.directoryLoaded.connect(lambda path: self.grid.reset_thumbnails() if path == self.current_path else None)
        self.file_stack = QStackedWidget()
        self.file_stack.addWidget(self.view)
        self.file_stack.addWidget(self.grid)
        files.addWidget(self.file_stack, 1)
        self.empty_label = label('', 'muted')
        self.empty_label.setAlignment(Qt.AlignCenter)
        files.addWidget(self.empty_label)
        self.splitter.addWidget(file_area)
        self.preview = Preview()
        self.preview.openImage.connect(self.open_gallery)
        self.splitter.addWidget(self.preview)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([780, 320])
        content.addWidget(self.splitter, 1)
        body.addLayout(content, 1)
        layout.addLayout(body, 1)
        self.shelf_bar = QFrame()
        self.shelf_bar.setObjectName('shelfBar')
        shelf_row = QHBoxLayout(self.shelf_bar)
        shelf_row.setContentsMargins(0, 0, 0, 0); shelf_row.setSpacing(4)
        self.spaces.shelf_button = ShelfButton(self.spaces)
        self.spaces.shelf_button.setObjectName('shelfButton')
        self.spaces.shelf_button.setToolTip(tr('Dateien hier sammeln · Ziehen oder aus der Auswahl hinzufügen'))
        shelf_row.addWidget(self.spaces.shelf_button)
        self.spaces.shelf_summary = QLabel(tr('Dateien hier sammeln — Originale bleiben an ihrem Ort'))
        self.spaces.shelf_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.spaces.shelf_summary.setParent(self.shelf_bar); self.spaces.shelf_summary.hide()
        collect = button('', lambda: self.spaces.collect(self.selected_paths()), 'list-add', tr('Auswahl zur Sammelfläche hinzufügen'))
        collect.setObjectName('toolButton'); shelf_row.addWidget(collect)
        shelf_actions = button('···', self.spaces.shelf_menu, tip=tr('Aktionen für die Sammelfläche'))
        shelf_actions.setObjectName('toolButton'); shelf_row.addWidget(shelf_actions)
        self.spaces.update_shelf()
        footer = QFrame()
        footer.setObjectName('footer')
        status = QHBoxLayout(footer)
        status.setContentsMargins(PAGE_MARGIN, 8, PAGE_MARGIN, 8)
        self.status = label(tr('Bereit'), 'muted')
        self.status.setWordWrap(False)
        status.addWidget(self.status)
        status.addWidget(self.subtitle, 1)
        status.addWidget(self.shelf_bar)
        self.thumbnail_size = QSlider(Qt.Horizontal)
        self.thumbnail_size.setRange(96, 224)
        self.thumbnail_size.setFixedWidth(100)
        self.thumbnail_size.setAccessibleName(tr('Größe der Miniaturen'))
        self.thumbnail_size.setToolTip(tr('Miniaturen verkleinern oder vergrößern'))
        self.thumbnail_size.setValue(max(96, min(224, self.settings.value('thumbnailSize', 144, type=int))))
        self.thumbnail_size.valueChanged.connect(self.set_thumbnail_size)
        self.set_thumbnail_size(self.thumbnail_size.value())
        self.photo_bar = QWidget()
        photo_row = QHBoxLayout(self.photo_bar)
        photo_row.setContentsMargins(10, 2, 10, 2)
        photo_row.addWidget(label(tr('Miniaturen'), 'muted'))
        photo_row.addWidget(self.thumbnail_size)
        status.addWidget(self.photo_bar)
        self.activity = label(tr('Leertaste · Vorschau'), 'muted')
        self.activity.setWordWrap(True)
        self.activity.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        status.addWidget(self.activity, 1)
        self.cancel_connect_button = button(tr('Abbrechen'), self.cancel_connection)
        self.cancel_connect_button.hide()
        status.addWidget(self.cancel_connect_button)
        layout.addWidget(footer)
        self.proxy.rowsInserted.connect(lambda *_: self.update_count())
        self.proxy.rowsRemoved.connect(lambda *_: self.update_count())
        self.proxy.modelReset.connect(self.update_count)

    def refresh_server(self):
        if self.server_job is not None or getattr(self, '_closed', False): return
        from lumen_jobs import Job
        from server_availability import capabilities
        self.server_job = Job(lambda _: capabilities(), self)
        # Closing can hide Files. Join the bounded probe when its owner is actually destroyed.
        self.destroyed.connect(self.server_job.join)
        QApplication.instance().aboutToQuit.connect(self.server_job.join)
        self.server_job.result.connect(self.server_checked)
        self.server_job.finished.connect(self.server_check_finished)
        self.server_job.finished.connect(self.server_job.deleteLater)
        self.server_job.start()

    def server_check_finished(self):
        self.server_job = None

    def server_checked(self, grants):
        if grants != self.server_grants:
            self.server_grants = grants
            self.populate_places()

    def populate_places(self):
        focused = self.devices.selected()
        scroll = self.places.verticalScrollBar().value()
        self.places.clear()
        places = [(tr('Persönlicher Ordner'), str(Path.home()), 'user-home')]
        for text, location, icon in [(tr('Schreibtisch'), QStandardPaths.DesktopLocation, 'user-desktop'),
                                     ('Downloads', QStandardPaths.DownloadLocation, 'folder-download'),
                                     ]:
            path = QStandardPaths.writableLocation(location)
            if path and Path(path).is_dir():
                places.append((text, path, icon))
        for library in self.spaces.catalog.libraries():
            places.append((library['name'], LIBRARY + library['id'], library['icon']))
        for path in self.settings.value('favorites', [], type=list):
            if isinstance(path, str) and path not in [p[1] for p in places]:
                places.append((Path(path).name or path, path, 'folder-favorites'))
        if hasattr(self, 'offline'):
            from lumen_offline import folders
            for folder in folders(self.offline.store):
                places.append((folder['name'] + tr(' · Offline'), folder['local'], 'folder-download'))
        if 'drive' in getattr(self, 'server_grants', ()):
            places.append(('Lumen Drive', 'lumen-drive://', 'folder-cloud'))
        places.extend([(tr('Zuletzt verwendet'), 'recentlyused:/', 'document-open-recent'),
                       (tr('Schlagwörter'), 'tags:/', 'tag')])
        places.append((tr('Papierkorb'), 'trash:/', 'user-trash'))
        places.append((tr('Dateisystem'), '/', 'drive-harddisk'))
        places.append((tr('Online-Konten'), None, 'network-server'))
        self.cloud.refresh()
        places.extend((drive.paths.label, str(drive.paths.mount), 'folder-cloud')
                      for drive in self.cloud.drives.values() if drive.paths.configured())
        seen = {path for _, path, _ in places} | self.devices.paths()
        for storage in QStorageInfo.mountedVolumes():
            path = storage.rootPath()
            remote = bytes(storage.fileSystemType()) in {b'cifs', b'nfs', b'nfs4', b'fuse.sshfs', b'fuse.davfs'}
            if storage.isReady() and path not in seen and (remote or path.startswith(('/run/media/', '/media/', '/mnt/'))):
                places.append((Path(path).name, path, 'network-server' if remote else 'drive-removable-media'))
                seen.add(path)
        for text, path, icon in places:
            item = QListWidgetItem(QIcon.fromTheme(icon), text)
            item.setData(Qt.UserRole, path)
            if path is None: item.setData(Qt.UserRole + 1, 'accounts')
            item.setToolTip(path or text)
            self.places.addItem(item)
        self.devices.append(self.places)
        servers = self.saved_servers()
        network_place = QListWidgetItem(QIcon.fromTheme('network-workgroup'), tr('Netzwerk'))
        network_place.setData(Qt.UserRole, 'remote:/')
        self.places.addItem(network_place)
        for address in servers:
            item = QListWidgetItem(QIcon.fromTheme('network-server'), server_label(address))
            item.setData(Qt.UserRole, address)
            item.setToolTip(display_url(address))
            self.places.addItem(item)
        volume = focused['id'] if focused else self.devices.at(self.current_location)
        for i in range(self.places.count()):
            item = self.places.item(i)
            if ((volume and item.data(DEVICE_ROLE) == volume) or
                    (not volume and item.data(Qt.UserRole) == self.current_location)):
                self.places.setCurrentItem(item)
                break
        self.places.verticalScrollBar().setValue(scroll)

    def saved_servers(self):
        servers = []
        for address in self.settings.value('network_servers', [], type=list):
            if not isinstance(address, str):
                continue
            try:
                servers.append(normalize_url(address))
            except ValueError:
                continue
        return list(dict.fromkeys(servers))

    def remember_server(self, address):
        servers = self.saved_servers()
        address = normalize_url(address)
        if address not in servers:
            raw = self.settings.value('network_servers', [], type=list)
            self.settings.setValue('network_servers', raw + [address])
        self.populate_places()

    def connect_dialog(self):
        dialog = ConnectDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.connect_server(dialog.url, remember=dialog.remember.isChecked())
        dialog.deleteLater()

    def connect_server(self, address, record=True, remember=False, history_position=None):
        self.cancel_connection()
        try:
            address = normalize_url(address)
        except ValueError as exc:
            self.error(str(exc))
            return
        self.connection_request = (self.tabs_data[self.tabs.currentIndex()], record, remember, history_position)
        self.activity.setText(tr('Verbinde mit {0} …', QUrl(address).host()))
        self.network.mount(address)

    def cancel_connection(self):
        if self.connection_request:
            self.network.cancel()
            self.connection_request = None
            self.activity.setText(tr('Verbindungsversuch verworfen'))

    def network_connected(self, address, path):
        request, self.connection_request = self.connection_request, None
        if request and request[0] is self.tabs_data[self.tabs.currentIndex()]:
            if self.show_folder(path, request[1], address, request[3]):
                if request[2]:
                    self.remember_server(address)
                self.activity.setText(tr('Verbunden mit {0}', QUrl(address).host()))
            else:
                self.activity.setText(tr('Netzwerkordner nicht erreichbar'))

    def network_failed(self, message):
        self.connection_request = None
        self.activity.setText(tr('Netzwerkverbindung fehlgeschlagen'))
        self.error(tr('Verbindung fehlgeschlagen'), message)

    def add_favorite(self):
        if virtual(self.current_location):
            self.spaces.sources_action()
            return
        if is_network_address(self.current_location):
            self.remember_server(self.current_location)
            return
        paths = self.settings.value('favorites', [], type=list)
        if self.current_path not in paths:
            paths.append(self.current_path)
            self.settings.setValue('favorites', paths)
            self.populate_places()

    def activate_place(self, item):
        if item.data(DEVICE_ROLE):
            self.devices.perform(self.devices.rows.get(item.data(DEVICE_ROLE)), 'open')
        elif item.data(Qt.UserRole + 1) == 'accounts': self.show_accounts()
        elif item.data(Qt.UserRole): self.navigate(item.data(Qt.UserRole))

    def place_menu(self, position):
        item = self.places.itemAt(position)
        if not item:
            return
        if item.data(DEVICE_ROLE):
            row = self.devices.rows.get(item.data(DEVICE_ROLE))
            if row:
                menu = QMenu(self)
                menu.addAction(tr('Öffnen'), lambda: self.devices.perform(row, 'open'))
                if row['mounts']:
                    menu.addAction(tr('Aushängen'), lambda: self.devices.perform(row, 'unmount'))
                action, title = self.devices.removal(row)
                if action == 'remove':
                    menu.addAction(title, lambda: self.devices.perform(row, 'remove'))
                menu.exec(self.places.viewport().mapToGlobal(position))
            return
        if item.data(Qt.UserRole + 1) == 'accounts':
            menu = QMenu(self)
            menu.addAction(tr('Online-Konten …'), self.show_accounts)
            menu.exec(self.places.viewport().mapToGlobal(position))
            return
        path = item.data(Qt.UserRole)
        if not path or is_place(path):
            return
        menu = QMenu(self)
        menu.addAction(tr('In neuem Tab öffnen'), lambda: self.new_tab(path))
        if not virtual(path):
            menu.addAction(tr('Eigenschaften …'), lambda: self.show_properties(path))
        if self.cloud.contains(path):
            menu.addAction(tr('Online-Konten …'), self.show_accounts)
        if path.startswith(LIBRARY):
            self.spaces.library_menu(menu, path)
        if is_network_address(path):
            menu.addAction(tr('Offline verfügbar machen …'), lambda: self.offline.add(path))
        menu.addAction(tr('Neue Bibliothek …'), self.spaces.edit_library)
        key = 'network_servers' if is_network_address(path) else 'favorites'
        favorites = self.settings.value(key, [], type=list)
        if path in favorites:
            def remove():
                current = self.settings.value(key, [], type=list)
                self.settings.setValue(key, [p for p in current if p != path])
                self.populate_places()
            menu.addAction(tr('Aus gemerkten Orten entfernen'), remove)
        menu.exec(self.places.viewport().mapToGlobal(position))

    def configure_columns(self):
        header = self.view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        size_width = max(130, self.view.fontMetrics().horizontalAdvance(tr('Berechnen')) + 32)
        for column, width in [(1, size_width), (2, 112), (3, 140), (4, 230)]:
            if column < self.proxy.columnCount():
                header.setSectionResizeMode(column, QHeaderView.Interactive)
                self.view.setColumnWidth(column, width)
        # Type is already visible in the icon/preview; save space in the default list.
        self.view.setColumnHidden(2, True)
        self.view.setColumnHidden(3, self.width() < 1180)
        self.fs.setHeaderData(0, Qt.Horizontal, tr('Name'))

    def shortcut(self, key, callback, local=False):
        shortcut = QShortcut(QKeySequence(key), self.file_stack if local else self)
        shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        shortcut.activated.connect(callback)

    def install_shortcuts(self):
        for key, callback in [('Ctrl+F', lambda: self.search.setFocus()), ('Ctrl+L', self.edit_path),
                              ('Ctrl+T', lambda: self.new_tab(self.current_location)),
                              ('Ctrl+K', self.connect_dialog),
                              ('Ctrl+1', lambda: self.set_view_mode('list')),
                              ('Ctrl+2', lambda: self.set_view_mode('grid')),
                              ('Ctrl+W', lambda: self.close_tab(self.tabs.currentIndex())),
                              ('Ctrl+Tab', lambda: self.tabs.setCurrentIndex((self.tabs.currentIndex() + 1) % self.tabs.count())),
                              ('Alt+Left', lambda: self.history(-1)), ('Alt+Right', lambda: self.history(1)),
                              ('Alt+Up', self.up),
                              ('Ctrl+H', self.toggle_hidden), ('Ctrl+Shift+N', self.mkdir),
                              ('F5', self.refresh), ('Escape', self.escape)]:
            self.shortcut(key, callback)
        for key, callback in [('Space', self.quicklook), ('Return', self.open_selected),
                              ('F2', self.rename), ('Delete', self.trash), ('Alt+Return', self.show_properties),
                              ('Ctrl+C', lambda: self.copy(False)), ('Ctrl+X', lambda: self.copy(True)),
                              ('Ctrl+V', self.paste)]:
            self.shortcut(key, callback, local=True)

    def set_view_mode(self, mode):
        mode = 'grid' if mode == 'grid' else 'list'
        self.file_stack.setCurrentWidget(self.grid if mode == 'grid' else self.view)
        self.photo_bar.setVisible(mode == 'grid')
        for name, item in self.view_buttons.items():
            item.setChecked(name == mode)
        self.settings.setValue('viewMode', mode)
        self.file_stack.currentWidget().setFocus()
        self.file_stack.currentWidget().scrollTo(self.view.currentIndex())

    def set_thumbnail_size(self, size):
        self.grid.setIconSize(QSize(size, size))
        self.grid.update_metrics()
        self.settings.setValue('thumbnailSize', size)

    def set_file_root(self, index):
        self.grid.reset_thumbnails()
        self.view.setRootIndex(index)
        self.grid.setRootIndex(index)

    def new_tab(self, path, activate=True):
        drive = str(path) if is_drive(path) else None
        collection = str(path) if virtual(path) else None
        remote = None if collection or drive else str(path) if is_network_address(path) else self.network.remote(str(path))
        if remote:
            try:
                remote = normalize_url(remote)
            except ValueError as error:
                self.error(str(error))
                remote = None
            path = str(Path.home())
        path = str(Path(path).expanduser())
        if not self.cloud.contains(path) and not Path(path).is_dir():
            path = str(Path.home())
        self.tabs_data.append({'history': [drive or collection or remote or path], 'position': 0})
        self.tabs.blockSignals(True)
        index = self.tabs.addTab('Lumen Drive' if drive else self.spaces.name(collection) if collection else server_label(remote) if remote else Path(path).name or tr('Dateisystem'))
        if activate:
            self.tabs.setCurrentIndex(index)
        self.tabs.blockSignals(False)
        if activate:
            self.switch_tab(index)
        self.session_save.start()

    def save_session(self):
        self.settings.setValue('session/tabs', [tab['history'][tab['position']] for tab in self.tabs_data])
        self.settings.setValue('session/activeTab', self.tabs.currentIndex())
        self.settings.setValue('session/splitter', self.splitter.saveState())
        self.settings.setValue('session/sortColumn', self.view.header().sortIndicatorSection())
        self.settings.setValue('session/sortDescending', self.view.header().sortIndicatorOrder() == Qt.DescendingOrder)
        self.settings.sync()

    def recovery_state(self):
        return {'tabs': [tab['history'][tab['position']] for tab in self.tabs_data],
                'active': self.tabs.currentIndex(), 'geometry': bytes(self.saveGeometry()).hex(),
                'chat': self.assistant.recovery_state() if hasattr(self, 'assistant') else None}

    def restore_recovery(self, state):
        paths = state.get('tabs', [])
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise ValueError(tr('Ungültige gespeicherte Tabs.'))
        if paths:
            self.tabs.blockSignals(True)
            self.tabs_data.clear()
            while self.tabs.count(): self.tabs.removeTab(0)
            self.tabs.blockSignals(False)
            for path in paths[:100]: self.new_tab(path, activate=False)
            index = max(0, min(len(self.tabs_data) - 1, int(state.get('active', 0))))
            self.tabs.setCurrentIndex(index); self.switch_tab(index)
        if state.get('geometry'): self.restoreGeometry(bytes.fromhex(state['geometry']))
        if state.get('chat'):
            self.ask_lumen('open', [], recovery=state['chat'])
        self.save_session()

    def switch_tab(self, index):
        if index >= 0:
            tab = self.tabs_data[index]
            self.navigate(tab['history'][tab['position']], record=False)
            self.session_save.start()

    def close_tab(self, index):
        if self.tabs.count() == 1:
            return
        self.tabs.blockSignals(True)
        self.tabs_data.pop(index)
        self.tabs.removeTab(index)
        self.tabs.blockSignals(False)
        self.switch_tab(self.tabs.currentIndex())
        self.release_unused_network()

    def release_unused_network(self):
        if self.file_job and self.file_job.isRunning(): return
        if any(virtual(t['history'][t['position']]) or is_drive(t['history'][t['position']]) for t in self.tabs_data): return
        if self.connection_request or any(is_network_address(t['history'][t['position']]) for t in self.tabs_data): return
        if not self.network.mounts: return
        self.cancel_search(); self.preview.clear(); self.grid.reset_thumbnails()
        old = self.fs
        old.setOption(QFileSystemModel.DontWatchForChanges, True)
        self.fs = QFileSystemModel(self)
        self.fs.setIconProvider(self.icon_provider)
        self.fs.setReadOnly(True); self.fs.setOption(QFileSystemModel.DontUseCustomDirectoryIcons, True)
        self.apply_hidden()
        self.fs.directoryLoaded.connect(lambda _path: self.update_count())
        self.fs.directoryLoaded.connect(self.spaces.directory_loaded)
        self.fs.directoryLoaded.connect(lambda path: self.grid.reset_thumbnails() if path == self.current_path else None)
        self.proxy.setSourceModel(self.fs)
        self.set_file_root(self.proxy.mapFromSource(self.fs.setRootPath(self.current_path)))
        old.deleteLater()
        self.network.release()

    def history(self, delta):
        tab = self.tabs_data[self.tabs.currentIndex()]
        position = tab['position'] + delta
        if 0 <= position < len(tab['history']):
            self.navigate(tab['history'][position], record=False, history_position=position)

    def navigate(self, path, record=True, history_position=None):
        try:
            path = resolve_desktop_location(path)
        except ValueError:
            self.error(tr('Ungültige Adresse.'), path)
            self.path_edit.setText(self.current_location)
            return
        if is_place(path):
            try:
                self.open_desktop_place(path)
            except ValueError:
                self.error(tr('Ungültige Adresse.'), path)
            self.path_edit.setText(self.current_location)
            return
        self.cloud.cancel_pending()
        if is_drive(path):
            self.drive.navigate(path, record, history_position); return
        self.drive.generation += 1
        if virtual(path):
            self.show_collection(path, record, history_position)
            return
        remote = str(path) if is_network_address(path) else self.network.remote(str(path))
        if remote:
            self.connect_server(remote, record, history_position=history_position)
            return
        self.cancel_connection()
        if str(path).startswith('file:'):
            path = QUrl(str(path)).toLocalFile()
        if self.cloud.contains(path):
            self.cloud.open(path, record, history_position)
            return
        self.show_folder(path, record, history_position=history_position)

    def show_folder(self, path, record=True, location=None, history_position=None):
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isdir(path) or not os.access(path, os.R_OK | os.X_OK):
            self.error(tr('Der Ordner ist nicht erreichbar oder nicht lesbar.'), path)
            return False
        self.spaces.cancel()
        self.proxy.folder_sizes.clear()
        self.source_bar.hide()
        self.results.setHorizontalHeaderLabels([tr('Name'), tr('Größe'), tr('Typ'), tr('Geändert'), tr('Ordner')])
        self.current_path = path
        self.current_location = location or path
        remote = location is not None
        tab = self.tabs_data[self.tabs.currentIndex()]
        if history_position is not None:
            tab['position'] = history_position
        if record and tab['history'][tab['position']] != self.current_location:
            tab['history'] = tab['history'][:tab['position'] + 1] + [self.current_location]
            tab['position'] += 1
        cloud = self.cloud.contains(path)
        title = server_label(location) if remote else Path(path).name or tr('Dateisystem')
        drive = self.cloud.for_path(path) if cloud else None
        if drive and path == str(drive.paths.mount): title = drive.paths.label
        self.tabs.setTabText(self.tabs.currentIndex(), title)
        self.tabs.setTabToolTip(self.tabs.currentIndex(), display_url(location) if remote else path)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.debounce.stop()
        self.cancel_search()
        self.proxy.setSourceModel(self.fs)
        self.set_file_root(self.proxy.mapFromSource(self.fs.setRootPath(path)))
        self.view.clearSelection()
        self.configure_columns()
        self.preview.clear()
        self.path_edit.setText(display_url(location) if remote else path)
        self.path_stack.setCurrentWidget(self.crumbs)
        self.build_crumbs(self.current_location)
        self.heading.setText(title)
        self.subtitle.clear()
        self.search.setPlaceholderText(tr('Suchen'))
        self.back_button.setEnabled(tab['position'] > 0)
        self.forward_button.setEnabled(tab['position'] < len(tab['history']) - 1)
        if remote:
            self.disk_label.setText(tr('{0}\n{1} verbunden', QUrl(location).host(), QUrl(location).scheme().upper()))
        else:
            storage = QStorageInfo(path)
            self.disk_label.setText(tr('{0} frei\nauf {1}', size_text(storage.bytesAvailable()), storage.displayName() or tr('diesem Laufwerk')))
        self.location_badge.setText(self.cloud.label(path) if cloud else tr('Netzwerk') if remote else tr('Lokales Laufwerk'))
        volume = self.devices.at(self.current_location)
        for i in range(self.places.count()):
            item = self.places.item(i)
            item.setSelected(item.data(DEVICE_ROLE) == volume if volume else item.data(Qt.UserRole) == self.current_location)
        self.devices.update_button()
        self.update_count()
        self.file_stack.currentWidget().setFocus()
        if tab.get('reveal_selection'):
            from files_reveal import select_requested_items
            select_requested_items(self, tab)
        self.session_save.start()
        return True

    def show_collection(self, location, record=True, history_position=None):
        self.proxy.folder_sizes.clear()
        self.cancel_connection(); self.cancel_search(); self.debounce.stop()
        self.current_location, self.current_path = location, str(Path.home())
        tab = self.tabs_data[self.tabs.currentIndex()]
        if history_position is not None: tab['position'] = history_position
        if record and tab['history'][tab['position']] != location:
            tab['history'] = tab['history'][:tab['position'] + 1] + [location]
            tab['position'] += 1
        title = self.spaces.name(location)
        self.tabs.setTabText(self.tabs.currentIndex(), title)
        self.tabs.setTabToolTip(self.tabs.currentIndex(), title)
        self.search.blockSignals(True); self.search.clear(); self.search.blockSignals(False)
        self.search.setPlaceholderText(tr('In allen Quellen suchen'))
        self.preview.clear(); self.heading.setText(title); self.subtitle.clear()
        self.path_edit.setText(location); self.path_stack.setCurrentWidget(self.crumbs)
        while self.crumb_layout.count():
            item = self.crumb_layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        self.crumb_layout.addWidget(label(title, 'muted')); self.crumb_layout.addStretch()
        self.back_button.setEnabled(tab['position'] > 0)
        self.forward_button.setEnabled(tab['position'] < len(tab['history']) - 1)
        self.disk_label.setText(tr('Dateien bleiben an ihrem Ort'))
        self.location_badge.setText(tr('Sammelfläche') if location == SHELF else tr('Gemeinsame Ansicht'))
        for i in range(self.places.count()):
            self.places.item(i).setSelected(self.places.item(i).data(Qt.UserRole) == location)
        self.source_bar.show(); self.spaces.reload(); self.session_save.start()

    def build_crumbs(self, path):
        while self.crumb_layout.count():
            item = self.crumb_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        remote = is_network_address(path)
        if remote:
            url = QUrl(path)
            paths = list(reversed(Path(url.path()).parents)) + [Path(url.path())]
            parts = []
            for part in paths:
                crumb_url = QUrl(url)
                crumb_url.setPath(str(part), QUrl.DecodedMode)
                parts.append(crumb_url.toString(QUrl.FullyEncoded))
        else:
            parts = list(reversed(Path(path).parents)) + [Path(path)]
            if Path.home() in parts:
                parts = parts[parts.index(Path.home()):]
        if len(parts) > 4:
            parts = [parts[0]] + parts[-3:]
        for i, part in enumerate(parts):
            if i:
                self.crumb_layout.addWidget(label('  ›  ', 'muted'))
            text = (Path(QUrl(part).path()).name or QUrl(part).host()) if remote else (tr('Persönlich') if part == Path.home() else part.name or tr('Rechner'))
            crumb = button(self.fontMetrics().elidedText(text, Qt.ElideMiddle, 150),
                           lambda _checked=False, p=part: self.navigate(p), tip=str(part))
            crumb.setObjectName('crumb')
            self.crumb_layout.addWidget(crumb)
        self.crumb_layout.addStretch()

    def up(self):
        if is_drive(self.current_location): return self.drive.up()
        if virtual(self.current_location):
            self.history(-1)
        elif is_network_address(self.current_location):
            url = QUrl(self.current_location)
            url.setPath(str(Path(url.path()).parent), QUrl.DecodedMode)
            self.navigate(url.toString(QUrl.FullyEncoded))
        else:
            self.navigate(Path(self.current_path).parent)

    def edit_path(self):
        self.path_stack.setCurrentWidget(self.path_edit)
        self.path_edit.setFocus()
        self.path_edit.selectAll()

    def apply_hidden(self):
        flags = QDir.AllEntries | QDir.NoDotAndDotDot | QDir.System
        if self.hidden:
            flags |= QDir.Hidden
        self.fs.setFilter(flags)

    def toggle_hidden(self):
        self.hidden = not self.hidden
        self.hidden_button.setChecked(self.hidden)
        self.settings.setValue('hidden', self.hidden)
        self.apply_hidden()
        if virtual(self.current_location) or self.search.text().strip():
            self.queue_search()
        else:
            QTimer.singleShot(50, self.update_count)

    def toggle_preview(self):
        self.set_preview_visible(self.preview_button.isChecked())
        self.settings.setValue('previewVisible', self.preview_button.isChecked())

    def set_preview_visible(self, visible):
        was_visible=self.preview.isVisible()
        self.preview.setVisible(visible)
        if visible and not was_visible and is_drive(self.current_location):
            self.preview_delay.start()

    def set_kind(self, kind):
        self.proxy.kind = kind
        self.proxy.invalidateFilter()
        for value, item in self.filter_buttons.items():
            item.setChecked(value == kind)
        self.update_count()

    def cancel_search(self):
        if self.search_job:
            self.search_job.stop.set()
            self.search_job = None

    def search_contents(self):
        if is_drive(self.current_location):
            self.activity.setText(tr('Diese Funktion benötigt einen offline verfügbaren Ordner.')); return
        from content_search_dialog import ContentSearchDialog
        root = self.spaces.choose_target() if virtual(self.current_location) else self.current_path
        if not root: return
        dialog = ContentSearchDialog(root, self.search.text(), self.hidden, self)
        dialog.folderRequested.connect(self.navigate)
        dialog.exec()
        dialog.deleteLater()

    def photo_tools(self, mode='search'):
        if is_drive(self.current_location):
            self.activity.setText(tr('Diese Funktion benötigt einen offline verfügbaren Ordner.')); return
        from photo_tools_ui import PhotoToolsDialog
        root = self.spaces.choose_target() if virtual(self.current_location) else self.current_path
        if not root: return
        dialog = PhotoToolsDialog(root, mode, self.search.text(), self)
        dialog.folderRequested.connect(self.navigate); dialog.exec(); dialog.deleteLater(); self.refresh()

    def queue_search(self, _text=None):
        self.cancel_search()
        self.spaces.cancel()
        self.subtitle.setText(tr('Suche wird aktualisiert …'))
        self.debounce.start()

    def start_search(self):
        if is_drive(self.current_location): return self.drive.render()
        self.cancel_search()
        if virtual(self.current_location):
            self.spaces.reload()
            return
        query = self.search.text().strip()
        if not query:
            self.proxy.setSourceModel(self.fs)
            self.set_file_root(self.proxy.mapFromSource(self.fs.index(self.current_path)))
            self.configure_columns()
            self.subtitle.clear()
            self.update_count()
            return
        self.results.removeRows(0, self.results.rowCount())
        self.proxy.setSourceModel(self.results)
        self.set_file_root(QModelIndex())
        self.configure_columns()
        self.preview.clear()
        self.search_errors = self.search_total = 0
        job = SearchWorker(self.current_path, query, self.hidden, self.settings.value('searchLimit', 5000, type=int))
        self.search_job = job
        self.search_jobs.append(job)
        job.batch.connect(lambda paths: self.add_results(job, paths))
        job.progress.connect(lambda count, errors: self.search_progress(job, count, errors))
        job.summary.connect(lambda count, limited, elapsed: self.search_done(job, count, limited, elapsed))
        job.finished.connect(lambda: self.release_search(job))
        self.subtitle.setText(tr('Suche läuft · Dateinamen · einschließlich Unterordnern'))
        job.start()

    def release_search(self, job):
        if job in self.search_jobs:
            self.search_jobs.remove(job)
        job.deleteLater()

    def add_results(self, job, paths):
        if self.search_job is not job:
            return
        self.proxy.setDynamicSortFilter(False)
        for path in paths:
            info = QFileInfo(path)
            items = [QStandardItem(value) for value in [info.fileName(),
                     '—' if info.isDir() else size_text(info.size()),
                     tr('Ordner') if info.isDir() else info.suffix().upper(),
                     info.lastModified().toString('dd.MM.yy HH:mm'),
                     os.path.relpath(info.absolutePath(), self.current_path)]]
            items[0].setIcon(self.icon_provider.icon(info))
            items[0].setData(path, Qt.UserRole)
            items[0].setData(info.isDir(), Qt.UserRole + 3)
            items[0].setToolTip(path)
            items[1].setData(info.size(), Qt.UserRole + 1)
            items[3].setData(info.lastModified().toMSecsSinceEpoch(), Qt.UserRole + 1)
            for item in items:
                item.setEditable(False)
            self.results.appendRow(items)
        self.proxy.setDynamicSortFilter(True)
        self.proxy.invalidate()
        self.update_count()

    def search_progress(self, job, count, errors):
        if self.search_job is job:
            self.search_errors, self.search_total = errors, count
            self.subtitle.setText(tr('Suche läuft · {0:,} Einträge geprüft · Unterordner einbezogen', count))

    def search_done(self, job, count, limited, elapsed):
        if self.search_job is job:
            self.search_job = None
            detail = tr('{0:,} Treffer · {1:.2f} s · Dateinamen in Unterordnern', count, elapsed)
            if limited:
                detail += tr(' · Limit {0:,} erreicht — Suche eingrenzen', job.limit)
            if self.search_errors:
                detail += tr(' · {0} nicht lesbare Einträge übersprungen', self.search_errors)
            self.subtitle.setText(detail)
            self.update_count()

    def update_count(self):
        if not hasattr(self, 'status'):
            return
        count = self.proxy.rowCount(self.view.rootIndex())
        selected = len(self.selected_paths())
        self.status.setText(tr('{0:,} Einträge', count) + (tr('  ·  {0} ausgewählt', selected) if selected else ''))
        empty = (tr('Suche läuft …') if self.search_job else
                 tr('Drive wird geladen …') if is_drive(self.current_location) and self.drive.loading() else
                 tr('Keine Einträge. Suche oder Filter anpassen.'))
        self.empty_label.setText(empty if count == 0 else '')
        self.empty_label.setVisible(count == 0)

    def selected_paths(self):
        return [self.proxy.path(index) for index in self.view.selectionModel().selectedRows() if index.isValid()]

    def context_paths(self):
        return [] if is_drive(self.current_location) else self.selected_paths() or ([] if virtual(self.current_location) else [self.current_path])

    def selection_changed(self, *_args):
        if hasattr(self, 'preview_delay'):
            self.preview_delay.start()
        self.update_count()

    def preview_selection(self):
        if is_drive(self.current_location):
            if self.preview.isVisible():self.drive.preview(self.selected_paths())
            return
        paths = self.selected_paths()
        if len(paths) == 1:
            remote = self.network.remote(str(Path(paths[0]).parent))
            self.preview.show_path(paths[0], display_url(remote) if remote else None)
        else:
            self.preview.clear()
            if paths:
                self.preview.title.setText(tr('{0} ausgewählt', len(paths)))
                self.preview.show_message(tr('Eine einzelne Datei auswählen,\num die Vorschau zu sehen.'))

    def open_index(self, index):
        path = self.proxy.path(index)
        if path:
            self.open_path(path)

    def open_selected(self):
        paths = self.selected_paths()
        if paths:
            self.open_path(paths[0])

    def reading_view(self):
        self.reader_stack.prepare_reader()
        return self.reader_stack

    def open_desktop_place(self, url, names=()):
        if is_device_place(url):
            from network_places import device_action
            return device_action(self, 'folders', [url])
        if url.startswith(('network:', 'remote:')):
            from network_places import ROOTS, open_view
            location = normalize_place(url)
            if location in ROOTS:
                open_view(self, location, names)
            else:
                from files_reveal import show_folders
                show_folders(self, [location])
            return
        if url.startswith('trash:'):
            return self.open_trash(normalize_place(url), names)
        from desktop_places import open_place
        open_place(self, url, names)

    def open_trash(self, location='trash:/', names=()):
        from files_trash import TrashDialog
        from lumen_activation import present
        dialog = next((view for view in self.findChildren(TrashDialog)
                       if view.location == location and view.isVisible()), None)
        if dialog is None:
            dialog = TrashDialog(self, location, names)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            def closed(_):
                if self.trash_dialog is dialog:
                    self.trash_dialog = None
            dialog.finished.connect(closed)
        else:
            dialog.request_selection(names)
        self.trash_dialog = dialog
        present(dialog)

    def open_reading_library(self):
        try: self.reading_view().open_library()
        except Exception as error: self.error(str(error))

    def open_reader(self, path):
        try: self.reading_view().open_file(path)
        except Exception as error: self.error(str(error))

    def open_path(self, path):
        if is_drive(path): return self.drive.open(path)
        if Path(path).is_dir():
            self.navigate(path)
        elif file_kind(path) == 'image':
            self.open_gallery(path)
        elif Path(path).suffix.lower() == '.zip':
            from files_archive import ArchiveDialog
            try:
                ArchiveDialog(self, path).exec()
            except (OSError, ValueError) as error:
                self.error(str(error))
        elif Path(path).suffix.lower() in ('.pdf', '.epub', '.docx', '.docm', '.xlsx', '.xlsm', '.pptx', '.pptm', '.odt', '.ods', '.odp'):
            self.open_reader(path)
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            self.error(tr('Die Datei konnte nicht geöffnet werden.'), path)

    def ask_lumen(self, action, paths, recovery=None):
        def begin(panel):
            self.drive_context_request=getattr(self,'drive_context_request',0)+1
            request_id=self.drive_context_request
            if paths and all(is_drive(path) for path in paths):
                from interop_sources import from_drive
                from interop_data import Registry
                payload=from_drive(self.drive,paths)
                registry=Registry();refs=payload['references']
                context=dict(drive_references=refs,objects=[registry.register(ref) for ref in refs],intent=action)
                from drive_references import readable,server_sources
                server=getattr(panel.backend,'execution','local')=='server'
                def selected(selection):
                    context['selection']=selection
                    if action in ('summarize','analyze') and not all(item['content_available'] for item in selection):
                        raise ValueError(tr('Diese Auswahl kann in der gewählten Ausführung nur als Metadaten besprochen werden.'))
                    import json
                    if len(json.dumps(context,ensure_ascii=False).encode())>512*1024:
                        raise ValueError(tr('Die Auswahlbeschreibung ist zu groß. Bitte weniger Einträge auswählen.'))
                    directory=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'drive-conversations'
                    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
                    panel.begin_context(action,[],directory=str(directory),drive_context=context)
                if server:
                    generation=getattr(panel.backend,'generation',None)
                    draft=panel.composer.toPlainText() if hasattr(panel,'composer') else None
                    def checked(result):
                        if (request_id!=self.drive_context_request or generation!=getattr(panel.backend,'generation',None)
                                or draft!=(panel.composer.toPlainText() if hasattr(panel,'composer') else None)):
                            return
                        config,rows,capabilities=result
                        from drive_sync import scope
                        from lumen_connect import read_config
                        if scope(read_config())!=scope(config) or getattr(panel.backend,'execution','local')!='server':
                            raise ValueError(tr('Serververbindung oder Ausführung geändert. Bitte erneut auswählen.'))
                        for source in capabilities:
                            if action in ('summarize','analyze') and source and not (source['supported'] or source.get('inspectable') is True):
                                raise ValueError(source['reason'] or tr('Diese Quelle ist nicht als Text verfügbar.'))
                        selected([dict(name=row['name'],kind='file' if ref['kind']=='drive_file' else 'folder',content_available=bool(source and (source['supported'] or source.get('inspectable') is True))) for ref,row,source in zip(refs,rows,capabilities)])
                    self.drive.work(lambda job:server_sources(refs,job),checked)
                else:
                    selected([dict(name=self.drive.entries[p][1]['name'],kind=self.drive.entries[p][0],content_available=self.drive.entries[p][0]=='file' and readable(self.drive.entries[p][1])) for p in paths])
            else:panel.begin_context(action,paths,directory=self.current_path)
        if hasattr(self, 'lumen_host'):
            begin(self.lumen_host.chat)
            self.lumen_host.show_page(0)
            return
        if not hasattr(self, 'assistant'):
            from assistant import ChatPanel
            self.assistant = ChatPanel(self.current_path, self)
            self.assistant_dock = QDockWidget('Lumen', self)
            self.assistant_dock.setObjectName('lumenDock')
            self.assistant_dock.setWidget(self.assistant)
            self.assistant_dock.setTitleBarWidget(QWidget(self.assistant_dock))
            self.assistant.closeRequested.connect(self.assistant_dock.hide)
            self.assistant.actionChanged.connect(lambda _: self.assistant_dock.setWindowTitle(self.assistant.heading.text() if self.assistant.action else 'Lumen'))
            self.assistant_dock.setAllowedAreas(Qt.RightDockWidgetArea | Qt.LeftDockWidgetArea)
            def assistant_visibility(visible):
                self.set_preview_visible(not visible and self.preview_button.isChecked())
                self.centralWidget().setMinimumWidth(1000 if visible else 0)
                self.setMinimumWidth(max(1000, self.minimumSizeHint().width()))
            self.assistant_dock.visibilityChanged.connect(assistant_visibility)
            self.addDockWidget(Qt.RightDockWidgetArea, self.assistant_dock)
            self.resizeDocks([self.assistant_dock], [440], Qt.Horizontal)
        self.assistant_dock.show()
        self.assistant_dock.raise_()
        if recovery is not None: self.assistant.restore_recovery(recovery)
        else: begin(self.assistant)

    def lumen_menu(self, menu, paths):
        from file_action_menu import add_lumen_actions
        add_lumen_actions(self,menu,paths)

    def organize_files(self, mode, paths=None):
        if self.file_job:
            self.error(tr('Bitte den laufenden Dateivorgang abwarten.'))
            return
        from organize_dialog import OrganizeDialog
        journal = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)) / 'organize-undo.json'
        root = self.current_path
        dialog = OrganizeDialog(paths or self.selected_paths(), root, mode, journal, self,
                                per_source=virtual(self.current_location))
        dialog.exec()
        dialog.deleteLater()
        self.refresh()

    def quicklook(self):
        if is_drive(self.current_location):
            self.preview.show(); return self.drive.preview(self.selected_paths())
        paths = self.selected_paths()
        if len(paths) != 1:
            return
        if file_kind(paths[0]) == 'image' and not Path(paths[0]).is_dir():
            self.open_gallery(paths[0])
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(Path(paths[0]).name + tr(' — Vorschau'))
        dialog.resize(980, 780)
        layout = QVBoxLayout(dialog)
        preview = Preview()
        layout.addWidget(preview)
        remote = self.network.remote(str(Path(paths[0]).parent))
        preview.show_path(paths[0], display_url(remote) if remote else None)
        QShortcut(QKeySequence('Space'), dialog, activated=dialog.accept)
        dialog.finished.connect(preview.cancel)
        dialog.exec()
        dialog.deleteLater()

    def open_gallery(self, path, editing=False):
        images = []
        for row in range(self.proxy.rowCount(self.view.rootIndex())):
            index = self.proxy.index(row, 0, self.view.rootIndex())
            candidate = self.proxy.path(index)
            if file_kind(candidate) != 'image':
                continue
            source = self.proxy.mapToSource(index)
            directory = self.fs.isDir(source) if self.proxy.sourceModel() is self.fs else bool(source.sibling(source.row(), 0).data(Qt.UserRole + 3))
            if not directory:
                images.append(candidate)
        if path not in images:
            images.append(path)
        self.preview.cancel()
        self.preview_delay.stop()
        dialog = Gallery(images, path, self)
        dialog.editor_button.setChecked(editing)
        dialog.exec()
        for row in range(self.proxy.rowCount(self.view.rootIndex())):
            index = self.proxy.index(row, 0, self.view.rootIndex())
            if self.proxy.path(index) == dialog.path:
                self.view.setCurrentIndex(index)
                self.file_stack.currentWidget().scrollTo(index)
                break
        dialog.deleteLater()
        self.refresh()
        self.preview_delay.stop()
        self.preview_selection()

    def size_clicked(self, index):
        if is_drive(self.current_location):
            self.activity.setText(tr('Diese Funktion benötigt einen offline verfügbaren Ordner.')); return
        if index.column() == 1 and self.proxy.directory(index):
            self.open_analysis(self.proxy.path(index), apparent=True)

    def open_analysis(self, path=None, apparent=False):
        if is_drive(self.current_location):
            self.activity.setText(tr('Diese Funktion benötigt einen offline verfügbaren Ordner.')); return
        if not path and virtual(self.current_location):
            path = self.spaces.choose_target()
            if not path: return
        dialog = DiskAnalysis(path or self.current_path, self, apparent=apparent)
        def sizes_ready(values):
            self.proxy.folder_sizes.update(values)
            self.proxy.invalidate()
        dialog.sizesReady.connect(sizes_ready)
        destination = []
        dialog.openPath.connect(destination.append)
        dialog.exec()
        dialog.deleteLater()
        if destination:
            self.navigate(destination[0])

    def copy(self, cut):
        if is_drive(self.current_location): return self.drive.copy(cut)
        paths = self.selected_paths()
        if not paths:
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
        mime.setData('application/x-kde-cutselection', b'1' if cut else b'0')
        mime.setData('x-special/gnome-copied-files', (('cut' if cut else 'copy') + '\n' +
                     '\n'.join(QUrl.fromLocalFile(path).toString() for path in paths)).encode())
        QApplication.clipboard().setMimeData(mime)
        self.activity.setText(tr('{0} zum Verschieben vorgemerkt', len(paths)) if cut else tr('{0} zum Kopieren vorgemerkt', len(paths)))

    def paste(self):
        if self.drive.paste(): return
        mime = QApplication.clipboard().mimeData()
        if not mime:
            return
        paths = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
        cut = bytes(mime.data('application/x-kde-cutselection')) == b'1'
        if paths:
            target = self.spaces.choose_target() if virtual(self.current_location) else self.current_path
            if target: self.run_operation('move' if cut else 'copy', paths, target)

    def run_operation(self, action, paths, target=None):
        if is_drive(target): return self.drive.upload(paths)
        if any(is_drive(p) for p in paths):
            self.error(tr('Drive-Dateien über Kopieren und Einfügen übertragen.')); return
        if self.file_job:
            self.error(tr('Bitte den laufenden Dateivorgang abwarten.'))
            return
        if any(self.cloud.contains(p) and not self.cloud.mounted(p) for p in [*paths, *([target] if target else [])]):
            self.error(tr('Bitte das Online-Konto zuerst über die Seitenleiste verbinden.'))
            return
        if action == 'copy':
            from transfer_panel import panel
            panel(self).enqueue(action, paths, target, portable=bool(target and (self.network.remote(target) or self.cloud.contains(target))))
            return
        job = FileWorker(action, paths, target, portable=bool(target and (self.network.remote(target) or self.cloud.contains(target))))
        self.file_job = job
        job.progress.connect(lambda name: self.activity.setText(tr('Dateivorgang: {0}', name)))
        def completed(done, errors):
            self.activity.setText(tr('{0} Einträge verarbeitet', len(done)) + (tr(' · {0} Fehler', len(errors)) if errors else ''))
            if action in ('move', 'rename') and done:
                from interop_data import Registry
                registry = Registry()
                for source in done:
                    destination = str(Path(target) / Path(source).name) if action == 'move' else target
                    from interop_paths import relocate
                    try:relocate(source, destination,registry.library.root.parent)
                    except Exception as exc:errors.append(tr('Verknüpfungen für {0} nicht aktualisiert: {1}',source,str(exc)))
            if action == 'move' and done:
                mime = QApplication.clipboard().mimeData()
                current = [u.toLocalFile() for u in mime.urls()] if mime else []
                if current == paths:
                    remaining = [p for p in paths if p not in done]
                    replacement = QMimeData()
                    replacement.setUrls([QUrl.fromLocalFile(p) for p in remaining])
                    replacement.setData('application/x-kde-cutselection', b'1')
                    QApplication.clipboard().setMimeData(replacement)
            if errors:
                self.error(tr('Nicht alle Einträge konnten verarbeitet werden.'), '\n\n'.join(errors))
            self.refresh()
        def finished():
            self.file_job = None
            job.deleteLater()
        job.completed.connect(completed)
        job.finished.connect(finished)
        job.start()

    def mkdir(self):
        if is_drive(self.current_location): return self.drive.mkdir()
        target = self.spaces.choose_target() if virtual(self.current_location) else self.current_path
        if not target: return
        name, ok = QInputDialog.getText(self, tr('Neuer Ordner'), tr('Name des Ordners:'))
        if ok:
            try:
                path = Path(target) / valid_name(name)
                self.run_operation('mkdir', [str(path)])
            except ValueError as exc:
                self.error(str(exc))

    def rename(self):
        if is_drive(self.current_location): return self.drive.rename()
        paths = self.selected_paths()
        if len(paths) > 1:
            self.organize_files('rename', paths)
            return
        if len(paths) != 1:
            return
        path = Path(paths[0])
        name, ok = QInputDialog.getText(self, tr('Umbenennen'), tr('Neuer Name:'), text=path.name)
        if ok and name != path.name:
            try:
                self.run_operation('rename', paths, str(path.with_name(valid_name(name))))
            except ValueError as exc:
                self.error(str(exc))

    def trash(self):
        if is_drive(self.current_location): return self.drive.trash()
        paths = self.selected_paths()
        if paths and QMessageBox.question(self, tr('In den Papierkorb'),
                tr('{0} ausgewählte Einträge in den Papierkorb verschieben?', len(paths)),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.run_operation('trash', paths)

    def context_menu(self, position):
        if is_drive(self.current_location): return self.drive.context_menu(position)
        view = self.file_stack.currentWidget()
        index = view.indexAt(position)
        if index.isValid() and not self.view.selectionModel().isSelected(index):
            self.view.selectionModel().select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        paths = self.selected_paths() if index.isValid() else []
        menu = self.build_context_menu(paths)
        try:
            menu.exec(view.viewport().mapToGlobal(position))
        finally:
            menu.deleteLater()

    def show_properties(self, paths=None):
        from file_properties import show
        paths = self.selected_paths() if paths is None else ([str(paths)] if isinstance(paths, (str, Path)) else paths)
        if any(self.cloud.contains(p) and not self.cloud.mounted(p) for p in paths):
            self.error(tr('Bitte das Online-Konto zuerst über die Seitenleiste verbinden.'))
            return
        show(self, paths)

    def build_context_menu(self, paths):
        from file_action_menu import build_file_menu
        return build_file_menu(self, paths)

    def refresh(self):
        if is_drive(self.current_location): return self.drive.navigate(self.current_location, record=False)
        self.proxy.folder_sizes.clear()
        self.proxy.invalidate()
        self.grid.reset_thumbnails()
        if virtual(self.current_location) or self.search.text().strip():
            self.start_search()
        else:
            # QFileSystemModel watches the current directory; preserve selection and scroll.
            self.view.viewport().update()
            QTimer.singleShot(150, self.update_count)
        self.populate_places()

    def escape(self):
        if self.connection_request:
            self.cancel_connection()
        elif self.path_stack.currentWidget() is self.path_edit:
            self.path_stack.setCurrentWidget(self.crumbs)
            self.file_stack.currentWidget().setFocus()
        elif self.search.text():
            self.search.clear()
            self.file_stack.currentWidget().setFocus()

    def show_apps(self):
        from lumen_apps import launch
        try: launch('apps')
        except (OSError, ValueError) as error: QMessageBox.warning(self, 'Lumen Apps', str(error))

    def show_accounts(self):
        open_accounts(self)
        self.populate_places()

    def show_settings(self, *, wallpaper=None):
        from settings_dialog import SettingsDialog
        dialog = SettingsDialog(self, files_settings=self.settings, page=None if wallpaper else 1)
        if wallpaper:
            dialog.wallpaper.offer(wallpaper)
            dialog.open_page(dialog.wallpaper_page)
        dialog.preferencesChanged.connect(self.reload_settings)
        dialog.exec()
        dialog.deleteLater()

    def reload_settings(self, filename=None, keys=None):
        if hasattr(self, 'assistant') and filename:
            self.assistant.reload_settings(filename, keys)
        if filename and filename != self.settings.fileName():
            return
        self.settings.sync()
        self.hidden = self.settings.value('hidden', False, type=bool)
        self.hidden_button.setChecked(self.hidden)
        self.apply_hidden()
        self.preview_button.setChecked(self.settings.value('previewVisible', True, type=bool))
        self.set_preview_visible(self.preview_button.isChecked() and not (hasattr(self, 'assistant_dock') and self.assistant_dock.isVisible()))
        self.debounce.setInterval(max(100, min(1500, self.settings.value('searchDelay', 250, type=int))))
        self.populate_places()
        if self.search.text().strip():
            self.queue_search()

    def add_workshop_action(self, menu, paths=()):
        self.settings.sync()
        if self.settings.value('documentWorkshopEnabled', False, type=bool):
            from document_workshop_ui import open_workshop
            menu.addAction(tr('Dokumentenwerkstatt …'), lambda: open_workshop(self, paths))

    def show_menu(self):
        menu = QMenu(self)
        from lumen_detail_routes import open_page
        menu.addAction(tr('Lumen Projekte'), lambda: open_page(8))
        from transfer_panel import panel
        menu.addAction(panel(self).toggleViewAction())
        menu.addAction(tr('Verlauf & Rückgängig').replace('&','&&'), lambda: self.show_activity(1))
        menu.addAction(tr('Offline verfügbare Ordner …'), self.offline.show)
        menu.addAction(tr('Dateiversionen …'), self.show_versions)
        self.add_workshop_action(menu)
        menu.addAction('Lumen Apps', self.show_apps)
        menu.addAction(tr('Einstellungen\tStrg+Komma'), self.show_settings)
        menu.addAction(tr('Online-Konten …'), self.show_accounts)
        menu.addAction(tr('Bibliotheken verwalten …'), self.spaces.library_manager)
        menu.addAction(tr('Mit Server verbinden\tStrg+K'), self.connect_dialog)
        menu.addAction(tr('Speicher analysieren'), self.open_analysis)
        menu.addAction(tr('Bilder nach Motiv suchen …'), lambda: self.photo_tools('search'))
        menu.addAction(tr('Fotos aufräumen …'), lambda: self.photo_tools('tidy'))
        menu.addAction(tr('Aktualisieren\tF5'), self.refresh)
        from interop_context import add_history
        add_history(self, menu)
        menu.addAction(tr('Versteckte Dateien\tStrg+H'), self.toggle_hidden)
        menu.addSeparator()
        menu.addAction(tr('Tastenkürzel & Info').replace('&','&&'), lambda: QMessageBox.information(self, 'Lumen Files',
            tr('Lumen Files · 0.3\n\nStrg+F  Suchen\nStrg+L  Pfad eingeben\nStrg+K  Server verbinden\nStrg+T / Strg+W  Tab öffnen / schließen\nAlt+Pfeile  Navigation\nLeertaste  Große Vorschau\nF2  Umbenennen\nStrg+C / X / V  Kopieren / Ausschneiden / Einfügen\nEntf  Papierkorb\n\nSuche: Dateinamen im aktuellen Ordner und Unterordnern. Mehrere Wörter müssen alle im Namen vorkommen. Trefferlimit unter Einstellungen → Daten und Sicherung → Dateien und Vorschau → Erweitert · Suchverhalten. Kein Volltextindex.\n\nBilder: Pfeiltasten blättern, R / Umschalt+R drehen, H spiegeln, Strg+Z rückgängig, Strg+S speichern, Entf Papierkorb, F11 Vollbild. Originale bleiben in .lumen-originals.\n\nPDFs sind blätterbar. Videos zeigen ein Standbild, Audio eine Wellenform. Wiedergabe in der Standard-App.')))
        menu.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))

    def show_versions(self, path=None):
        from versions_ui import VersionsDialog
        dialog = VersionsDialog(self, path if isinstance(path, str) else None); dialog.exec(); dialog.deleteLater()

    def show_activity(self, tab=0):
        if not hasattr(self, 'activity_dialog'):
            from files_activity import FilesActivity
            class ActivityDialog(QDialog):
                def reject(dialog):
                    if not dialog.page.can_close(): return
                    if dialog.page.busy:
                        dialog.page.status.setText(tr('Bitte die laufende Systemaktion abschließen lassen.')); return
                    super().reject()
            self.activity_dialog = ActivityDialog(self)
            self.activity_dialog.setWindowTitle(tr('Lumen Files · Übertragungen & Verlauf')); self.activity_dialog.resize(1120, 800)
            layout = QVBoxLayout(self.activity_dialog)
            self.activity_dialog.page = FilesActivity(self.activity_dialog, files_provider=lambda: self)
            layout.addWidget(self.activity_dialog.page)
        self.activity_dialog.page.tabs.setCurrentIndex(int(tab))
        self.activity_dialog.show(); self.activity_dialog.raise_(); self.activity_dialog.activateWindow()

    def error(self, message, detail=''):
        box = QMessageBox(QMessageBox.Warning, 'Lumen Files', message, QMessageBox.Ok, self)
        box.setTextFormat(Qt.PlainText)
        if detail:
            box.setDetailedText(detail)
        box.exec()

    def closeEvent(self, event):
        if self.devices.action:
            self.activity.setText(tr('Bitte die laufende Geräteaktion abwarten.'))
            event.ignore()
            return
        from files_trash import TrashDialog
        if any(view.working() for view in self.findChildren(TrashDialog)):
            self.activity.setText(tr('Im Papierkorb wird noch gearbeitet. Bitte kurz warten.')); event.ignore(); return
        if hasattr(self, 'reader_stack') and not self.reader_stack.can_close():
            event.ignore(); return
        if self.drive.jobs:
            self.activity.setText(tr('Drive-Übertragung läuft noch. Bitte kurz warten.')); event.ignore(); return
        if getattr(getattr(self, 'drive_dialog', None), 'job', None):
            self.error(tr('Drive-Übertragung läuft noch. Bitte kurz warten.')); event.ignore(); return
        if hasattr(self, 'activity_dialog') and self.activity_dialog.page.busy:
            self.error(tr('Bitte die laufende Systemaktion zuerst abschließen lassen.')); event.ignore(); return
        if hasattr(self, 'activity_dialog') and not self.activity_dialog.page.can_close():
            event.ignore(); return
        if getattr(self, '_closed', False):
            event.accept(); return
        if self.file_job and self.file_job.isRunning():
            self.error(tr('Es läuft noch ein Dateivorgang. Bitte vor dem Schließen abwarten.'))
            event.ignore()
            return
        if hasattr(self, 'assistant') and not self.assistant.can_close():
            event.ignore()
            return
        self.spaces.close()
        if hasattr(self, 'activity_dialog'): self.activity_dialog.page.shutdown()
        self.cancel_search()
        self.cancel_connection()
        self.preview.cancel()
        self.grid.reset_thumbnails()
        for job in self.search_jobs[:]:
            job.stop.set()
            if not job.wait(1500):
                self.activity.setText(tr('Suche wird beendet. Bitte gleich erneut schließen.'))
                event.ignore()
                return
        if hasattr(self, 'assistant'):
            self.assistant.tracker.interrupt()
            self.assistant.context_tools.close()
            self.assistant.backend.shutdown()
        self.settings.setValue('last_path', self.current_location)
        self.settings.setValue('geometry', self.saveGeometry())
        self.session_save.stop()
        self.server_timer.stop()
        self.save_session()
        if self.network.mounts:
            self.view.setModel(None); self.grid.setModel(None); self.proxy.setSourceModel(None)
            self.fs.directoryLoaded.disconnect()
            self.fs.setOption(QFileSystemModel.DontWatchForChanges, True)
            self.fs.deleteLater()
        self.offline.close()
        self.devices.close()
        self.cloud.close()
        self.network.close()
        self._closed = True
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'view'):
            self.view.setColumnHidden(3, self.width() < 1180)
        if hasattr(self, 'disk_label'):
            # Compact windows give this height to the places list.
            self.disk_label.setVisible(self.height() >= 700)
            self.location_badge.setVisible(self.height() >= 700)


class NavigationFilter(QObject):
    @staticmethod
    def install(window):
        app = QApplication.instance()
        if not hasattr(app, 'navigation_filter'):
            app.navigation_filter = NavigationFilter(app)
        # Only Files/Gallery widgets need navigation; never wrap internal Quick windows.
        for widget in [window, *window.findChildren(QWidget)]:
            widget.installEventFilter(app.navigation_filter)

    def eventFilter(self, receiver, event):
        kind = event.type()
        mouse = (kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick)
                 and event.button() in (Qt.BackButton, Qt.ForwardButton))
        mouse = mouse or (kind == QEvent.MouseMove
                          and bool(event.buttons() & (Qt.BackButton | Qt.ForwardButton)))
        key = kind in (QEvent.KeyPress, QEvent.KeyRelease) and event.key() in (Qt.Key_Back, Qt.Key_Forward)
        if (mouse or key) and isinstance(receiver, QWidget):
            top = receiver.window()
            window = receiver
            while window is not None and not isinstance(window, (Window, Gallery)):
                if window is top: break
                window = window.parentWidget()
            modal = QApplication.activeModalWidget()
            if (not QApplication.activePopupWidget() and (modal is None or modal is top)
                    and isinstance(window, (Window, Gallery))):
                if (mouse and kind == QEvent.MouseButtonRelease) or (key and kind == QEvent.KeyPress and not event.isAutoRepeat()):
                    back = event.button() == Qt.BackButton if mouse else event.key() == Qt.Key_Back
                    direction = -1 if back else 1
                    window.history(direction) if isinstance(window, Window) else window.step(direction)
                event.accept()
                return True
        return False


def activate_files(window, request, initial=False):
    from lumen_activation import present
    location = request.get('location')
    if (set(request) - {'location', 'select', 'settings', 'ref', 'transfer', 'transfers', 'folders', 'reveal', 'properties'} or
            (location is not None and (not isinstance(location, str) or '\0' in location)) or
            any(type(request.get(key, False)) is not bool for key in ('select', 'settings', 'transfers'))):
        raise ValueError('Invalid Files activation')
    location = resolve_desktop_location(location)
    for action in ('folders', 'reveal', 'properties'):
        if action in request:
            from files_reveal import validate_paths, show_folders, show_items, show_properties
            paths = validate_paths(request[action], folders=action == 'folders')
            if action == 'properties' or not any(is_place(path) for path in paths):
                present(window)
            {'folders': show_folders, 'properties': show_properties, 'reveal': show_items}[action](window, paths)
            return
    if request.get('transfers'):
        from transfer_panel import panel
        view = panel(window)
        view.show()
        view.raise_()
        present(window)
        return
    if request.get('transfer') is not None:
        from transfer_panel import panel
        panel(window).show_transfer(request['transfer'])
        present(window)
        return
    if request.get('ref'):
        from interop_data import Registry
        ref=Registry().resolve(request['ref'])
        from drive_references import validate
        window.drive.follow_reference(validate(ref));present(window);return
    if is_place(location):
        if request.get('select'):
            from files_reveal import show_items
            show_items(window, [location])
        else:
            window.open_desktop_place(location)
        return
    start = str(Path(location).parent) if location and Path(location).is_file() else location
    if start and not initial and not request.get('select'):
        window.new_tab(start)
    # The first show already requests focus. A second, queued compositor
    # activation can steal it back if the user immediately switches windows.
    if not initial:
        present(window)
    if request.get('select') and location:
        from files_reveal import show_items
        show_items(window, [location])
    if request.get('settings'):
        def show_settings():
            if not QApplication.activeModalWidget(): window.show_settings()
        QTimer.singleShot(0, show_settings)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=tr('Lumen Files – Dateimanager mit Lumen-Integration'))
    parser.add_argument('locations', nargs='*', help=tr('Datei, Ordner oder Netzwerkadresse'))
    parser.add_argument('--select', action='store_true')
    parser.add_argument('--transfers', action='store_true', help=tr('Alle Übertragungen anzeigen'))
    from transfer_followup import identifier
    parser.add_argument('--transfer', type=identifier, help=tr('Gespeicherte Übertragung anzeigen'))
    parser.add_argument('--ref', help=tr('Lumen-Verweis zum Drive-Original'))
    parser.add_argument('--settings', action='store_true', help=tr('Gemeinsame Lumen-Einstellungen öffnen'))
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--reveal-items', action='store_true')
    group.add_argument('--item-properties', action='store_true')
    group.add_argument('--open-folders', action='store_true')
    group.add_argument('--analyze-storage', action='store_true', help=tr('Speicher analysieren'))
    args = parser.parse_args(argv)
    try:
        args.locations = [resolve_desktop_location(value) for value in args.locations]
    except ValueError as error:
        parser.error(str(error))
    if args.analyze_storage:
        if len(args.locations) > 1 or args.select or args.transfers or args.transfer or args.ref or args.settings:
            parser.error('--analyze-storage accepts a single local folder')
        app = create_app()
        from disk_analysis import standalone
        return standalone(args.locations[0] if args.locations else None)
    special = args.reveal_items or args.item_properties or args.open_folders
    if special:
        from files_reveal import validate_paths
        try:
            validate_paths(args.locations, folders=args.open_folders)
        except ValueError as error:
            parser.error(str(error))
        if args.transfer or args.transfers or args.select or args.ref or args.settings:
            parser.error('File manager actions cannot be combined')
    elif len(args.locations) > 1:
        parser.error('Expected one location')
    args.location = args.locations[0] if args.locations else None
    if not special and is_place(args.location):
        try:
            args.location = normalize_place(args.location)
        except ValueError as error:
            parser.error(str(error))
    if args.transfers and (args.transfer or args.select or args.ref or args.settings or args.location is not None):
        parser.error('--transfers must be used on its own')
    if args.transfer is not None and (args.location is not None or args.select or args.ref or args.settings):
        parser.error('--transfer cannot be combined with a location, --select, --ref or --settings')
    from lumen_migrate import migrate_user
    migrate_user()
    app = create_app(reader_display=True)
    location = args.location
    if location and location.startswith('file:'): location = QUrl(location).toLocalFile()
    if location and not (is_place(location) or is_network_address(location) or is_drive(location) or virtual(location)):
        location = str(Path(location).expanduser().absolute())
    request = {'location': location, 'select': args.select, 'settings': args.settings, 'ref':args.ref}
    if args.transfers:
        request = {'transfers': True}
    if special:
        action = 'folders' if args.open_folders else 'reveal' if args.reveal_items else 'properties'
        request = {action: args.locations}
    if args.transfer is not None:
        request['transfer'] = args.transfer
    from files_activation import FilesActivation, open_transfer
    activation = FilesActivation('org.lumen.Files')
    if activation.running:
        if args.transfer is not None:
            open_transfer(args.transfer)
            return 0
        return activation.forward(request)
    start = str(Path(location).parent) if location and Path(location).is_file() else location
    if special and location and not Path(location).is_absolute():
        start = None
    elif args.reveal_items or args.select:
        start = str(Path(location).parent) if location else None
    window = Window(None if is_place(location) else start)
    from interop_ui import install
    install(window)
    window.show()
    activation.bind(lambda request: activate_files(window, request))
    def show_transfer(identity):
        try:
            activate_files(window, {'transfer': identity})
        except ValueError as error:
            window.error(str(error))
    activation.bind_transfer(show_transfer)
    if args.transfer is not None:
        QTimer.singleShot(0, lambda: show_transfer(args.transfer))
    else:
        QTimer.singleShot(0, lambda: activate_files(window, request, initial=True))
    from lumen_crash import attach
    attach(app, window, 'files', offer_recovery=not start and not args.settings and not args.transfer and not args.transfers)
    if not (args.settings or args.transfer or args.transfers or special or is_place(location)):
        from setup_dialog import offer_setup
        QTimer.singleShot(250, lambda: offer_setup(window))
    return app.exec()


if __name__ == '__main__': sys.exit(main())
