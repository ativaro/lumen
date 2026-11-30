"""Regression checks for the visible icons and keyboard path in the real search window."""
import unittest

import test_search_qml


class SearchResultIconTest(unittest.TestCase):
    def test_typing_only_loads_settled_visible_icons_and_enter_keeps_its_target(self):
        test_search_qml.Qt6SearchTest().run_qt6("""
import tempfile
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt, QSettings
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from search_controller import SearchController
from search_qml import create_window, Activation, Icons
app = QGuiApplication([])
prefs = QSettings('Lumen', 'Assistant')
prefs.setValue('search/files', False)
prefs.setValue('appearance', 'graphite')
prefs.sync()
samples = [('North Star', 'north.desktop', 'weather-clear'), ('Northern Lake', 'lake.desktop', 'folder-pictures')]
loaded = []
get_icon = Icons.requestPixmap
def record(provider, name, size, requested):
    loaded.append(name)
    return get_icon(provider, name, size, requested)
with tempfile.TemporaryDirectory() as tmp, patch.object(Icons, 'requestPixmap', record):
    c = SearchController(tmp, applications=samples)
    engine,w = create_window(app,c)
    try:
        Activation(w,c).Activate()
        QTest.qWait(30)
        for ch in 'northern': QTest.keyClick(w, ord(ch.upper()))
        assert c.results[c.selectedIndex]['value'] == 'lake.desktop'
        assert not any(name.startswith(('weather-clear?', 'folder-pictures?')) for name in loaded)
        QTest.qWait(200)
        assert 'folder-pictures?graphite' in loaded and 'weather-clear?graphite' not in loaded, loaded
        c.settings.setValue('appearance','atelier')
        c.reload_settings()
        QTest.qWait(200)
        assert 'folder-pictures?atelier' in loaded, loaded
        with patch('lumen_actions.desktop_file', return_value=Path(tmp)/'lake.desktop'), patch('search_controller.subprocess.Popen') as launch:
            QTest.keyClick(w,Qt.Key_Return)
            assert launch.call_args.args[0][-1] == str(Path(tmp)/'lake.desktop')
    finally:
        c.shutdown()
        w.close()
""")
