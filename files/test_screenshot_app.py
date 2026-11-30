"""A cancelled selection preserves previews and a failed capture never becomes an image."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QProcess
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from app import create_app
from screenshot_app import CaptureSession


class ScreenshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or create_app()

    def setUp(self):
        self.session = CaptureSession()
        self.addCleanup(self.close_windows)

    def close_windows(self):
        for window in self.session.windows[:]:
            window.close()

    def test_cancel_restores_preview_without_publishing_another_image(self):
        image = QImage(3, 2, QImage.Format_RGB32)
        image.fill(QColor('red'))
        self.session.show_result(image)
        original, = self.session.windows
        with patch.object(self.session.worker, 'start') as start, patch('screenshot_app.executable', return_value='/unused'):
            self.session.open_capture({})
            self.session.open_capture({'screen': True})
            start.assert_called_once()
            folder = Path(self.session.folder.name)
            self.assertFalse(original.isVisible())
            self.session.captured(2, QProcess.NormalExit)
        self.assertFalse(folder.exists())
        self.assertEqual(self.session.windows, [original])
        self.assertTrue(original.isVisible())
        self.assertEqual(original.preview.photo.pixelColor(0, 0), QColor('red'))

    def test_invalid_image_shows_failure_without_copy_or_save(self):
        self.session.folder = tempfile.TemporaryDirectory()
        folder = Path(self.session.folder.name)
        (folder/'capture.png').write_bytes(b'not a PNG')
        self.session.captured(0, QProcess.NormalExit)
        self.assertFalse(folder.exists())
        error, = self.session.windows
        self.assertTrue(error.status.isVisible())
        self.assertFalse(error.copy_button.isVisible())
        self.assertFalse(error.save_button.isVisible())

    def test_window_capture_keeps_its_target_and_existing_preview(self):
        image = QImage(8, 8, QImage.Format_RGB32)
        image.fill(QColor('blue'))
        self.session.show_result(image)
        original, = self.session.windows
        identity = '082b5b6e-941a-4310-8685-1a733d3ea478'
        for mode, lookup in [('--active-window', '.activeWindow'), ('--pointer-window', '.windowAt(')]:
            with self.subTest(mode=mode), patch.object(self.session.worker, 'start') as start, \
                    patch('screenshot_app.window_script', return_value='{'+identity+'}') as probe, \
                    patch('screenshot_app.executable', return_value='/picker'):
                self.session.open_capture({'window': mode})
                self.assertIn(lookup, probe.call_args.args[1])
                self.assertTrue(original.isVisible())
                self.assertEqual(start.call_args.args[1][:2], ['--window', identity])
                self.session.captured(2, QProcess.NormalExit)
                self.assertEqual(self.session.windows, [original])

    def test_missing_window_never_falls_back_to_capturing_the_desktop(self):
        with patch.object(self.session.worker, 'start') as start, patch('screenshot_app.window_script', return_value=''), \
                patch('screenshot_app.executable', return_value='/picker'):
            self.session.open_capture({'window': '--pointer-window'})
        start.assert_not_called()
        error, = self.session.windows
        self.assertTrue(error.status.isVisible())
        self.assertFalse(error.copy_button.isVisible())
        self.assertIsNone(self.session.folder)
