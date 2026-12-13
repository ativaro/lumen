"""Native settings for the existing background synchronizers."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, QProcess, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QCheckBox, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from lumen_apps import launch
from lumen_i18n import tr, worker_environment, worker_process
from tools_ui import button, label


HELPER = str(Path(__file__).with_name('sync_settings.py'))


class SyncWrite(QObject):
    completed = Signal(bool)

    def start(self, request):
        # Hand the complete action to the existing helper before returning to Qt.
        # A normal close of the last window can then release the GUI process.
        try:
            job = subprocess.Popen([sys.executable, HELPER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True, env=worker_environment())
        except OSError:
            self.completed.emit(False)
            return
        try:
            job.stdin.write(json.dumps({**request, 'reply': 'outcome'}).encode())
            job.stdin.close()
        except BrokenPipeError:
            pass

        def receive():
            with job:
                raw = job.stdout.read()
                code = job.wait()
            try:
                success = code == 0 and json.loads(raw).get('ok') is True
            except (ValueError, AttributeError):
                success = False
            self.completed.emit(success)

        threading.Thread(target=receive, daemon=True).start()


class SyncOverview(QWidget):
    def __init__(self, parent, heading=True):
        super().__init__(parent)
        self.setObjectName('syncSettings')
        self.job = None
        self.reading = False
        self.have_status = False
        self.has_roots = False
        self.action_message = ''
        self.timer = QTimer(self, singleShot=True, interval=5000)
        self.timer.timeout.connect(self.refresh)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)
        if heading:
            layout.addWidget(label(tr('Lokaler Datenabgleich'), 'heading'))
        self.server = label(tr('Abgleichstatus wird geladen …'), 'muted')
        layout.addWidget(self.server)
        layout.addWidget(label(tr('Server-Apps bearbeiten denselben Serverbestand, ohne zusätzlichen App-Abgleich. Die folgenden Schalter betreffen ausschließlich lokale Daten. KI-Zugriff wird separat freigegeben.')))
        self.checks, self.statuses = {}, {}
        domains = [
            ('memory', 'Persönliches Gedächtnis', 'Erinnerungen und Kategorien. Keine zusätzliche KI-Freigabe.'),
            ('preferences', 'Persönliche Einstellungen', 'Sprache und Desktop-Design. Serverfassung wird übernommen; Änderungen gelten beim nächsten App-Start.'),
        ]
        for domain, title, description in domains:
            card = QFrame(self)
            card.setObjectName('syncCard')
            card.setStyleSheet('QFrame#syncCard { border: 1px solid palette(mid); border-radius: 10px; }')
            body = QVBoxLayout(card)
            body.setContentsMargins(14, 10, 14, 10)
            top = QVBoxLayout()
            check = QCheckBox(tr(title).replace('&', '&&'))
            check.setAccessibleName(tr(title))
            check.clicked.connect(lambda enabled, key=domain: self.configure(key, enabled))
            top.addWidget(check, 1)
            if domain == 'preferences':
                self.take_preferences = button(tr('Serverfassung übernehmen'), lambda: self.configure('preferences', True))
                top.addWidget(self.take_preferences)
            else:
                top.addWidget(button(tr('Öffnen'), lambda: launch('wissen', area='lumen')))
            body.addLayout(top)
            body.addWidget(label(tr(description), 'muted'))
            self.checks[domain] = check
            self.statuses[domain] = label('', 'muted')
            body.addWidget(self.statuses[domain])
            layout.addWidget(card)

        self.drive_check = QCheckBox(tr('Ausgewählte Drive-Ordner'))
        self.drive_check.clicked.connect(lambda enabled: self.configure('drive', enabled))
        layout.addWidget(self.drive_check)
        drive_row = QHBoxLayout()
        self.drive_status = label('')
        drive_row.addWidget(self.drive_status, 1)
        drive_row.addWidget(button(tr('Drive-Ordner auswählen'), self.choose_drive, 'folder-cloud'))
        layout.addLayout(drive_row)
        self.retry = button(tr('Jetzt abgleichen'), lambda: self.start({'action': 'sync', 'manual': True}), 'view-refresh')
        layout.addWidget(self.retry)
        self.message = label('', 'muted')
        layout.addWidget(self.message)
        self.update_controls()

    def choose_drive(self):
        from drive_ui import show
        show(self)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        self.cancel_read()
        super().hideEvent(event)

    def cancel_read(self):
        if self.reading:
            job, self.job = self.job, None
            self.reading = False
            job.kill()

    def refresh(self):
        if self.isVisible() and self.job is None:
            self.start({'action': 'status'})

    def configure(self, domain, enabled):
        self.start({'action': 'configure', 'domain': domain, 'enabled': enabled})

    def update_controls(self):
        writable = self.job is None or self.reading
        for check in self.checks.values():
            check.setEnabled(writable and self.have_status)
        self.drive_check.setEnabled(writable and self.have_status and self.has_roots)
        self.take_preferences.setEnabled(writable)
        self.retry.setEnabled(writable)

    def start(self, request):
        self.timer.stop()
        self.cancel_read()
        if self.job is not None:
            return
        self.reading = request['action'] == 'status'
        if not self.reading:
            writer = SyncWrite()
            self.job = writer
            self.update_controls()
            self.message.setText(tr('Abgleich wird geprüft …'))
            writer.completed.connect(self.wrote, Qt.QueuedConnection)
            writer.start(request)
            return

        job = worker_process(QApplication.instance())
        self.job = job
        if not self.have_status:
            self.server.setText(tr('Abgleichstatus wird geladen …'))
        self.destroyed.connect(job.kill)
        self.update_controls()
        job.finished.connect(self.finished)
        job.finished.connect(job.deleteLater)
        job.errorOccurred.connect(self.process_error)
        job.errorOccurred.connect(lambda error: job.deleteLater() if error == QProcess.FailedToStart else None)
        job.start(sys.executable, [HELPER])
        job.write(b'{"action":"status"}')
        job.closeWriteChannel()

    @Slot(bool)
    def wrote(self, success):
        self.job = None
        self.action_message = (tr('Einstellungen übernommen. Der Hintergrundabgleich läuft für aktive Bereiche.')
                               if success else tr('Abgleich braucht Aufmerksamkeit. Verbindung und Bereich prüfen.'))
        self.message.setText(self.action_message)
        self.have_status = False
        self.update_controls()
        self.refresh()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.finish_read(self.sender(), -1)

    def finished(self, code, _status):
        self.finish_read(self.sender(), code)

    def finish_read(self, job, code):
        if job is not self.job:
            return
        self.job, self.reading = None, False
        try:
            if code:
                raise ValueError('status worker failed')
            self.render(json.loads(bytes(job.readAllStandardOutput())))
            self.have_status = True
            self.message.setText(self.action_message)
        except (TypeError, KeyError, ValueError, OverflowError, OSError, AttributeError):
            self.have_status = False
            self.server.clear()
            self.message.setText(tr('Abgleichstatus konnte nicht geladen werden.'))
        self.update_controls()
        if self.isVisible():
            self.timer.start()

    def render(self, data):
        self.server.setText(tr('Die Serververbindung konnte nicht geprüft werden.') if data.get('connection_error')
                            else '\n'.join(filter(None, (data['server'] or tr('Noch kein Server verbunden'), data.get('notice')))))
        for domain, check in self.checks.items():
            row = data[domain]
            check.setChecked(bool(row.get('enabled')))
            detail = row['status']
            if row.get('last_sync'):
                date = datetime.fromtimestamp(row['last_sync']).strftime('%d.%m. %H:%M')
                detail += ' · ' + tr('Zuletzt {0}', date)
            self.statuses[domain].setText(detail)
        roots = data['drive']
        self.has_roots = bool(roots)
        self.drive_check.setChecked(any(r['enabled'] for r in roots))
        notice = next((r['notice'] for r in roots if r.get('notice')), None)
        self.drive_status.setText(notice or tr('{0} Ordner · {1} aktiv', len(roots), sum(bool(r['enabled']) for r in roots)))


def widget(parent, heading=True):
    return SyncOverview(parent, heading)
