"""Removable media in the Files sidebar, refreshed by system-bus events."""
import json
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Qt, Slot, SLOT
from PySide6.QtDBus import QDBusConnection, QDBusServiceWatcher
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QListWidgetItem

from lumen_i18n import tr, worker_process
from lumen_launch import executable
from lumen_qt import is_deleted

SERVICE = 'org.freedesktop.UDisks2'
DEVICE_ROLE = Qt.UserRole + 2


class Devices(QObject):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.rows = {}
        self.scan = None
        self.action = None
        self.pending = False
        self.closed = False
        self.generation = 0
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self.refresh)
        bus = QDBusConnection.systemBus()
        self.watcher = QDBusServiceWatcher(SERVICE, bus, parent=self)
        self.watcher.serviceOwnerChanged.connect(lambda *_: self.schedule())
        for iface, signal in [('org.freedesktop.DBus.ObjectManager', 'InterfacesAdded'),
                              ('org.freedesktop.DBus.ObjectManager', 'InterfacesRemoved'),
                              ('org.freedesktop.DBus.Properties', 'PropertiesChanged')]:
            bus.connect(SERVICE, '', iface, signal, self, SLOT('schedule()'))
        self.refresh_timer.start(0)

    @Slot()
    def schedule(self):
        if self.closed:
            return
        self.pending = True
        if not self.refresh_timer.isActive():
            self.refresh_timer.start(150)

    def run(self, args, done):
        proc = worker_process(self)
        def finished(code, status=QProcess.NormalExit):
            if is_deleted(proc) or is_deleted(self) or is_deleted(self.host) or proc.property('handled'):
                return
            proc.setProperty('handled', True)
            proc.deleteLater()
            if self.closed:
                return
            data = bytes(proc.readAllStandardOutput())
            error = bytes(proc.readAllStandardError()).decode(errors='replace').strip()
            result = None
            if code == 0 and status == QProcess.NormalExit:
                try:
                    result = json.loads(data)
                except ValueError:
                    error = tr('Geräteantwort konnte nicht gelesen werden.')
            done(result, error)
        proc.finished.connect(finished)
        proc.errorOccurred.connect(lambda err: finished(1) if err == QProcess.FailedToStart else None)
        try:
            program = executable('lumen-volumes')
        except OSError:
            QTimer.singleShot(0, proc, lambda: finished(1))
        else:
            proc.start(program, args)
        return proc

    def refresh(self):
        if self.closed:
            return
        if self.scan or self.action:
            self.pending = True
            return
        self.pending = False
        generation = self.generation
        def received(rows, _):
            self.scan = None
            if generation != self.generation:
                self.schedule()
                return
            if isinstance(rows, list):
                updated = {row['id']: row for row in rows}
            else:
                updated = {}
            if updated != self.rows:
                old_paths = self.paths()
                self.rows = updated
                host = self.host
                host.populate_places()
                if rows is not None and host.current_location == host.current_path:
                    if any(Path(host.current_path).is_relative_to(p) for p in old_paths - self.paths()):
                        host.navigate(str(Path.home()))
            if self.pending:
                self.schedule()
        self.scan = self.run(['list'], received)

    def close(self):
        self.closed = True
        self.refresh_timer.stop()
        if self.scan and not is_deleted(self.scan):
            self.scan.kill()
        self.scan = None

    def paths(self):
        return {p for r in self.rows.values() for p in r['mounts']}

    def at(self, location):
        path = Path(location)
        return max(((len(Path(m).parts), r['id']) for r in self.rows.values()
                    for m in r['mounts'] if path.is_relative_to(m)), default=(0, None))[1]

    def append(self, places):
        if not self.rows:
            return
        heading = QListWidgetItem(tr('Wechseldatenträger'))
        heading.setFlags(Qt.NoItemFlags)
        places.addItem(heading)
        for row in sorted(self.rows.values(), key=lambda r: (r['name'].casefold(), r['id'])):
            item = QListWidgetItem(QIcon.fromTheme('drive-removable-media'), row['name'])
            path = next(iter(row['mounts']), '')
            item.setData(Qt.UserRole, path)
            item.setData(DEVICE_ROLE, row['id'])
            item.setToolTip(path or tr('Zum Öffnen einhängen'))
            places.addItem(item)

    def selected(self):
        items = self.host.places.selectedItems()
        return self.rows.get(items[0].data(DEVICE_ROLE)) if items else None

    @staticmethod
    def removal(row):
        if row and row['remove']:
            return 'remove', tr('Medium auswerfen') if row['remove'] == 'Eject' else tr('Sicher entfernen')
        if row and row['mounts']:
            return 'unmount', tr('Aushängen')
        return None, ''

    def update_button(self):
        row = self.selected()
        action, title = self.removal(row)
        button = self.host.device_action
        button.setVisible(bool(action))
        if action:
            button.setText(title)
            button.setAccessibleName(title + ' · ' + row['name'])
            button.setToolTip(button.accessibleName())
            button.setEnabled(self.action is None)

    def remove_selected(self):
        row = self.selected()
        op, _ = self.removal(row)
        if op:
            self.perform(row, op)

    def perform(self, row, op):
        if not row or self.action or self.rows.get(row['id']) != row:
            return
        self.generation += 1
        host = self.host
        tab = host.tabs_data[host.tabs.currentIndex()]
        location = host.current_location
        host.activity.setText({'open': tr('Datenträger wird geöffnet …'),
                               'remove': tr('Medium wird sicher entfernt …'),
                               'unmount': tr('Dateisystem wird ausgehängt …')}[op])
        def completed(result, detail):
            self.action = None
            self.update_button()
            self.schedule()
            if not isinstance(result, dict):
                status = tr('Geräteaktion fehlgeschlagen.')
                if detail.startswith('UNMOUNTED '):
                    status = tr('Dateisystem ausgehängt.')
                    message = tr('Dateisystem ausgehängt. Bitte vor dem Abziehen erneut sicher entfernen.')
                    detail = detail.removeprefix('UNMOUNTED ')
                elif any(word in detail.lower() for word in ('busy', 'in use', 'belegt', 'device_in_use')):
                    message = tr('Das Laufwerk wird noch verwendet. Schließe offene Dateien und prüfe laufende Übertragungen.')
                elif detail == 'DEVICE_CHANGED':
                    message = tr('Der Datenträger hat sich geändert. Bitte erneut auswählen.')
                else:
                    message = tr('Die Geräteaktion konnte nicht abgeschlossen werden.')
                host.activity.setText(status)
                host.error(message, detail)
            elif op == 'open':
                if not row['mounts']:
                    self.rows[row['id']] = {**row, 'mounts': [result['path']]}
                    host.populate_places()
                if tab is host.tabs_data[host.tabs.currentIndex()] and location == host.current_location:
                    host.navigate(result['path'])
                host.activity.setText(tr('Datenträger verfügbar.'))
            else:
                host.activity.setText({'Unmount': tr('Dateisystem ausgehängt.'),
                                       'PowerOff': tr('Das Laufwerk kann jetzt abgezogen werden.'),
                                       'Eject': tr('Medium ausgeworfen.')}[result['done']])
        self.action = self.run([op, row['id'], row['token']], completed)
        self.update_button()
