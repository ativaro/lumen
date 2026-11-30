"""Local path entry in the global search. Blocking filesystem reads run in Rust."""
import os
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl

from lumen_i18n import tr
from settings_process import SettingsProcess


def local_path(text, directory):
    """None is a normal search. An empty result is an invalid local address."""
    if text.lower().startswith('file:'):
        url = QUrl(text, QUrl.StrictMode)
        if (not url.isValid() or url.authority().lower() not in ('', 'localhost')
                or url.hasQuery() or url.hasFragment()):
            return ''
        path = url.path(QUrl.FullyDecoded)
    elif text.startswith('/') or text == '~' or text.startswith('~/'):
        path = os.path.expanduser(text)
    elif text in ('.', '..') or text.startswith(('./', '../')):
        path = os.path.join(directory, text)
    else:
        return None
    return path if path.startswith('/') and not path.startswith('//') and '\0' not in path else ''


class PathSearch:
    def __init__(self, controller):
        self.controller = controller
        self.worker = SettingsProcess(controller, 'lumen-path-search')
        self.timer = QTimer(controller, singleShot=True, interval=120)
        self.timer.timeout.connect(self.lookup)
        self.path = ''
        self.open_requested = False

    def cancel(self):
        self.timer.stop()
        self.worker.cancel()
        self.path = ''
        self.open_requested = False

    def start(self, path, delayed, enabled):
        self.path = path if enabled else ''
        c = self.controller
        c.set_hint(tr('Strg+Enter öffnet die Frage im Gespräch.'))
        if not enabled:
            message = tr('Die Dateisuche ist ausgeschaltet.')
        elif not path:
            message = tr('Gib einen lokalen Dateipfad ein.')
        else:
            message = tr('Pfad wird geprüft …')
        c._results = [c.result(c.query, message, 'path-wait' if self.path else 'path-info', self.path, 'folder')]
        c.publish_results()
        if self.path:
            if delayed:
                self.timer.start()
            else:
                self.lookup()

    def open_when_ready(self):
        self.open_requested = True
        if self.timer.isActive():
            self.timer.stop()
            self.lookup()

    def lookup(self):
        self.worker.run([], self.loaded, timeout_ms=2500, payload=self.path)

    def loaded(self, reply):
        c = self.controller
        if not self.path or c.conversation or c._hidden:
            return
        exact = reply.get('exact')
        entries = ([exact] if exact else []) + reply.get('matches', [])
        c._results = []
        for entry in entries:
            path = entry['path']
            name = Path(path).name or path
            folder = entry['directory']
            action = tr('Ordner in Lumen Files öffnen') if folder else tr('In Lumen Files markieren')
            c._results.append(c.result(name, action, 'folder' if folder else 'reveal', path,
                                       'folder' if folder else 'text-x-generic'))
        if not entries:
            message = (tr('Pfad nicht gefunden.') if 'matches' in reply else
                       tr('Pfad konnte nicht gelesen werden.'))
            c._results.append(c.result(c.query, message, 'path-info', self.path, 'folder'))
        c._selection = 0
        c.publish_results()
        if self.open_requested:
            self.open_requested = False
            if exact:
                c.submit(False)
