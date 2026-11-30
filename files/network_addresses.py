"""Validate and display Files network addresses without opening a connection."""
import re
from PySide6.QtCore import QUrl
from lumen_i18n import tr


SCHEMES = {'smb', 'sftp', 'webdav', 'webdavs', 'ftp', 'nfs'}
ALIASES = {'http': 'webdav', 'https': 'webdavs', 'dav': 'webdav', 'davs': 'webdavs'}


def is_network_address(value):
    value = str(value).strip()
    return value.startswith('\\\\') or bool(re.match(r'^[a-zA-Z][\w+.-]*://', value)) and not value.startswith('file:')


def normalize_url(value):
    """Validate before connecting or persisting. Passwords belong to KDE's auth UI."""
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(tr('Die Adresse enthält ungültige Steuerzeichen.'))
    value = value.strip()
    if value.startswith('\\\\'):
        value = 'smb://' + value[2:].replace('\\', '/')
    url = QUrl(value, QUrl.StrictMode)
    url.setScheme(ALIASES.get(url.scheme(), url.scheme()))
    if not url.isValid() or url.scheme() not in SCHEMES or not url.host() or url.port() == 0:
        raise ValueError(tr('Bitte eine gültige SMB-, SFTP-, WebDAV-, FTP- oder NFS-Adresse mit Server eingeben.'))
    if url.password() or ':' in url.userInfo():
        raise ValueError(tr('Bitte das Passwort aus der Adresse entfernen. KDE fragt es bei der Anmeldung ab.'))
    if url.hasQuery() or url.hasFragment():
        raise ValueError(tr('Bitte eine Ordneradresse ohne ? oder # verwenden; im Dateinamen diese Zeichen URL-kodieren.'))
    if not url.path():
        url.setPath('/')
    return url.toString(QUrl.FullyEncoded)


def display_url(value):
    url = QUrl(value)
    url.setPassword('')
    return url.toDisplayString()


def server_label(value):
    url = QUrl(value)
    name = url.path().rstrip('/').rsplit('/', 1)[-1]
    return f'{name} · {url.host()}' if name else url.host()
