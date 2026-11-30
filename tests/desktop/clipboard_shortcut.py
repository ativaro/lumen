"""Clipboard handoff checks for the isolated KWin session in check-desktop.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import dbus

from shortcut_session import ShortcutSession


SUPER_V = 0x10000056
PLASMA = ['plasmashell', 'show-on-mouse-pos', 'Plasma', 'Show Clipboard Items at Mouse Position']
LUMEN = ['lumen-clipboard.desktop', '_launch', 'Lumen', 'Clipboard']


def setup(bindir, flag):
    return subprocess.check_output([bindir/'lumen-desktop-setup', flag], text=True, timeout=10,
                                   env=dict(os.environ, LUMEN_BIN_DIR=str(bindir))).strip()


def check_clipboard_ownership(root, bindir):
    # Only seed fabricated bindings before starting Plasma in the throwaway compositor.
    assert root == Path('/profile') and Path.home() == root/'home'
    bus = dbus.SessionBus()
    assert not bus.name_has_owner('org.kde.plasmashell') and not bus.name_has_owner('org.kde.klipper')
    accel = dbus.Interface(bus.get_object('org.kde.kglobalaccel', '/kglobalaccel'), 'org.kde.KGlobalAccel')

    def read(action):
        return sorted(tuple(int(v) for v in seq if v) for (seq,) in accel.shortcutKeys(action))

    def set_keys(action, values):
        accel.doRegister(action)
        accel.setShortcutKeys(action, [([v],) for v in values], dbus.UInt32(6))
        assert read(action) == sorted((v,) for v in values)

    def native(cmd, payload=None):
        return json.loads(subprocess.check_output([bindir/'lumen-shortcuts', cmd], input=json.dumps(payload),
                                                  text=True, timeout=5))

    peer = ['lumen-qa-clipboard-peer', 'custom', 'Fixture', 'Custom']
    alternative = 0x1c000051
    set_keys(PLASMA, [alternative])
    assert native('--plan-clipboard')['keys'] == []
    assert not setup(bindir, '--clipboard-shortcuts')
    set_keys(peer, [SUPER_V])
    assert not setup(bindir, '--clipboard-shortcuts') and read(peer) == [(SUPER_V,)]
    set_keys(peer, [])
    set_keys(PLASMA, [SUPER_V, alternative])
    plan = native('--plan-clipboard')
    assert plan['keys'] == [SUPER_V]

    child = subprocess.Popen([sys.executable, '-c',
        'import dbus,sys; b=dbus.SessionBus(); assert b.request_name("org.kde.klipper",4)==1; '
        'print("ready",flush=True); sys.stdin.read()'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        assert native('--plan-clipboard') == {**plan, 'keys': [], 'deferred': 'external-clipboard'}
        assert native('--route-clipboard', plan) == {'moved': [], 'deferred': 'external-clipboard'}
        assert not setup(bindir, '--clipboard-shortcuts')
        assert read(PLASMA) == sorted([(SUPER_V,), (alternative,)])
    finally:
        child.communicate(timeout=5)
    assert not bus.name_has_owner('org.kde.klipper')

    plasma = dbus.SessionBus(private=True)
    embedded = dbus.SessionBus(private=True)
    try:
        # Plasma and its embedded manager can own different connections in one process.
        assert plasma.request_name('org.kde.plasmashell', 4) == embedded.request_name('org.kde.klipper', 4) == 1
        assert native('--plan-clipboard') == plan
        receipt = Path(setup(bindir, '--clipboard-shortcuts'))
        assert json.loads(receipt.read_text()) == plan
        assert not setup(bindir, '--clipboard-shortcuts')
        assert read(PLASMA) == [(alternative,)] and read(LUMEN) == [(SUPER_V,)]
        setup(bindir, '--restore-clipboard-shortcuts')
        assert read(PLASMA) == sorted([(SUPER_V,), (alternative,)]) and not read(LUMEN)
        assert receipt.with_suffix('.restored.json').is_file()
        setup(bindir, '--clipboard-shortcuts')
        set_keys(LUMEN, [])
        set_keys(peer, [SUPER_V])
        setup(bindir, '--restore-clipboard-shortcuts')
        assert read(peer) == [(SUPER_V,)] and read(PLASMA) == [(alternative,)]
        set_keys(peer, [])
        set_keys(PLASMA, [SUPER_V])
    finally:
        embedded.close()
        plasma.close()
    (root/'clipboard-ownership.json').write_text(json.dumps(dict(emptyPreserved=True,
        foreignPreserved=True, separateManagerPreserved=True, alternatePreserved=True, restored=True)))


def check_clipboard_key(device, root, bindir):
    from lumen_activation import window_script
    session = ShortcutSession(device, root, bindir)
    assert session.bus.name_has_owner('org.lumen.Topbar')
    receipt = Path(setup(bindir, '--clipboard-shortcuts'))
    assert json.loads(receipt.read_text())['keys'] == [SUPER_V]
    daemon = dbus.Interface(session.bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus'),
                            'org.freedesktop.DBus')
    plasma = int(daemon.GetConnectionUnixProcessID('org.kde.plasmashell'))
    def visible():
        return window_script(SimpleNamespace(directory=root),
                             f'return workspace.windowList().some(w => w.pid === {plasma} && '
                             '["Clipboard", "Zwischenablage"].includes(w.caption));')

    # A preceding history test can leave the native window open behind another app.
    if visible():
        session.keys('press 125', 'key 47', 'release 125')
        session.wait(lambda: not visible())
    session.keys('press 125', 'key 47', 'release 125')

    def history():
        window = session.foreground()
        return window if window and window[1] in ('Clipboard', 'Zwischenablage') else None

    window = session.wait(history)
    assert window[3] == plasma
    session.keys('press 125', 'key 47', 'release 125')
    session.wait(lambda: not visible())
    setup(bindir, '--restore-clipboard-shortcuts')
    assert receipt.with_suffix('.restored.json').is_file()
    (root/'clipboard-key.json').write_text(json.dumps(dict(metaV=True, visible=window[1],
                                                           presenter='plasmashell', restored=True)))
