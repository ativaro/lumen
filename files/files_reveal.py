"""Desktop file-manager requests use the same tabs and selection as Files."""
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QItemSelectionModel, QStandardPaths, QTimer, QUrl

from network import Network, normalize_url
from lumen_i18n import tr


DEVICE_SCHEMES = ('afc', 'bluetooth', 'kdeconnect', 'mtp')


def is_device_place(value):
    if not isinstance(value, str):
        return False
    scheme = value.partition(':')[0]
    return ':' in value and (scheme in DEVICE_SCHEMES or
                             (scheme == 'smb' and not QUrl(value, QUrl.StrictMode).authority()))


def is_place(value):
    return isinstance(value, str) and (value.startswith(('recentlyused:', 'tags:', 'trash:', 'remote:', 'network:'))
                                       or is_device_place(value))


def _validated_place_url(value):
    url = QUrl(value, QUrl.StrictMode)
    encoded = url.path(QUrl.FullyEncoded)
    if (not url.isValid() or (not is_device_place(value) and url.authority())
            or url.userInfo() or '@' in url.authority() or url.port() != -1 or url.hasQuery() or url.hasFragment()
            or (encoded and not encoded.startswith('/') and url.scheme() != 'desktop') or '//' in encoded):
        raise ValueError('Invalid desktop collection')
    for part in encoded.split('/'):
        name = unquote(part, errors='strict')
        if name in ('.', '..') or '/' in name or '\0' in name:
            raise ValueError('Invalid desktop collection path')
    return url


def resolve_desktop_location(value):
    if not isinstance(value, str) or value[:8].lower() != 'desktop:':
        return value
    # KDE passes %u in display form, with literal spaces but escaped delimiters.
    url = _validated_place_url(value.replace(' ', '%20'))
    base = Path(QStandardPaths.writableLocation(QStandardPaths.DesktopLocation))
    if not base.is_absolute():
        raise ValueError('Desktop folder is unavailable')
    return str(base / url.path(QUrl.FullyDecoded).lstrip('/'))


def normalize_place(value):
    if not is_place(value):
        raise ValueError('Invalid desktop collection')
    url = _validated_place_url(value)
    encoded = url.path(QUrl.FullyEncoded)
    top = unquote(encoded.strip('/').split('/', 1)[0])
    if url.scheme() == 'trash' and top:
        volume, sep, name = top.partition('-')
        if (not sep or not (volume.isascii() and volume.isdigit() and len(volume) <= 20)
                or int(volume) >= 2**64 or name in ('', '.', '..')):
            raise ValueError('Invalid trash entry')
    url.setPath(encoded.rstrip('/') or '/', QUrl.StrictMode)
    if not url.authority():
        url.setAuthority(None)
    return url.toString(QUrl.FullyEncoded)


def entry_parts(value):
    if not isinstance(value, str) or not value or '\0' in value:
        raise ValueError('Expected an absolute path or a network file URL')
    if Path(value).is_absolute():
        path = Path(value)
        return str(path.parent), path.name
    url = QUrl(normalize_url(value))
    encoded = url.path(QUrl.FullyEncoded).rstrip('/')
    for part in encoded.split('/'):
        name = unquote(part, errors='strict')
        if name in ('.', '..') or '/' in name or '\0' in name:
            raise ValueError('Invalid network file path')
    parent, _, last = encoded.rpartition('/')
    url.setPath(parent or '/', QUrl.StrictMode)
    return url.toString(QUrl.FullyEncoded), unquote(last, errors='strict')


def validate_paths(paths, folders=False):
    if not isinstance(paths, list) or not 0 < len(paths) <= 256:
        raise ValueError('Expected one to 256 file locations')
    paths = [resolve_desktop_location(path) for path in paths]
    for path in paths:
        if is_place(path):
            normalize_place(path)
        else:
            entry_parts(path)
    return paths


def place_member(value):
    location = normalize_place(value)
    if location.endswith(':/') or location in ('recentlyused:/files', 'recentlyused:/locations'):
        return location, ''
    parent, _, name = location.rpartition('/')
    return normalize_place(parent), unquote(name)


def show_items(window, paths):
    if any(path.startswith(('remote:', 'network:')) or is_device_place(path) for path in paths):
        from network_places import dispatch
        dispatch(window, paths, 'items', show_items)
        return
    groups = defaultdict(list)
    places = defaultdict(list)
    for path in paths:
        if is_place(path):
            parent, name = place_member(path)
            places[parent].append(name)
        else:
            parent, name = entry_parts(path)
            groups[parent].append(name)
    if groups:
        open_tabs(window, groups)
    for place, names in places.items():
        window.open_desktop_place(place, [name for name in names if name])


