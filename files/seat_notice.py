"""The one calm line that tells the person her changes are proposals until the connection is restored once.

Without her own key of this desktop (`seat.json`, issued when she connects the desktop in her browser) the Server
does not count what she types in the conversation or in the apps' windows as hers: Lumen then proposes changes
instead of making them. Shown by the conversation (assistant, search) and by every window of a Server app, with
the way out. `state` is what the service reported: "used" (nothing to say), "missing" (not connected once more yet:
an older connection, or one made by an exported key) or "rejected" (the Server refused the key and the request went on with the device token: it does not know the key
any more, or knows no keys at all).
"""
from lumen_i18n import tr

WAY = ('Dazu die Verbindung unter Einstellungen → Verbindungen und Geräte → Serververbindung trennen und im Server unter Einstellungen → Verbindungen und Geräte → Geräte '
       '„Verbindung wiederherstellen“ wählen.')
MISSING = ('Änderungen legt Lumen in diesem Gespräch als Vorschlag an, bis die Verbindung einmal wiederhergestellt ist. '
           + WAY)
REJECTED = ('Der Server kennt den Schlüssel dieser Anwendung nicht mehr. Änderungen legt Lumen in diesem Gespräch als '
            'Vorschlag an, bis die Verbindung einmal wiederhergestellt ist. ' + WAY)
# The apps' windows say the same of what Lumen does in them.
WINDOW_MISSING = MISSING.replace('in diesem Gespräch', 'in diesem Fenster')
WINDOW_REJECTED = REJECTED.replace('in diesem Gespräch', 'in diesem Fenster')


def text(state, window=False):
    """The line for `state`, translated; empty when there is nothing to say."""
    if state == 'missing':
        return tr(WINDOW_MISSING if window else MISSING)
    if state == 'rejected':
        return tr(WINDOW_REJECTED if window else REJECTED)
    return ''
