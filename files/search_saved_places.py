"""Search the bookmarks already owned by Lumen Files. Only activation opens a location."""
import hashlib
import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QSettings, QUrl

from lumen_detail_routes import open_folder
from lumen_i18n import tr
from network_addresses import normalize_url, server_label


def _safe_text(text):
    return all(unicodedata.category(char) not in ('Cc', 'Cs', 'Zl', 'Zp')
               and unicodedata.bidirectional(char) not in ('LRE', 'RLE', 'LRO', 'RLO', 'PDF', 'LRI', 'RLI', 'FSI', 'PDI')
               for char in text)


def _url_path(url):
    parts = [unquote(part, errors='strict') for part in url.path(QUrl.FullyEncoded).split('/')]
    if any(part in ('.', '..') or '/' in part or not _safe_text(part) for part in parts):
        raise ValueError('Invalid folder URL')
    return '/'.join(parts)


def saved_target(key, value):
    """Return only local paths or Files network-folder URLs. Never touch the destination."""
    if not isinstance(value, str) or not value or len(value) > 8192 or not _safe_text(value):
        return None
    if key == 'favorites':
        if value[:5].lower() == 'file:':
            url = QUrl(value, QUrl.StrictMode)
            if not url.isValid() or url.authority() or url.hasQuery() or url.hasFragment():
                return None
            try:
                value = _url_path(url)
            except ValueError:
                return None
        if not value.startswith('/') or value.startswith('//') or '..' in value.split('/'):
            return None
        return str(Path(value))
    if key != 'network_servers':
        return None
    try:
        url = QUrl(normalize_url(value))
        username = unquote(url.userName(QUrl.FullyEncoded), errors='strict')
        if ':' in username or not _safe_text(username):
            return None
        _url_path(url)
    except ValueError:
        return None
    return url.toString(QUrl.FullyEncoded)


@dataclass(frozen=True)
class _Place:
    target: str
    title: str
    detail: str
    icon: str
    title_folded: str
    searchable: str


def _server_places(values):
    # A login belongs to the address, even when the visible folder has the same name.
    # Group only aliases that Files itself opens as the same folder.
    endpoints = {}
    for raw in values:
        target = saved_target('network_servers', raw)
        if target is None:
            continue
        url = QUrl(target)
        account = url.userName(QUrl.FullyDecoded)
        url.setUserInfo(None)
        endpoint = url.toString(QUrl.FullyEncoded).rstrip('/')
        accounts = endpoints.setdefault(endpoint, {})
        if account not in accounts or len(target) < len(accounts[account]):
            accounts[account] = target

    for endpoint, accounts in endpoints.items():
        for account, target in accounts.items():
            display = QUrl(target)
            display.setUserInfo(None)
            shown = display.toDisplayString()
            base_title = server_label(target)
            title = base_title
            if len(accounts) > 1:
                title = (tr('Konto {account} · {title}', account=account, title=base_title) if account else
                         tr('Standardanmeldung · {title}', title=base_title))
            key = endpoint + '\0' + account
            detail = tr('Gemerkter Server · {address}', address=shown)
            yield key, _Place(target, title, detail, 'network-server', base_title.casefold(),
                              (base_title + ' ' + shown).casefold())


def _places(favorites, servers):
    for raw in favorites:
        target = saved_target('favorites', raw)
        if target is None:
            continue
        title = Path(target).name or target
        detail = tr('Gemerkter Ordner · {path}', path=target)
        yield target, _Place(target, title, detail, 'folder-favorites', title.casefold(),
                             (title + ' ' + target).casefold())
    yield from _server_places(servers)


class SavedPlaces:
    def __init__(self, settings=None):
        self._default_settings = settings is None
        self.settings = settings if settings is not None else QSettings('Lumen', 'Files')
        self._places = {}
        self._fingerprint = None
        self._read_error = None

    def watch_paths(self):
        filename = Path(self.settings.fileName())
        return filename, filename.parent

    def refresh(self):
        if self._read_error is not None:
            if self._read_error == self._file_stamp():
                return False
            # QSettings retains its first error even after another process repairs the file.
            self.settings = (QSettings('Lumen', 'Files') if self._default_settings else
                             QSettings(self.settings.fileName(), self.settings.format()))
        self.settings.sync()
        keys = ('favorites', 'network_servers')
        raw_values = [[v for v in self.settings.value(key, [], type=list) if isinstance(v, str) and len(v) <= 8192]
                      for key in keys]
        if self.settings.status() != QSettings.NoError:
            self._read_error = self._file_stamp()
            self._fingerprint = None
            changed = bool(self._places)
            self._places.clear()
            return changed
        self._read_error = None
        # Invalid legacy entries can contain credentials. Retain only a digest of the input.
        fingerprint = hashlib.sha256(json.dumps(raw_values, ensure_ascii=True).encode('ascii')).digest()
        if self._fingerprint == fingerprint:
            return False
        self._fingerprint = fingerprint
        places = {hashlib.sha256(key.encode()).hexdigest(): place for key, place in _places(*raw_values)}
        changed = places != self._places
        self._places = places
        return changed

    def _file_stamp(self):
        try:
            info = Path(self.settings.fileName()).stat()
        except OSError:
            return ()
        return info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size

    def matches(self, query, limit=6):
        folded = query.strip().casefold()
        if not folded or limit < 1:
            return []
        terms = folded.split()
        hits = [(place.title_folded != folded, not place.title_folded.startswith(folded),
                 place.title_folded, place.title.casefold(), place.title, identity, place)
                for identity, place in self._places.items()
                if all(term in place.searchable for term in terms)]
        return [dict(title=place.title, detail=place.detail, icon=place.icon, kind='place', value=identity)
                for *_, identity, place in sorted(hits)[:limit]]

    def local_path(self, identity):
        place = self._places.get(identity)
        return place.target if place and place.target.startswith('/') else ''

    def activate(self, identity):
        self.refresh()
        place = self._places.get(identity)
        if place is None:
            raise ValueError(tr('Dieser Ort ist in Lumen Files nicht mehr gemerkt.'))
        open_folder(place.target)
