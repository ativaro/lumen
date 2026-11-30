"""Read GIO's installed-app catalogue off the GUI thread and observe catalogue changes."""
from threading import Lock, Thread

from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot


def desktop_icon(icon, gio):
    if isinstance(icon, gio.ThemedIcon):
        for name in icon.get_names():
            if name and not any(char in name for char in '/\\:#?%') and name.isprintable():
                return name
    elif isinstance(icon, gio.FileIcon):
        path = icon.get_file().get_path()
        if path and path.startswith('/') and not path.startswith('//') and path.isprintable():
            return QUrl.fromLocalFile(path).toString(QUrl.FullyEncoded)
    return 'application-x-executable'


class ApplicationCatalogue(QObject):
    changed = Signal()
    _loaded = Signal(object)
    _invalidated = Signal()

    def __init__(self, applications, parent, active):
        super().__init__(parent)
        self.rows = sorted((row if len(row) == 3 else (*row, row[1].removesuffix('.desktop'))
                            for row in applications or ()), key=lambda app: app[0].casefold())
        self.ready = applications is not None
        self.pending = False
        self.dirty = not self.ready
        self.active = active
        self.failed = False
        self.closed = False
        self.monitor = None
        self.monitor_handler = 0
        self._lifecycle = Lock()
        self._loaded.connect(self._finished, Qt.QueuedConnection)
        self._invalidated.connect(self._stale, Qt.QueuedConnection)

    def start(self):
        if self.closed or not self.active() or not self.dirty or self.pending:
            return
        self.dirty = False
        self.pending = True
        Thread(target=self._read, name='lumen-search-apps', daemon=True).start()

    def _read(self):
        # Ordinary Python threads use the default GLib main context, driven by the Qt event loop.
        try:
            from gi.repository import Gio
            if self.monitor is None:
                monitor = Gio.AppInfoMonitor.get()
                handler = monitor.connect('changed', self._notify_change)
                with self._lifecycle:
                    if self.closed:
                        monitor.disconnect(handler)
                        return
                    self.monitor, self.monitor_handler = monitor, handler
            rows = sorted(((app.get_display_name(), app.get_id(), desktop_icon(app.get_icon(), Gio))
                           for app in Gio.AppInfo.get_all() if app.should_show() and app.get_id()),
                          key=lambda app: app[0].casefold())
        except (ImportError, OSError, RuntimeError, ValueError):
            rows = None
        with self._lifecycle:
            if not self.closed:
                self._loaded.emit(rows)

    def _notify_change(self, _monitor):
        if not self.closed:
            self._invalidated.emit()

    @Slot()
    def _stale(self):
        self.dirty = True
        self.start()

    @Slot(object)
    def _finished(self, rows):
        self.pending = False
        if self.closed:
            return
        if self.dirty and self.active() and rows is not None:
            self.start()
            return
        changed = not self.ready or self.rows != rows or self.failed != (rows is None)
        self.failed = rows is None
        self.rows = rows or []
        self.ready = True
        if self.active() and changed:
            self.changed.emit()
        if self.failed:
            self.dirty = True
        else:
            self.start()

    def close(self):
        with self._lifecycle:
            self.closed = True
        if self.monitor_handler:
            self.monitor.disconnect(self.monitor_handler)
            self.monitor_handler = 0
