"""Exercise the native delivery preferences against isolated real KConfig and desktop files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper):
    data = Path(os.environ['XDG_DATA_HOME'])
    apps, definitions = data/'applications', data/'knotifications6'
    config = Path(os.environ['XDG_CONFIG_HOME'])/'plasmanotifyrc'
    defaults = Path(os.environ['XDG_CONFIG_DIRS'])/'plasmanotifyrc'
    for path in (apps, definitions, config.parent, defaults.parent):
        path.mkdir(parents=True, exist_ok=True)
    app = 'org.lumen.qa.calendar'
    for name in (app, 'org.lumen.qa.other'):
        (apps/(name+'.desktop')).write_text('[Desktop Entry]\nType=Application\nName=Fixture\nExec=/bin/true\n')
    definition = '[Global]\nName=Reminder\nDesktopEntry='+app+'\n[Event/reminder]\nAction=Popup\n'
    (definitions/'reminder.notifyrc').write_text(definition)
    (definitions/'standalone.notifyrc').write_text('[Global]\nName=Standalone\n')
    config.write_text('[DoNotDisturb]\nWhenScreensMirrored=false\n\n[Applications]['+app+']\nShowBadges=false\n'
                      'ShowPopupsInDndMode=true\n\n[Services][reminder]\nShowPopups=false\n'
                      '\n[Services][uninstalled]\nShowInHistory=false\n')
    defaults.write_text('[Applications][org.lumen.qa.other]\nShowInHistory[$i]=false\n')
    subprocess.run(['kbuildsycoca6'], check=True, capture_output=True)

    def run(*args):
        return json.loads(subprocess.check_output([helper, *args], timeout=8))

    def read():
        return {(r['kind'], r['id']):r for r in run('--list')['sources']}

    def set_field(row, field, value):
        return run('--set', row['kind'], row['id'], field, str(value), row['token'])

    key = 'Applications', app
    original = config.read_bytes()
    rows = read()
    assert config.read_bytes() == original
    assert rows[key]['ShowPopups'] == -1 and rows[key]['ShowInHistory'] == 1
    assert ('Services','reminder') not in rows and ('Services','standalone') in rows
    assert rows['Services','uninstalled']['ShowInHistory'] == 0
    assert rows['Applications','@other']['ShowPopups'] == 1
    assert set_field(rows[key], 'ShowPopups', 0) == {'saved':True}
    assert read()[key]['ShowPopups'] == 0
    assert set_field(rows[key], 'ShowInHistory', 0) == {'error':'changed'}
    assert set_field(read()[key], 'ShowInHistory', 0) == {'saved':True}
    for kind, source in [key, ('Services','reminder')]:
        for field in ('ShowInHistory','ShowPopups'):
            saved = subprocess.check_output(['kreadconfig6','--file',str(config),'--group',kind,'--group',source,'--key',field],text=True)
            assert saved.strip() == 'false'
    locked = read()['Applications','org.lumen.qa.other']
    assert locked['ShowInHistoryLocked'] and locked['ShowInHistory'] == 0
    assert not locked['ShowPopupsLocked']
    preserved = config.read_bytes()
    assert set_field(locked,'ShowInHistory',1) == {'error':'locked'}
    assert set_field(read()[key], 'ShowBadges', 1) == {'error':'invalid'}
    assert config.read_bytes() == preserved
    assert set_field(read()['Applications','@other'], 'ShowPopups', 0) == {'saved':True}
    assert read()['Services','standalone']['ShowPopups'] == 1
    assert set_field(read()[key], 'ShowInHistory', 1) == {'saved':True}
    assert read()[key]['ShowPopups'] == 0
    for line in (b'ShowBadges=false', b'ShowPopupsInDndMode=true', b'WhenScreensMirrored=false', b'[Services][uninstalled]'):
        assert line in config.read_bytes()
    print('PASS real desktop catalogue, linked services, mixed state, stale and locked writes, unrelated preferences, orphan services and unidentified apps')


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    if sys.argv[2:] == ['--private']:
        check(binary)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root/'runtime'
            runtime.mkdir(mode=0o700)
            env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=str(root/'config'), XDG_CONFIG_DIRS=str(root/'system'),
                       XDG_DATA_HOME=str(root/'data'), XDG_CACHE_HOME=str(root/'cache'), XDG_STATE_HOME=str(root/'state'),
                       XDG_RUNTIME_DIR=str(runtime), XDG_CURRENT_DESKTOP='KDE')
            subprocess.run(['dbus-run-session', '--', sys.executable, __file__, binary, '--private'], env=env, check=True)
