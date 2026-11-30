"""Exercise a built FileManager1 binary on its own session bus."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from PySide6.QtCore import ClassInfo, QCoreApplication, QObject, Slot
from PySide6.QtDBus import QDBusConnection


@ClassInfo(**{'D-Bus Interface': 'org.lumen.Application'})
class Receiver(QObject):
    def __init__(self):
        super().__init__()
        self.requests = []
        self.accept = True
        self.delay = 0

    @Slot(str, result=bool)
    def Open(self, payload):
        self.requests.append(json.loads(payload))
        time.sleep(self.delay)
        return self.accept


def check(binary):
    app = QCoreApplication([])
    bus = QDBusConnection.sessionBus()
    receiver = Receiver()

    def wait_for(predicate):
        deadline = time.monotonic() + 8
        while not predicate():
            assert time.monotonic() < deadline, 'File manager request timed out'
            app.processEvents()
            time.sleep(.01)

    def call(action, *urls, valid=True):
        reply = subprocess.run(['busctl', '--user', 'call', 'org.freedesktop.FileManager1',
                                '/org/freedesktop/FileManager1', 'org.freedesktop.FileManager1', action,
                                'ass', str(len(urls)), *urls, 'qa-token'], capture_output=True, timeout=3)
        assert (reply.returncode == 0) == valid, reply.stderr

    with tempfile.TemporaryDirectory(prefix='lumen-handoff-') as folder:
        root = Path(folder)
        # The manager resolves the real executable directory. Use a copy here.
        manager = root / 'lumen-file-integration'
        shutil.copy2(binary, manager)
        log = root / 'launches'
        launcher = root / 'lumen-files'
        launcher.write_text('#!/bin/sh\nprintf "%s\\n" "$DESKTOP_STARTUP_ID:$*" >> "$LUMEN_LAUNCH_LOG"\n')
        launcher.chmod(0o700)
        desktop = root / 'Mein Schreibtisch'
        desktop.mkdir()
        config = root / 'config'
        config.mkdir()
        (config / 'user-dirs.dirs').write_text(f'XDG_DESKTOP_DIR="{desktop}"\n')
        with subprocess.Popen([manager, '--manager'], env={**os.environ, 'XDG_CONFIG_HOME': str(config),
                                                           'LUMEN_LAUNCH_LOG': str(log)}) as process:
            try:
                subprocess.run(['gdbus', 'wait', '--session', '--timeout=5', 'org.freedesktop.FileManager1'], check=True)
                call('ShowFolders', 'tags:/')
                wait_for(log.exists)
                assert log.read_text().splitlines() == ['qa-token:-- tags:/']
                assert bus.registerService('org.lumen.Files')
                assert bus.registerObject('/Application', receiver, QDBusConnection.ExportAllSlots)
                call('ShowItems', 'file:///tmp/one')
                call('ShowFolders', 'tags:/', 'recentlyused:/files')
                call('ShowItemProperties', 'file:///tmp/one', 'tags:/A/B')
                call('ShowFolders', 'file:///tmp', 'tags:/a%2fb', valid=False)
                wait_for(lambda: len(receiver.requests) == 3)
                assert receiver.requests == [{'location': '/tmp/one', 'select': True},
                                             {'folders': ['tags:/', 'recentlyused:/files']},
                                             {'properties': ['/tmp/one', 'tags:/A/B']}]
                phone = 'kdeconnect://phone/Fotos/Reise%20%231.txt'
                call('ShowItems', phone, 'mtp:/phone/DCIM')
                wait_for(lambda: len(receiver.requests) == 4)
                assert receiver.requests[-1] == {'reveal': [phone, 'mtp:/phone/DCIM']}
                for invalid in ('kdeconnect://x@phone/Fotos', 'mtp:/a%2Fb', 'afc:/%2e%2e/f',
                                'bluetooth:/bad%ff', 'smb:/a?query'):
                    call('ShowFolders', 'file:///tmp', invalid, valid=False)
                receiver.accept = False
                call('ShowFolders', 'recentlyused:/locations')
                wait_for(lambda: len(receiver.requests) == 5)
                receiver.delay = 5.4
                call('ShowFolders', 'recentlyused:/')
                wait_for(lambda: len(receiver.requests) == 6)
                # Both a refusal and a reply lost to timeout must be delivered only once.
                assert len(log.read_text().splitlines()) == 1
                bus.unregisterObject('/Application')
                call('ShowItems', 'file:///tmp/two')
                wait_for(lambda: len(log.read_text().splitlines()) == 2)
                assert log.read_text().splitlines()[-1] == 'qa-token:--select -- /tmp/two'
                call('ShowItems', 'desktop:/Notiz%20%231.txt')
                wait_for(lambda: len(log.read_text().splitlines()) == 3)
                assert log.read_text().splitlines()[-1] == f'qa-token:--select -- {desktop}/Notiz #1.txt'
                assert bus.registerObject('/Application', receiver, QDBusConnection.ExportAllSlots)
                receiver.delay = 0
                receiver.accept = True
                for invalid in ('desktop://host/path', 'desktop:/a%2Fb', 'desktop:/%2e%2e/x', 'desktop:/x?y'):
                    call('ShowItems', 'desktop:/', invalid, valid=False)
                call('ShowFolders', 'desktop:', 'desktop:Gr%C3%BCn')
                call('ShowItemProperties', 'desktop:/100%25 %231')
                wait_for(lambda: len(receiver.requests) == 8)
                assert receiver.requests[-2:] == [{'folders': [str(desktop), str(desktop / 'Grün')]},
                                                  {'properties': [str(desktop / '100% #1')]}]
            finally:
                process.terminate()
        print('Passed cold launch, warm dispatch, validation, refusal, timeout and owner fallback.')


if __name__ == '__main__':
    if len(sys.argv) == 2:
        subprocess.run(['dbus-run-session', '--', sys.executable, __file__, '--isolated',
                        str(Path(sys.argv[1]).resolve(strict=True))], check=True)
    elif len(sys.argv) == 3 and sys.argv[1] == '--isolated':
        check(sys.argv[2])
    else:
        raise SystemExit('Usage: check-files-manager-handoff.py path/to/lumen-file-integration')
