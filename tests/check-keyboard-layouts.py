#!/usr/bin/env python3
"""Exercise real XKB and KConfig with an isolated user profile and no live session."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper, root):
    config, policy, runtime = [root / key for key in ('config', 'policy', 'runtime')]
    for directory in (config, policy, runtime):
        directory.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=/dev/null')

    def run(op, **data):
        return json.loads(subprocess.check_output([helper, op], env=env, input=json.dumps(data), text=True, timeout=8))

    path = config / 'kxkbrc'
    defaults = run('--keyboard-layouts')
    assert defaults['live'] is None and not defaults['state']['layouts'] and not path.exists()
    assert any(row[:2] == ['ch', 'fr'] for row in defaults['catalog'])
    path.write_text('[Layout]\nLayoutList=us,ch\nVariantList=,fr\nDisplayNames=Work,Perso\n'
                    'LayoutLoopCount=2\nSwitchMode=Window\nOptions=compose:ralt\n[Unrelated]\nMarker=yes\n')
    before = run('--keyboard-layouts')['state']
    def save(state, order): return run('--set-layouts', before=state, order=order)
    new = dict(id='de', variant='neo')
    assert before['scope'] == 'Window'
    with (runtime / 'lumen-app-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert save(before, [1, new, 0]) == {'error': 'busy'}
    result = save(before, [1, new, 0])['state']
    assert result['layouts'] == ['ch', 'de', 'us'] and result['labels'] == ['Perso', '', 'Work']
    assert result['variants'] == ['fr', 'neo']
    original = path.read_bytes()
    assert save(before, [0]) == {'error': 'changed'}
    assert save(result, [1, new]) == {'error': 'invalid'}
    assert save(result, [4]) == {'error': 'invalid'}
    assert save(result, [dict(id='not-a-layout', variant='')]) == {'error': 'missing'}
    (policy / 'kxkbrc').write_text('[Layout]\nDisplayNames[$i]=Team\n')
    state = run('--keyboard-layouts')['state']
    assert 'labels' in state['locked'] and state['labels']==['Team']
    assert save(state, [1, 0, 2]) == {'error': 'locked'}
    assert path.read_bytes()==original
    (policy / 'kwinrc').write_text('[Wayland]\nFollowLocale1=true\n')
    managed=run('--keyboard-layouts')['state']
    assert managed['system'] and save(managed, []) == {'error':'locked'} and path.read_bytes()==original
    (policy / 'kwinrc').unlink()
    (policy / 'kxkbrc').unlink()
    assert not save(result, [])['state']['layouts']
    assert all(x in path.read_text() for x in ['LayoutLoopCount=2', 'SwitchMode=Window', 'Options=compose:ralt', 'Marker=yes'])
    print('PASS catalog, layout order, defaults, custom names, variants, independent policy, stale changes and unrelated keys')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-keyboard-layouts-') as temp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(temp))
