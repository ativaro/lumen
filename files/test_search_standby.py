"""A prepared Desktop owns the normal D-Bus endpoint without opening or starting work."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SearchStandbyTest(unittest.TestCase):
    def test_quiet_until_activation_then_share_the_same_editable_window(self):
        main = Path(__file__).resolve().parents[1] / 'agent-app/main.py'
        script = r'''
import importlib.util, os, sys, traceback
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QProcess, QTimer, QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
spec = importlib.util.spec_from_file_location('desktop', sys.argv[1])
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
main = sys.argv[1]
sys.argv = [main, '--prepare-search']

def run(command, arguments):
    child = QProcess()
    child.start(command, arguments)
    assert child.waitForStarted(3000)
    for _ in range(500):
        QTest.qWait(8)
        if child.state() == QProcess.NotRunning: break
    assert child.state() == QProcess.NotRunning and child.exitCode()==0, bytes(child.readAllStandardError())
    return bytes(child.readAllStandardOutput()).decode().strip()

def call(path, iface, method, *args):
    return run('busctl', ['--user', '--auto-start=no', 'call', 'org.lumen.Desktop', path, iface, method, *args])

Original = d.LumenWindow
class Check(Original):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        QTimer.singleShot(120, self.test)
    def test(self):
        try:
            c, w = self.search_controller, self.search_window
            other = QQuickWindow()
            other.show()
            other.requestActivate()
            QTest.qWait(40)
            assert other.isActive() and not w.isVisible() and not self.isVisible()
            assert not self.studio and self._task_controller is None
            assert not c.home.timer.isActive() and not c.applications.ready and not c.applications.pending
            assert self.chat.tracker._store is None
            assert not self.chat.backend.used and not self.chat.backend.session and not c.voice.active
            assert not (Path(os.environ['XDG_RUNTIME_DIR'])/'lumen/service.sock').exists()
            assert not (Path(os.environ['LUMEN_DATA'])/'lumen.sqlite3').exists()
            assert call('/Lumen','org.lumen.Desktop','SearchActivationReady') == 'b true'
            run(sys.executable, [main, '--prepare-search'])
            assert other.isActive() and not w.isVisible()
            restore_check = str(Path.home()/'check-restoration.py')
            def restore(*args):
                return run(sys.executable, [restore_check, main, '--restore-state', str(Path.home()/'restore.json'), *args])
            assert restore() == 'recovered draft' and not w.isVisible()
            self.tokens = []
            original = self.use_activation_token
            def record(target, data):
                self.tokens.append((target, data))
                return original(target, data)
            self.use_activation_token = record
            with patch.object(c.backend,'refresh_sessions') as history, patch.object(c.backend,'send') as send:
                call('/org/lumen/Desktop','org.freedesktop.Application','Activate','a{sv}','1','activation-token','s','fixture-token')
                assert self.tokens == [(w, {'activation-token':'fixture-token'})], self.tokens
                composer=w.findChild(QObject,'composer')
                assert w.isVisible() and w.isActive() and composer.hasActiveFocus()
                QTest.keyClick(w,Qt.Key_X)
                assert c.query=='x' and self.chat.composer.toPlainText()=='x'
                w.hide()
                run(sys.executable, [main, '--search'])
                assert self.search_window is w and c.query=='x' and composer.hasActiveFocus()
                run(sys.executable, [main, '--prepare-search'])
                assert w.isVisible() and c.query=='x'
                assert restore('--search') == 'recovered draft'
                assert c.query=='x' and self.chat.composer.toPlainText()=='x'
                send.assert_not_called()
            other.close()
            w.hide()
            self.close()
            QApplication.instance().quit()
        except BaseException:
            traceback.print_exc()
            os._exit(2)
d.LumenWindow=Check
raise SystemExit(d.main())
'''
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base/'config/Lumen').mkdir(parents=True)
            (base/'config/Lumen/Assistant.conf').write_text('[General]\nsetupSeen=true\ncrashDetection=false\n')
            (base/'runtime').mkdir(mode=0o700)
            (base/'restore.json').write_text('{"chat":{"draft":"recovered draft"}}')
            (base/'check-restoration.py').write_text(r'''
import importlib.util, sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
sys.argv=sys.argv[1:]
spec=importlib.util.spec_from_file_location('desktop',sys.argv[0])
d=importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
class RestoredWindow(d.LumenWindow):
    def restore_recovery(self, state):
        super().restore_recovery(state)
        QTimer.singleShot(50, self.inspect)
    def inspect(self):
        if '--search' in sys.argv:
            if self.search_window.isVisible(): print(self.search_controller.query,flush=True)
        elif self.isVisible(): print(self.chat.composer.toPlainText(),flush=True)
        self.close()
        QApplication.instance().quit()
d.LumenWindow=RestoredWindow
raise SystemExit(d.main())
''')
            env = dict(os.environ, HOME=root, XDG_CONFIG_HOME=root+'/config', XDG_DATA_HOME=root+'/data',
                       XDG_CACHE_HOME=root+'/cache', XDG_STATE_HOME=root+'/state', XDG_RUNTIME_DIR=root+'/runtime',
                       LUMEN_TOOLS_DATA=root+'/tools', LUMEN_DATA=root+'/files', LUMEN_ASK_PROMPT='Do not submit',
                       QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
            result = subprocess.run(['dbus-run-session', '--', sys.executable, '-c', script, str(main)],
                                    env=env, capture_output=True, text=True, timeout=18)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
