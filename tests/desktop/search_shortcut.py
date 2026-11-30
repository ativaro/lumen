"""Verify the actual KGlobalAccel handoff inside check-desktop's private session."""
import json
import os
from pathlib import Path
import subprocess
import sys

import dbus
import dbus.service
from shortcut_session import ShortcutSession


BUS = 'org.lumen.Desktop'
META_SPACE = 0x10000020
ALTERNATE = 0x1c000056
OLD = ['lumen-search.desktop', '_launch', 'Lumen', 'Lumen']
DIRECT = ['org.lumen.Desktop.desktop', '_launch', 'Lumen Search', 'Lumen Search']


def receiver(legacy):
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    class Adapter(dbus.service.Object):
        @dbus.service.method('org.freedesktop.Application', in_signature='a{sv}', out_signature='')
        def Activate(self, data):
            # A headless seat without a foreground client can send an empty token.
            Path('/profile/search-activation.json').write_text(json.dumps({
                'pid': os.getpid(), 'platformKeys': sorted(map(str, data))}))

    class Capabilities(dbus.service.Object):
        @dbus.service.method(BUS, in_signature='', out_signature='b')
        def SearchActivationReady(self):
            return True

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    objects = [dbus.service.Object(bus, '/Lumen')] if legacy else [
        Adapter(bus, '/org/lumen/Desktop'), Capabilities(bus, '/Lumen')]
    assert bus.request_name(BUS, 4) == 1
    print('ready', flush=True)
    GLib.MainLoop().run()


def check_search_shortcut(device, root, bindir):
    assert root == Path('/profile') and Path.home() == root / 'home'
    session = ShortcutSession(device, root, bindir)
    assert BUS in session.bus.list_activatable_names() and not session.bus.name_has_owner(BUS)
    accel = dbus.Interface(session.bus.get_object('org.kde.kglobalaccel', '/kglobalaccel'),
                           'org.kde.KGlobalAccel')

    def keys(action):
        return sorted(int(k) for seq, in accel.shortcutKeys(action) for k in seq if k)

    def assign(action, values):
        accel.doRegister(action)
        accel.setShortcutKeys(action, [([v],) for v in values], dbus.UInt32(6))
        assert keys(action) == sorted(values)

    def setup(flag):
        return subprocess.check_output([bindir/'lumen-desktop-setup', flag], text=True,
                                       env={**os.environ, 'LUMEN_BIN_DIR': str(bindir)}, timeout=15).strip()

    def condition(expected):
        proc = subprocess.run([bindir/'lumen-shortcuts', '--search-shortcut-assigned'],
                              capture_output=True, timeout=5)
        assert (proc.returncode, proc.stdout, proc.stderr) == (expected, b'', b'')

    peer = ['lumen-qa-search-peer', 'custom', 'Fixture', 'Custom']
    assign(OLD, [])
    condition(1)
    assign(peer, [META_SPACE])
    condition(1)
    assert not setup('--refresh-search-shortcut') and keys(peer) == [META_SPACE]
    assign(peer, [])
    assign(OLD, [ALTERNATE])
    condition(0)
    assign(OLD, [META_SPACE, ALTERNATE])
    # An old desktop can own the correct bus name without implementing activation.
    legacy = subprocess.Popen([sys.executable, __file__, '--legacy'], stdout=subprocess.PIPE, text=True)
    try:
        assert legacy.stdout.readline().strip() == 'ready'
        assert not setup('--refresh-search-shortcut') and keys(OLD) == sorted([META_SPACE, ALTERNATE])
    finally:
        legacy.terminate()
        legacy.wait(timeout=5)
    proc = subprocess.Popen([sys.executable, __file__, '--receiver'], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'ready'
        assert not setup('--refresh-search-shortcut') and keys(DIRECT) == [META_SPACE]
        assert keys(OLD) == [ALTERNATE]
        assign(OLD, [])
        condition(0)
        session.keys('press 125', 'key 57', 'release 125')
        receipt = root/'search-activation.json'
        session.wait(receipt.exists)
        report = json.loads(receipt.read_text())
        assert report['pid'] == proc.pid and 'activation-token' in report['platformKeys']
        assert not (root/'search-shortcut-started').exists()
        setup('--restore-search-shortcut')
        assert not keys(DIRECT) and keys(OLD) == [META_SPACE]
        assert not setup('--refresh-search-shortcut') and keys(OLD) == [META_SPACE]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == '__main__':
    assert sys.argv[1:] in (['--receiver'], ['--legacy']) and Path.home() == Path('/profile/home')
    receiver(sys.argv[1] == '--legacy')
