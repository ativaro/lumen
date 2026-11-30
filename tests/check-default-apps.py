"""Check the built helper with a private registry and desktop session bus.

Usage: python tests/check-default-apps.py /path/to/lumen-default-apps
"""
import configparser
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def read_config(path):
    data = configparser.ConfigParser(interpolation=None, strict=False)
    data.optionxform = str
    data.read(path)
    return data


def check(helper):
    apps = Path(os.environ['XDG_DATA_HOME']) / 'applications'
    config = Path(os.environ['XDG_CONFIG_HOME'])
    apps.mkdir(parents=True)
    config.mkdir(parents=True)
    a, b = 'lumen-qa-first.desktop', 'lumen-qa-second.desktop'
    for app in (a, b):
        (apps / app).write_text(f"""[Desktop Entry]
Type=Application
Name={app}
Exec=/bin/true
Categories=TerminalEmulator;
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/markdown;text/plain;
""")
    for app in ('lumen-files.desktop', 'other-files.desktop'):
        (apps / app).write_text(f'[Desktop Entry]\nType=Application\nName={app}\nExec=/bin/true\nMimeType=inode/directory;\n')
    generic = config / 'mimeapps.list'
    specific = config / 'kde-mimeapps.list'
    initial = f"""[Default Applications]
x-scheme-handler/http={a};
x-scheme-handler/https={a};
text/plain={a};
inode/directory=other-files.desktop;
[Removed Associations]
text/markdown=unrelated.desktop;
"""
    generic.write_text(initial)
    specific.write_text(f'[Default Applications]\nx-scheme-handler/http={b};\n')
    subprocess.run(['update-desktop-database', str(apps)], check=True)
    subprocess.run(['kbuildsycoca6'], check=True)
    def query(*args):
        return json.loads(subprocess.check_output([helper, *args]))
    def state(role):
        return query('--list', role)
    def select(role, app, token=None):
        return query('--set', role, app, token or state(role)['token'])

    old = state('browser')
    assert [x['id'] for x in old['current']] == [b, a]
    assert {a, b} <= {x['id'] for x in old['choices']}
    assert select('browser', 'missing.desktop') == {'error': 'missing'}
    assert generic.read_text() == initial
    assert select('browser', b, old['token']) == {'saved': True}
    assert select('browser', a, old['token']) == {'error': 'changed'}
    assert all(x['id'] == b for x in state('browser')['current'])
    assert generic.read_text() == initial
    specific.unlink()
    assert select('browser', b) == {'saved': True}
    assert select('text/markdown', b) == {'saved': True}
    result = read_config(generic)
    assert result['Default Applications']['text/plain'] == a + ';'
    assert result['Default Applications']['x-scheme-handler/http'] == f'{b};{a};'
    assert result['Removed Associations']['text/markdown'] == 'unrelated.desktop;'
    kde = config / 'kdeglobals'
    system = Path(os.environ['XDG_CONFIG_DIRS'])
    system.mkdir()
    system_defaults = system / 'kdeglobals'
    system_defaults.write_text(f'[General]\nTerminalService={b}\nTerminalApplication=/bin/true\n')
    assert state('terminal')['current'][0]['id'] == b
    system_defaults.unlink()
    kde.write_text('[General]\nTerminalApplication=private-terminal\n[Other]\nKeep=yes\n')
    assert state('terminal')['current'][0]['name'] == 'private-terminal'
    assert select('terminal', a) == {'saved': True}
    result = read_config(kde)
    assert result['General']['TerminalApplication'] == '/bin/true'
    assert result['General']['TerminalService'] == a
    assert result['Other']['Keep'] == 'yes'
    previous = kde.read_bytes()
    system_defaults.write_text(f'[General]\nTerminalService[$i]={a}\n')
    assert select('terminal', b) == {'error': 'write'}
    assert kde.read_bytes() == previous
    assert subprocess.run([helper, '--list', '../mimeapps.list']).returncode == 2
    print('PASS grouped defaults, precedence, stale edit, missing choice, unrelated associations and terminal')

    # Stage the actual helper and registration script as siblings, as in an installation.
    root = Path(__file__).resolve().parents[1]
    prefix = Path.home() / 'Lumen Test'
    binary = prefix / 'bin'
    binary.mkdir(parents=True)
    helper = shutil.copy2(helper, binary / 'lumen-default-apps')
    integration = binary / 'lumen-files-integration'
    shutil.copy2(root / 'bin/lumen-files-integration', integration)
    (binary / 'lumen-file-integration').touch()
    (prefix / 'desktop').symlink_to(root / 'desktop', target_is_directory=True)
    pref = config / 'xdg-desktop-portal/kde-portals.conf'
    pref.parent.mkdir(parents=True)
    before = '[preferred]\ndefault=kde\norg.freedesktop.impl.portal.Secret=kwallet\n'
    pref.write_text(before)
    assert state('inode/directory')['current'][0]['id'] == 'other-files.desktop'
    assert select('inode/directory', 'lumen-files.desktop') == {'saved': True}
    assert state('inode/directory')['current'][0]['id'] == 'lumen-files.desktop'
    assert 'FileChooser=lumen;kde;' in pref.read_text()
    assert select('inode/directory', 'other-files.desktop') == {'saved': True}
    assert pref.read_text() == before
    with (Path(os.environ['XDG_STATE_HOME']) / 'lumen/file-integration.lock').open('a') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        start = time.monotonic()
        assert select('inode/directory', 'lumen-files.desktop') == {'saved': True, 'fileIntegrationPending': True}
        assert time.monotonic() - start < 2, 'An interactive change must report a busy picker promptly'
    integration.chmod(0o600)
    assert select('inode/directory', 'lumen-files.desktop') == {'saved': True, 'fileIntegrationPending': True}
    assert state('inode/directory')['current'][0]['id'] == 'lumen-files.desktop'
    integration.chmod(0o755)
    saved = generic.stat()
    assert select('inode/directory', 'lumen-files.desktop') == {'saved': True}
    assert generic.stat().st_mtime_ns == saved.st_mtime_ns
    subprocess.run([integration, 'sync'], check=True)
    assert 'FileChooser=lumen;kde;' in pref.read_text()
    assert select('inode/directory', 'other-files.desktop') == {'saved': True}
    subprocess.run([integration, 'disable'], check=True)
    assert select('inode/directory', 'lumen-files.desktop') == {'saved': True}
    assert pref.read_text() == before
    print('PASS folder default, automatic portal, restored chooser, partial failure, retry and explicit opt-out')


if __name__ == '__main__':
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    if sys.argv[2:] == ['--private']:
        check(exe)
    else:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runtime = root / 'runtime'
            runtime.mkdir(mode=0o700)
            env = dict(os.environ, HOME=temp, XDG_CONFIG_HOME=str(root/'config'), XDG_DATA_HOME=str(root/'data'),
                       XDG_CACHE_HOME=str(root/'cache'), XDG_STATE_HOME=str(root/'state'), XDG_RUNTIME_DIR=str(runtime),
                       XDG_CONFIG_DIRS=str(root/'system-config'), XDG_CURRENT_DESKTOP='KDE')
            subprocess.run(['dbus-run-session','--',sys.executable,__file__,exe,'--private'],env=env,check=True)
