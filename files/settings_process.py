"""Run one native settings query at a time and discard superseded replies."""
import json
from PySide6.QtCore import QObject, QProcess, QTimer
from lumen_i18n import worker_process
from lumen_launch import executable
from lumen_qt import is_deleted


class SettingsProcess(QObject):
    def __init__(self, parent, name):
        super().__init__(parent)
        self.name = name
        self.job = None
        parent.destroyed.connect(self.cancel)

    def cancel(self):
        job, self.job = self.job, None
        if job is not None and not is_deleted(job):
            job.kill()

    def run(self, args, callback, timeout_ms=10000, *, payload=None):
        self.cancel()
        job = worker_process(self)
        self.job = job
        timeout = QTimer(job, singleShot=True, interval=timeout_ms)
        timeout.timeout.connect(job.kill)

        def finish(code):
            if is_deleted(job) or is_deleted(self) or is_deleted(self.parent()):
                return
            if self.job is job:
                self.job = None
                timeout.stop()
                try:
                    value = json.loads(bytes(job.readAllStandardOutput())) if code == 0 else {}
                except (ValueError, TypeError):
                    value = {}
                callback(value if isinstance(value, dict) else {})
            job.deleteLater()

        job.finished.connect(finish)
        job.errorOccurred.connect(lambda error: finish(-1) if error == QProcess.FailedToStart else None)
        try:
            helper = executable(self.name)
        except FileNotFoundError:
            finish(-1)
            return
        if payload is not None:
            def send_payload():
                job.write(json.dumps(payload).encode('utf-8'))
                job.closeWriteChannel()
            job.started.connect(send_payload)
        timeout.start()
        job.start(helper, args)
