#!/usr/bin/env python3
"""Exercise font preference transactions in a private KDE profile."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtGui import QFont


def run_tests(helper, root):
    config, policy, runtime = (root / name for name in ('config', 'policy', 'runtime'))
    for directory in (config, policy, runtime):
        directory.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable', QT_QPA_PLATFORM='offscreen')

    def run(op, payload=None):
        return json.loads(subprocess.check_output([helper, op], input=json.dumps(payload).encode(), env=env, timeout=8))

    def save(before, **changes):
        return run('--set-fonts', dict(before=before, changes=changes))

    path = config / 'kdeglobals'
    original = run('--fonts')['values']
    assert set(original) == {'font', 'fixed', 'smallestReadableFont', 'toolBarFont', 'menuFont', 'activeFont'}
    assert not path.exists()
    path.write_text('[Other]\nkeep=yes\n[General]\nfont=Noto Sans,11,-1,5,50,0,0,0,0,0\n')
    before = run('--fonts')['values']
    font = QFont()
    assert font.fromString(before['font']) and font.pointSize() == 11
    one = QFont('DejaVu Sans', 12).toString()
    two = QFont('DejaVu Sans Mono', 14).toString()
    missing = QFont('Missing Lumen QA Font 7192', 13).toString()
    for patch in ({'bogus': one}, {}, {'font': 42}, {'font': 'bad\nfont'}, {'font': one, 'menuFont': missing}):
        prior = path.read_bytes()
        assert save(before, **patch).get('error')
        assert prior == path.read_bytes()
    with (runtime / 'lumen-app-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert save(before, font=one)['error'] == 'busy'
    changed = {k: two if k == 'fixed' else one for k in original if k != 'activeFont'}
    saved = save(before, **changed)
    assert saved['values'] == {**before, **changed} and not saved['notified'], saved
    assert save(before, activeFont=two)['values']['activeFont'] == two
    pixel_font = QFont('DejaVu Sans')
    pixel_font.setPixelSize(17)
    assert save(run('--fonts')['values'], menuFont=pixel_font.toString())['values']['menuFont'] == pixel_font.toString()
    state = run('--fonts')
    assert state['defaults'] == original
    def reset(key, state):
        return run('--set-fonts', dict(before=state['values'], defaults=state['defaults'], changes={key: None}))
    assert reset('menuFont', state)['values']['menuFont'] == original['menuFont']
    (policy / 'kdeglobals').write_text('[General]\nfixed=' + one + '\n')
    assert reset('fixed', state)['error'] == 'changed'
    current = run('--fonts')
    assert current['defaults']['fixed'] == one
    assert reset('fixed', current)['values']['fixed'] == one
    prior = path.read_bytes()
    assert save(before, activeFont=one, fixed=one)['error'] == 'changed'
    assert prior == path.read_bytes() and b'keep=yes' in prior and b'[WM]' in prior
    (policy / 'kdeglobals').write_text('[WM]\nactiveFont[$i]=' + one + '\n')
    current = run('--fonts')
    assert 'activeFont' in current['locked'] and current['values']['activeFont'] == one
    assert save(current['values'], font=two, activeFont=two)['error'] == 'locked'
    assert prior == path.read_bytes()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-fonts-') as root:
        run_tests(Path(sys.argv[1]).resolve(), Path(root))
    print('PASS six font roles, legacy values, validation, field-level conflicts, lock, policy and preservation')
