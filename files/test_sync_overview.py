"""Exercise real worker processes in isolated local profiles."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from sync_overview import worker_process

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from lumen_i18n import tr
from lumen_store import Store
from sync_overview import SyncOverview


class SyncPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            'LUMEN_DATA': str(self.root / 'state'), 'LUMEN_TOOLS_DATA': str(self.root / 'tools'),
            'XDG_DATA_HOME': str(self.root / 'data'), 'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_RUNTIME_DIR': str(self.root / 'runtime'), 'LUMEN_BIN_DIR': str(self.root / 'bin'),
        }))
        (self.root / 'runtime').mkdir(mode=0o700)
        (self.root / 'bin').mkdir()
        # Non-executable stand-in makes pairing inspection fail immediately.
        (self.root / 'bin/lumen-service').touch()
        self.drive = self.root / 'data/lumen-drive/sync.json'
        self.drive.parent.mkdir(parents=True)
        self.drive.write_text(json.dumps({'roots': [{'id': 'fixture', 'path': '/fixture', 'enabled': True}]}))
        self.page = SyncOverview(None)
        self.addCleanup(self.close_page)

    def close_page(self):
        if self.page is not None:
            self.page.hide()
            delete(self.page)

    def until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(12)
        self.assertTrue(condition())

    def test_reconnect_sentences_are_shown_where_the_connection_and_drive_are_named(self):
        row = dict(enabled=False, status='')
        self.page.render(dict(server='https://test.invalid', notice='Connect again.', memory=row, preferences=row,
                              drive=[dict(enabled=True, notice='Connect the folder again.')]))
        self.assertEqual(self.page.server.text(), 'https://test.invalid\nConnect again.')
        self.assertEqual(self.page.drive_status.text(), 'Connect the folder again.')
        self.page.render(dict(server='https://test.invalid', memory=row, preferences=row, drive=[dict(enabled=True)]))
        self.assertEqual(self.page.server.text(), 'https://test.invalid')
        self.assertEqual(self.page.drive_status.text(), tr('{0} Ordner · {1} aktiv', 1, 1))

    def test_visibility_and_real_worker_failure_recovery(self):
        self.assertFalse(self.page.timer.isActive())
        self.assertFalse((self.root / 'state/lumen.sqlite3').exists())
        self.drive.write_text('{')
        self.page.show()
        self.until(lambda: self.page.job is None)
        self.assertEqual(self.page.message.text(), tr('Abgleichstatus konnte nicht geladen werden.'))
        self.page.hide()
        self.assertFalse(self.page.timer.isActive())
        self.drive.write_text(json.dumps({'roots': []}))
        self.page.show()
        self.until(lambda: self.page.job is None)
        self.assertTrue(self.page.have_status)
        self.assertEqual(self.page.message.text(), '')
        self.assertEqual(self.page.server.text(), tr('Die Serververbindung konnte nicht geprüft werden.'))
        self.assertFalse(self.page.drive_check.isEnabled())
        self.page.refresh()
        reader = self.page.job
        self.page.hide()
        self.assertIsNone(self.page.job)
        self.assertFalse(self.page.timer.isActive())
        self.page.show()
        self.assertIsNot(self.page.job, reader)
        self.until(lambda: self.page.job is None)
        self.assertTrue(self.page.have_status)

    def test_manual_change_preempts_blocked_status_on_gui_thread_and_survives_hiding(self):
        reads = self.enterContext(patch('sync_overview.worker_process', wraps=worker_process))
        self.page.show()
        self.until(lambda: self.page.job is None)
        self.assertEqual(reads.call_count, 1)
        self.assertTrue(self.page.drive_check.isChecked())
        timer_firings = []
        ticker = QTimer(interval=20)
        ticker.timeout.connect(lambda: timer_firings.append(True))
        ticker.start()
        with closing(sqlite3.connect(Store().path)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.page.refresh()
            reader = self.page.job
            self.page.refresh()
            self.assertIs(reader, self.page.job)
            QTest.qWait(125)
            self.assertGreaterEqual(len(timer_firings), 3)
            self.page.drive_check.click()
            writer = self.page.job
            self.assertIsNot(writer, reader)
            self.assertFalse(self.page.reading)
            self.assertFalse(self.page.take_preferences.isEnabled())
            self.page.hide()
            self.assertIs(self.page.job, writer)
        self.until(lambda: self.page.job is None)
        self.assertFalse(self.page.timer.isActive())
        self.assertEqual(reads.call_count, 2)
        self.assertFalse(json.loads(self.drive.read_text())['roots'][0]['enabled'])
        self.page.show()
        self.until(lambda: self.page.job is None)
        self.assertFalse(self.page.drive_check.isChecked())
        self.assertEqual(reads.call_count, 3)

    def test_accepted_write_finishes_when_page_is_destroyed(self):
        self.page.show()
        self.until(lambda: self.page.job is None)
        with closing(sqlite3.connect(Store().path)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.page.drive_check.click()
            delete(self.page)
            self.page = None
        self.until(lambda: not json.loads(self.drive.read_text())['roots'][0]['enabled'])
        QTest.qWait(100)


    def test_closing_the_last_window_keeps_an_already_handed_off_action(self):
        # Real Qt event loop in a short-lived process. The database lock holds its
        # worker until after Qt and the Python GUI process have completely exited.
        scenario = """
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from sync_overview import SyncOverview
app = QApplication([])
page = SyncOverview(None)
page.show()
def accept_and_close():
    page.configure('drive', False)
    page.close()
QTimer.singleShot(20, accept_and_close)
sys.exit(app.exec())
"""
        with closing(sqlite3.connect(Store().path)) as db:
            db.execute('BEGIN EXCLUSIVE')
            result = subprocess.run([sys.executable, '-c', scenario], capture_output=True, timeout=8)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(self.drive.read_text())['roots'][0]['enabled'])
        self.until(lambda: not json.loads(self.drive.read_text())['roots'][0]['enabled'])
