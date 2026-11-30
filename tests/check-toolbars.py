#!/usr/bin/env python3
"""Exercise desktop toolbar editing against isolated real KConfig files."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(program, root):
    config, policy, runtime = (root / name for name in ('config', 'policy', 'run'))
    for path in (config, policy, runtime):
        path.mkdir(mode=0o700)
    env = {**os.environ, 'HOME': str(root), 'XDG_CONFIG_HOME': str(config), 'XDG_CONFIG_DIRS': str(policy),
           'XDG_RUNTIME_DIR': str(runtime), 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/dev/null'}
    path = config / 'kdeglobals'

    def run(op, payload=None):
        return json.loads(subprocess.check_output([program, op], env=env, input=json.dumps(payload).encode(), timeout=8))

    def save(before, **changes):
        return run('--set-toolbars', dict(before=before, changes=changes))

    default = run('--toolbars')['values']
    assert default == dict(main='TextBesideIcon', secondary='TextBesideIcon', buttons=True, menus=True)
    assert not path.exists()
    path.write_text('[Other]\nkeep=yes\n[KDE]\nwidgetStyle=Fusion\n[Toolbar style]\nToolButtonStyle=IconTextRight\n')
    before = run('--toolbars')['values']
    assert before['main'] == 'IconTextRight'
    for change in (dict(main='unsupported'), dict(menus='true'), dict(other=False), {}):
        original = path.read_bytes()
        assert save(before, **change)['error'] == 'invalid'
        assert path.read_bytes() == original
    with (runtime / 'lumen-app-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert save(before, buttons=False)['error'] == 'busy'
    first = save(before, secondary='TextUnderIcon', buttons=False)
    assert first['values'] == {**before, 'secondary': 'TextUnderIcon', 'buttons': False}
    assert not first['notified']
    merged = save(before, menus=False)['values']
    assert merged == {**first['values'], 'menus': False}
    original = path.read_bytes()
    assert save(before, main='TextOnly', buttons=False)['error'] == 'changed'
    assert path.read_bytes() == original
    (policy / 'kdeglobals').write_text('[Toolbar style]\nToolButtonStyleOtherToolbars[$i]=NoText\n')
    current = run('--toolbars')
    assert 'secondary' in current['locked'] and current['values']['secondary'] == 'NoText'
    assert save(current['values'], main='TextOnly', secondary='TextBesideIcon')['error'] == 'locked'
    assert path.read_bytes() == original
    assert save(current['values'], main='TextOnly')['values']['main'] == 'TextOnly'
    assert all(line in path.read_text() for line in ('keep=yes', 'widgetStyle=Fusion', 'ToolButtonStyleOtherToolbars=TextUnderIcon'))
    print('PASS toolbar defaults, legacy values, concurrent edits, policies, invalid input and preservation')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-toolbars-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
