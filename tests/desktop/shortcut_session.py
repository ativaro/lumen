"""Drive real shortcut events and observe KWin's active window in the private session."""
import subprocess
import time
from types import SimpleNamespace

import dbus
from PySide6.QtCore import QCoreApplication


class ShortcutSession:
    def __init__(self, device, root, bindir):
        self.device = device
        self.root = root
        self.bindir = bindir
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.bus = dbus.SessionBus()

    @staticmethod
    def wait(probe):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            value = probe()
            if value:
                return value
            time.sleep(.06)
        raise AssertionError(probe)

    def keys(self, *events):
        for event in events:
            self.device.stdin.write(event + '\n')
            self.device.stdin.flush()
            assert self.device.stdout.readline().strip() == 'OK'

    def foreground(self):
        from lumen_activation import window_script
        return window_script(SimpleNamespace(directory=self.root),
            'const w=workspace.activeWindow; return w ? [w.desktopFileName,w.caption,String(w.internalId),w.pid] : [];')

    def local(self, *args):
        return subprocess.check_output([self.bindir/args[0], *args[1:]], text=True).strip()
