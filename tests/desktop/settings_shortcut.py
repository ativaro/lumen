"""Verify the settings shortcut from evdev to the active window and back to KDE."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from shortcut_session import ShortcutSession


def check_settings_shortcuts(device, root, bindir):
    session = ShortcutSession(device, root, bindir)
    local, keys, wait = session.local, session.keys, session.wait
    service = 'org.lumen.Settings'
    assert not session.bus.name_has_owner(service)
    old = json.loads(local('lumen-shortcuts', '--plan-settings'))
    assert set(old['keys']) == {0x10000049, 0x010000f1}
    receipt = Path(local('lumen-desktop-setup', '--settings-shortcuts'))
    assert json.loads(receipt.read_text()) == old
    assert not local('lumen-desktop-setup', '--settings-shortcuts')

    def current():
        win = session.foreground()
        # Settings shows as Lumen, its installed launcher, and so does the search window: take the settings process.
        if not win or win[0] != 'lumen' or not session.bus.name_has_owner(service):
            return None
        bus = session.bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus')
        pid = bus.GetConnectionUnixProcessID(service, dbus_interface='org.freedesktop.DBus')
        return win if win[3] == pid else None

    start = time.monotonic()
    keys('press 125', 'key 23', 'release 125')  # Super+I
    window = wait(current)
    cold_ms = round(1000 * (time.monotonic() - start))
    assert session.bus.name_has_owner(service)
    time.sleep(.3)
    subprocess.run(['spectacle', '-a', '-b', '-n', '-o', str(root/'settings-keys.png')], check=True, timeout=8)

    local('lumen-settings', '--hidden-wifi')
    def current_modal():
        win = current()
        return win if win and win[2] != window[2] and win[3] == window[3] else None
    modal = wait(current_modal)
    peer = subprocess.Popen([sys.executable, '-c',
        "from PySide6.QtWidgets import QApplication,QWidget; a=QApplication([]); "
        "a.setDesktopFileName('lumen-settings-test-peer'); w=QWidget(); w.show(); a.exec()"])
    try:
        wait(lambda: (session.foreground() or [None])[0] == 'lumen-settings-test-peer')
        start = time.monotonic()
        keys('key 171')  # KEY_CONFIG, XF86Tools
        wait(lambda: current() == modal)
        warm_ms = round(1000 * (time.monotonic() - start))
    finally:
        peer.terminate()
        peer.wait(timeout=5)
    # An explicit destination requested while editing waits for the current form.
    local('lumen-settings', '--hidden-wifi')
    assert current() == modal
    keys('key 1')
    def next_modal():
        active = current_modal()
        return active if active and active[2] != modal[2] else None
    wait(next_modal)
    keys('key 1')
    wait(lambda: current() == window)
    keys('key 1')
    wait(lambda: not session.bus.name_has_owner(service))
    keys('key 171')
    second = wait(current)
    assert second[2] != window[2] and session.bus.name_has_owner(service)
    keys('key 1')
    wait(lambda: not session.bus.name_has_owner(service))
    local('lumen-desktop-setup', '--restore-settings-shortcuts')
    assert set(json.loads(local('lumen-shortcuts', '--plan-settings'))['keys']) == set(old['keys'])
    assert receipt.with_suffix('.restored.json').is_file()
    (root/'settings-shortcuts.json').write_text(json.dumps(dict(
        metaI=True, hardwareKey=True, modalPreserved=True, coldLaunches=2,
        restored=True, coldToForegroundMs=cold_ms, warmToForegroundMs=warm_ms, language=os.environ.get('LUMEN_LANGUAGE'))))
