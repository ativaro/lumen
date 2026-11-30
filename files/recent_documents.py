"""Recent local documents published by the desktop."""
import configparser
from datetime import datetime
import os
from pathlib import Path
import xml.etree.ElementTree as ET

from PySide6.QtCore import QUrl

_MAX_XBEL = 2 * 1024**2
_last_xbel = (None, ())


def _document(url, title, updated, icon='text-x-generic'):
    value = QUrl(url)
    path = value.toLocalFile()
    if value.isLocalFile() and path.startswith('/'):
        return dict(path=path, title=title or Path(path).name, detail=str(Path(path).parent),
                    updated=updated, icon=icon)


def _bookmarks(path):
    global _last_xbel
    with path.open('rb') as source:
        st = os.fstat(source.fileno())
        if st.st_size > _MAX_XBEL:
            return ()
        key = (path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if key == _last_xbel[0]:
            return _last_xbel[1]
        xml = source.read(_MAX_XBEL + 1)
    if len(xml) > _MAX_XBEL:
        return ()
    rows = []
    for bookmark in ET.fromstring(xml).findall('bookmark')[-200:]:
        try: stamp = datetime.fromisoformat(bookmark.get('modified', '').replace('Z', '+00:00')).timestamp()
        except ValueError: stamp = 0
        row = _document(bookmark.get('href', ''), bookmark.findtext('title', ''), stamp)
        if row: rows.append(row)
    _last_xbel = (key, tuple(rows))
    return rows


def recent_documents(data=None):
    data = Path(data or os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))
    entries = {}
    try:
        entries = {row['path']: row for row in _bookmarks(data/'recently-used.xbel')}
    except (OSError, ET.ParseError):
        pass
    try:
        paths = sorted((data/'RecentDocuments').glob('*.desktop'), key=lambda p: p.stat().st_mtime, reverse=True)[:100]
        for path in paths:
            try:
                st = path.stat()
                if st.st_size > 65536: continue
                config = configparser.ConfigParser(interpolation=None)
                config.read(path, encoding='utf-8')
                entry = config['Desktop Entry']
                row = _document(entry.get('URL',''), entry.get('Name',''), st.st_mtime, entry.get('Icon','text-x-generic'))
                if row: entries[row['path']] = row
            except (OSError, configparser.Error, KeyError, UnicodeError):
                continue
    except OSError:
        pass
    return [row.copy() for row in sorted(entries.values(), key=lambda r: r['updated'], reverse=True)[:20]]
