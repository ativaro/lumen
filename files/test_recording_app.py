"""Exercise the real Qt process/stop handshake with a private, synthetic recorder."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import create_app
from recording_app import RecordingWindow


class RecordingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or create_app()

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.helper = self.folder / 'recorder'
        self.enterContext(patch('recording_app.executable', return_value=str(self.helper)))
        self.enterContext(patch('recording_app.QStandardPaths.writableLocation', return_value=str(self.folder)))
        self.window = RecordingWindow()
        self.window.show()
        self.addCleanup(self.window.close)

    def start(self, script, source='--window'):
        self.helper.write_text('#!/bin/sh\n' + script)
        self.helper.chmod(0o700)
        self.window.start(source)

    def start_region(self):
        image = QImage(240, 160, QImage.Format_RGB32)
        image.fill(QColor('grey'))
        self.assertTrue(image.save(str(self.folder / 'frame.png')))
        self.start('cd "$(dirname "$0")"\n'
                   'echo preview "$(wc -c < frame.png)"\n'
                   'head -c 12 frame.png\nsleep 0.05\ntail -c +13 frame.png\n'
                   'read -r crop || exit 0\nprintf "%s" "$crop" > selected\n'
                   'echo recording\ncat >/dev/null\nprintf video > "$2"\necho saved\n',
                   '--region')
        self.wait(lambda: self.window.crop is not None)
        return self.window.crop

    def test_region_requires_nonempty_selection_before_encoding(self):
        dialog = self.start_region()
        self.assertFalse(dialog.confirm.isEnabled())
        self.assertFalse(self.window.file.exists())
        preview = dialog.preview
        preview.resize(400, 400)
        target = preview.image_rect()
        self.assertGreater(target.top(), 0)
        QTest.mousePress(preview, Qt.LeftButton, pos=QPoint(300, target.center().y()))
        QTest.mouseRelease(preview, Qt.LeftButton, pos=QPoint(100, target.top()))
        self.assertEqual(preview.selection.x(), 60)
        self.assertEqual(preview.selection.width(), 120)
        self.assertTrue(dialog.confirm.isEnabled())
        dialog.set_selection(QRect(73, 51, 999, 999))
        dialog.confirm.click()
        self.wait(self.window.clock.isActive)
        self.assertEqual((self.folder / 'selected').read_text(), 'crop 73 51 167 109')
        self.window.stop()
        self.wait(lambda: self.window.process is None)
        self.assertTrue(self.window.saved)

    def test_region_shortcut_during_selection_cancels_without_writing(self):
        self.start_region()
        self.window.activate({'source': '--region'})
        self.wait(lambda: self.window.process is None)
        self.assertFalse(self.window.file.exists())
        self.assertFalse((self.folder / 'selected').exists())

    def wait(self, condition):
        end = time.monotonic() + 4
        while not condition() and time.monotonic() < end:
            QTest.qWait(20)
        self.assertTrue(condition())

    def test_second_activation_finalizes_one_recording_and_offers_the_file(self):
        self.start('echo recording\ncat >/dev/null\nprintf video > "$2"\necho saved\n')
        self.wait(self.window.clock.isActive)
        self.window.activate({'source': '--window'})
        self.wait(lambda: self.window.process is None)
        self.assertEqual(self.window.file.read_bytes(), b'video')
        self.assertTrue(self.window.open_button.isVisible())
        self.assertFalse(self.window.stop_button.isVisible())

    def test_chooser_cancel_never_offers_a_file(self):
        self.start('echo cancelled\n')
        self.wait(lambda: self.window.process is None)
        self.assertFalse(self.window.file.exists())
        self.assertFalse(self.window.open_button.isVisible())
        self.assertTrue(self.window.screen_button.isVisible())

    def test_window_close_waits_for_save_and_keeps_errors_visible(self):
        self.start('echo recording\ncat >/dev/null\nexit 1\n')
        self.wait(self.window.clock.isActive)
        self.window.close()
        self.wait(lambda: self.window.process is None)
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.status.text())
        self.assertFalse(self.window.open_button.isVisible())
