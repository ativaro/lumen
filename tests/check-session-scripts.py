"""Exercise personal session registrations in a fresh XDG profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(apps, hooks, root):
    def call(helper, *args):
        return json.loads(subprocess.check_output([helper, *args], timeout=8))
    def scripts(phase):
        return call(hooks, '--list', phase)['entries']
    def remove(phase, row):
        return call(hooks, '--remove', phase, row['id'], row['token'], row.get('retain') or '')
    source = root / 'notes & review 75% "A".sh'
    body = '#!/bin/sh\nprintf "ok" > "$HOME/session-witness"\n'
    source.write_text(body)
    source.chmod(0o700)
    for phase in ('env', 'shutdown'):
        assert scripts(phase) == []
        assert call(hooks, '--add', phase, source)['saved']
        row, = scripts(phase)
        assert row['path'] == str(source) and not row['missing'] and not row['retain']
        assert call(hooks, '--add', phase, source) == {'error':'exists'}
        link = root / 'config/plasma-workspace' / phase / row['id']
        link.unlink()
        link.write_text(body)
        assert remove(phase, row) == {'error':'changed'} and link.is_file()
        direct, = scripts(phase)
        retained = remove(phase, direct)['retained']
        assert Path(retained).read_text() == body and not link.exists()
        assert call(hooks, '--add', phase, source)['saved']
        row, = scripts(phase)
        assert remove(phase, row)['saved'] and scripts(phase) == [] and source.read_text() == body
        link.symlink_to(root / 'missing')
        stale, = scripts(phase)
        assert stale['missing'] and remove(phase, stale)['saved']
        link.write_text(body)
        second, = scripts(phase)
        assert second['retain'] != retained
        assert Path(remove(phase, second)['retained']).read_text() == body
        assert Path(retained).read_text() == body

    src2 = root / 'environment.sh'
    src2.write_text('export LUMEN_SESSION_QA=yes\n')
    src2.chmod(0o600)
    assert call(hooks, '--add', 'env', src2)['saved']
    envfile = root / 'Local settings [1].sh'
    envfile.write_text('export LUMEN_SOURCE_WITNESS=ok\n')
    assert call(hooks, '--add', 'env', envfile)['saved']
    registered = [root / 'config/plasma-workspace/env' / row['id'] for row in scripts('env')]
    effective = subprocess.check_output(['/bin/sh','/usr/lib/plasma-sourceenv.sh', *registered])
    assert b'LUMEN_SOURCE_WITNESS=ok' in effective.split(b'\0')
    unsupported = root / 'a$script.sh'
    unsupported.symlink_to(source)
    assert call(apps, '--add-script', unsupported) == {'error':'login-path'}
    assert call(hooks, '--add', 'shutdown', src2)['error'] == 'executable'
    assert call(apps, '--add-script', src2)['error'] == 'executable'
    assert call(hooks, '--add', 'shutdown', root / 'notes.bak')['error'] == 'name'
    assert call(hooks, '--add', 'env', root / 'notes.txt')['error'] == 'name'
    assert call(hooks, '--remove', 'env','../else','','')['error'] == 'invalid'

    local = root / 'config/autostart'
    state = call(apps, '--add-script', source)
    assert state['saved']
    def login():
        return next(r for r in call(apps,'--list')['entries'] if r['id'] == state['id'])
    row = login()
    assert row['script'] and row['path'] == str(source) and not row['missing'], row
    assert call(apps, '--add-script', source)['error'] == 'exists'
    assert call(apps, '--disable', row['id'], row['token'])['saved'] and not login()['enabled']
    assert call(apps, '--enable', row['id'], login()['token'])['saved'] and login()['enabled']
    # Independent desktop consumers resolve the sender's literal path and its punctuation.
    slots = [root / s for s in ('normal','early','late')]
    for slot in slots:
        slot.mkdir()
    subprocess.run(['/usr/lib/systemd/user-generators/systemd-xdg-autostart-generator', *slots], check=True)
    units = [p.read_text() for slot in slots for p in slot.glob('*.service') if not p.is_symlink()]
    assert any('/usr/bin/env' in unit and '75%%' in unit for unit in units), units
    witness = root / 'session-witness'
    assert not witness.exists()
    subprocess.run(['gio', 'launch', local / state['id']], check=True)
    import time
    for _ in range(100):
        if witness.exists():
            break
        time.sleep(.025)
    assert witness.read_text() == 'ok'
    assert call(apps, '--remove', row['id'], login()['token'])['saved']
    old = local / 'existing.desktop'
    old.write_text('[Desktop Entry]\nType=Application\nName=Prior script\nExec=/bin/true\nX-KDE-AutostartScript=true\n')
    prior = next(r for r in call(apps,'--list')['entries'] if r['id'] == old.name)
    assert prior['script'] and prior['path'] == '/bin/true'
    assert source.read_text() == body and source.stat().st_mode & 0o777 == 0o700
    print('PASS three session phases, original files, stale writes, duplicate and missing targets, existing registrations, disabled scripts, actual GLib launch and systemd generator')


if __name__ == '__main__':
    apps, hooks = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:3])
    if sys.argv[3:] == ['--private']:
        check(apps, hooks, Path.home())
    else:
        with tempfile.TemporaryDirectory(prefix='lumen-session-scripts-') as tmp:
            root = Path(tmp)
            (root/'runtime').mkdir(mode=0o700)
            env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=str(root/'config'), XDG_CONFIG_DIRS=str(root/'site'),
                       XDG_DATA_HOME=str(root/'data'), XDG_RUNTIME_DIR=str(root/'runtime'), XDG_CURRENT_DESKTOP='KDE',
                       XDG_CACHE_HOME=str(root/'cache'), DBUS_SYSTEM_BUS_ADDRESS='unix:path=/nonexistent', QT_QPA_PLATFORM='offscreen')
            subprocess.run(['dbus-run-session','--',sys.executable,__file__,apps,hooks,'--private'], env=env, check=True)