def show_folders(window, paths):
    if any(path.startswith(('remote:', 'network:')) or is_device_place(path) for path in paths):
        from network_places import dispatch
        dispatch(window, paths, 'folders', show_folders)
        return
    from file_spaces import canonical
    folders = {canonical(path): [] for path in paths if not is_place(path)}
    if folders:
        open_tabs(window, folders)
    for place in dict.fromkeys(path for path in paths if is_place(path)):
        window.open_desktop_place(place)


def open_tabs(window, groups):
    current = window.tabs.currentIndex()
    for parent, names in groups.items():
        index = next((i for i, tab in enumerate(window.tabs_data)
                      if tab['history'][tab['position']] == parent), -1)
        if index < 0:
            window.new_tab(parent, activate=False)
            index = window.tabs.count() - 1
        if names:
            window.tabs_data[index]['reveal_selection'] = (parent, names)
    if index == current:
        window.switch_tab(index)
    else:
        window.tabs.setCurrentIndex(index)


def select_requested_items(window, tab):
    pending = tab.get('reveal_selection')
    if pending and pending[0] in (window.current_location, window.current_path):
        paths = [str(Path(window.current_path) / name) for name in pending[1] if name]
        if paths:
            select_in_folder(window, window.current_path, paths, tab, pending)
        else:
            del tab['reveal_selection']


def show_properties(window, paths):
    """Resolve each remote parent once, asynchronously, before opening one properties dialog."""
    if any(path.startswith(('remote:', 'network:')) or is_device_place(path) for path in paths):
        from network_places import dispatch
        dispatch(window, paths, 'properties', show_properties)
        return
    trashed = [path for path in paths if path.startswith('trash:')]
    if trashed:
        from files_trash import inspect_trash
        remaining = [path for path in paths if not path.startswith('trash:')]
        inspect_trash(window, trashed, (lambda: show_properties(window, remaining)) if remaining else None)
        return
    if any(is_place(path) for path in paths):
        from desktop_places import inspect_places
        inspect_places(window, paths, lambda resolved: show_properties(window, resolved))
        return
    if all(Path(path).is_absolute() for path in paths):
        QTimer.singleShot(0, window, lambda: window.show_properties(paths))
        return
    parts = [entry_parts(path) for path in paths]
    parents = iter(dict.fromkeys(parent for parent, _ in parts if not Path(parent).is_absolute()))
    mounted = {}
    network = Network(window)

    def next_parent():
        parent = next(parents, None)
        if parent is not None:
            network.mount(parent)
            return
        local = [str(Path(mounted.get(parent, parent)) / name) for parent, name in parts]
        window.network.mounts.update(network.mounts)
        network.deleteLater()
        QTimer.singleShot(0, window, lambda: window.show_properties(local))

    def connected(parent, path):
        mounted[parent] = path
        next_parent()

    def failed(reason):
        window.network.mounts.update(network.mounts)
        network.deleteLater()
        QTimer.singleShot(0, window, lambda: window.error(tr('Verbindung fehlgeschlagen'), reason))

    network.connected.connect(connected)
    network.failed.connect(failed)
    QTimer.singleShot(0, network, next_parent)


def select_in_folder(window, parent, wanted, tab, pending):
    model = window.fs
    view = window.view
    timer = QTimer(window)
    timer.setSingleShot(True)

    def stop():
        try:
            model.directoryLoaded.disconnect(loaded)
        except (RuntimeError, TypeError):
            pass
        timer.deleteLater()

    def select():
        if (window.current_path != parent or window.fs is not model or
                window.tabs_data[window.tabs.currentIndex()] is not tab or tab.get('reveal_selection') is not pending):
            return True
        rows = [window.proxy.mapFromSource(model.index(p)) for p in wanted]
        if not all(index.isValid() for index in rows):
            return False
        view.clearSelection()
        for index in rows:
            view.selectionModel().select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        view.scrollTo(rows[0])
        del tab['reveal_selection']
        return True

    def loaded(folder):
        if folder == parent and select():
            stop()

    if select():
        timer.deleteLater()
    else:
        model.directoryLoaded.connect(loaded)
        timer.timeout.connect(stop)
        timer.start(5000)
