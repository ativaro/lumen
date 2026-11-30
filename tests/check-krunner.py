#!/usr/bin/python3
"""Exercise the real KDE runner in a new isolated Wayland, D-Bus and XDG profile."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
BUS = 'org.lumen.runner'


def wait(probe):
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(.04)
    raise AssertionError('Timed out waiting for ' + str(probe))


def inside():
    import dbus
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    assert Path.home() == Path('/profile/home') and os.environ['XDG_RUNTIME_DIR'] == '/profile/run'
    bus = dbus.SessionBus()
    daemon = dbus.Interface(bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus'),
                            'org.freedesktop.DBus')
    def item(tree, title):
        if tree.get_role() == Atspi.Role.LIST_ITEM and tree.get_name() == title:
            return True
        return any(item(child, title) for i in range(tree.get_child_count())
                   if (child := tree.get_child_at_index(i)) is not None)
    report = {'language': os.environ['LUMEN_LANGUAGE']}
    with ExitStack() as stack:
        def start(cmd, **opts):
            child = subprocess.Popen(cmd, **opts)
            def end():
                child.terminate()
                child.wait(timeout=6)
            stack.callback(end)
            return child
        # Plasma uses this generator on login. The existing system or user copy
        # below the installed mask must not produce a user service.
        gen = [Path('/profile')/p for p in ('generator','early','late')]
        for folder in gen:
            folder.mkdir()
        subprocess.run(['/usr/lib/systemd/user-generators/systemd-xdg-autostart-generator',
                        *gen], check=True)
        assert not any('lumen-krunner-runner' in entry.name
                       for directory in gen for entry in directory.rglob('*'))
        start(['kwin_wayland', '--virtual', '--width', '1280', '--height', '800', '--output-count', '1',
               '--no-lockscreen', '--no-kactivities', '--socket', 'synthetic'],
              env={**os.environ, 'QT_QPA_PLATFORM':'offscreen'})
        wait(lambda: Path('/profile/run/synthetic').is_socket() and bus.name_has_owner('org.kde.KWin'))
        os.environ['WAYLAND_DISPLAY'] = 'synthetic'
        subprocess.run(['dbus-update-activation-environment', 'WAYLAND_DISPLAY'], check=True)
        assert not bus.name_has_owner(BUS)
        start(['krunner', '--daemon'])
        wait(lambda: bus.name_has_owner('org.kde.krunner'))
        interface = dbus.Interface(bus.get_object('org.kde.krunner', '/App'), 'org.kde.krunner.App')
        interface.display()
        time.sleep(.4)
        assert not bus.name_has_owner(BUS)
        for text in ('calendar','airfare','ai', '? '):
            interface.query(text)
            time.sleep(.45)
            assert not bus.name_has_owner(BUS), text
        results = []
        for text in ('ai KRunnerÜbung731', '? Two Words Δ'):
            interface.query(text)
            title = 'Lumen: ' + text.split(' ', 1)[1]
            wait(lambda: item(Atspi.get_desktop(0),title))
            results.append(title)
        pid = int(daemon.GetConnectionUnixProcessID(BUS))
        report.update(listItems=results, pssKiB=int(re.search(r'^Pss:\s*(\d+)',
                      Path(f'/proc/{pid}/smaps_rollup').read_text(), re.M)[1]))
        assert not Path('/profile/unexpected-run').exists()
        Path('/profile/result.json').write_text(json.dumps(report))
    return 0


def check(language):
    import shutil
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for subdir in ('home', 'data', 'config', 'cache', 'state', 'run', 'bin with space',
                       'old-config/autostart', 'rollback'):
            (root/subdir).mkdir(parents=True,mode=0o700)
        # The default in an older second installation would start the helper at login.
        old = root/'old-config/autostart/lumen-krunner-runner.desktop'
        old.write_text('[Desktop Entry]\nType=Application\nName=Lumen\nExec=/usr/bin/true\n')
        shutil.copy2(REPO/'bin/lumen_krunner.py',root/'bin with space/lumen_krunner.py')
        guard = root/'bin with space/lumen-agent-app'
        guard.write_text('#!/bin/sh\ntouch /profile/unexpected-run\nexit 1\n')
        guard.chmod(0o755)
        prefix = '/profile/Lumen With Spaces'
        (root/'Lumen With Spaces').mkdir()
        (root/'Lumen With Spaces/bin').symlink_to('../bin with space')
        env = dict(HOME='/profile/home', XDG_RUNTIME_DIR='/profile/run', XDG_STATE_HOME='/profile/state',
                   XDG_CONFIG_HOME='/profile/config', XDG_DATA_HOME='/profile/data', XDG_CACHE_HOME='/profile/cache',
                   XDG_CONFIG_DIRS='/profile/old-config:/etc/xdg', XDG_DATA_DIRS='/usr/share',
                   XDG_CURRENT_DESKTOP='KDE', XDG_SESSION_TYPE='wayland', KDE_SESSION_VERSION='6',
                   QT_QPA_PLATFORM='wayland', QT_QUICK_BACKEND='software', LIBGL_ALWAYS_SOFTWARE='1',
                   QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1', PATH='/usr/bin', LC_ALL='C.UTF-8', LANGUAGE=language,
                   LUMEN_LANGUAGE=language, XDG_MENU_PREFIX='plasma-')
        cmd = ['bwrap','--unshare-all','--die-with-parent','--new-session','--ro-bind','/usr','/usr',
               '--symlink','usr/bin','/bin','--symlink','usr/lib','/lib','--symlink','usr/lib','/lib64',
               '--ro-bind','/etc','/etc','--ro-bind','/sys','/sys','--dev','/dev','--proc','/proc',
               '--tmpfs','/tmp','--tmpfs','/run','--ro-bind',str(REPO),'/source',
               '--bind',str(root),'/profile','--clearenv','--chdir','/profile']
        for key,value in env.items():
            cmd += ['--setenv',key,value]
        subprocess.run([*cmd,'--','python3','/source/packaging/install-transaction.py','install-session-launchers',
                        prefix,'/profile/rollback'],check=True,timeout=10)
        with (root/'session.log').open('w+') as log:
            run = subprocess.run([*cmd,'--','dbus-run-session','--','python3','/source/tests/check-krunner.py',
                                  '--inside'],stdout=log,stderr=subprocess.STDOUT,timeout=40)
            if run.returncode:
                log.seek(0)
                raise RuntimeError(log.read()[-2400:])
        return json.loads((root/'result.json').read_text())


if __name__ == '__main__':
    if sys.argv[1:] == ['--inside']:
        sys.exit(inside())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--language',choices=['de','en'])
    args = parser.parse_args()
    for language in ([args.language] if args.language else ['de','en']):
        print(json.dumps(check(language),ensure_ascii=False),flush=True)
