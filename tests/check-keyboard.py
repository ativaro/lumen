#!/usr/bin/env python3
"""Check the keyboard helper with an isolated user configuration and system policy."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper, root):
    config, policy, runtime = [root / name for name in ('config', 'policy', 'runtime')]
    for directory in (config, policy, runtime):
        directory.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=/dev/null')

    def run(op, data=None):
        return json.loads(subprocess.check_output([helper, op], env=env, input=json.dumps(data), text=True, timeout=8))

    def save(before, **changes):
        return run('--set-keyboard', dict(before=before, changes=changes))

    path = config / 'kcminputrc'
    assert run('--keyboard')['values'] == dict(mode='repeat', delay=600, rate=25, numLock=2)
    assert not path.exists()
    path.write_text('[Keyboard]\nKeyRepeat=accent\nRepeatRate=17.125\n[Mouse]\nMarker=unrelated\n')
    before = run('--keyboard')['values']
    after = save(before, numLock=0)['values']
    assert after == dict(before, numLock=0) and after['mode'] == 'accent' and after['rate'] == 17.125
    original = path.read_bytes()
    assert save(before, delay=200) == {'error': 'changed'}
    for patch in ({'delay': 1}, {'mode': 'unknown'}, {'rate': 0}, {'numLock': 3}):
        assert save(after, **patch) == {'error': 'invalid'}
    (policy / 'kcminputrc').write_text('[Keyboard]\nRepeatRate[$i]=30\n')
    state = run('--keyboard')
    assert state['locked'] == ['rate'] and state['values']['rate'] == 30
    assert save(state['values'], numLock=1, rate=35) == {'error': 'locked'}
    assert path.read_bytes() == original and b'Marker=unrelated' in original
    assert save(state['values'], numLock=2)['values']['numLock'] == 2
    print('PASS keyboard defaults, selective writes, stale state, ranges, legacy values and policy')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-keyboard-') as temp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(temp))
