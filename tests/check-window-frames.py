#!/usr/bin/env python3
"""Check the window frame helper in a disposable KConfig profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper, root):
    config, policy, runtime = [root / folder for folder in ('config', 'policy', 'runtime')]
    for path in (config, policy, runtime):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_DATA_HOME=str(root / 'data'), XDG_RUNTIME_DIR=str(runtime),
               DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable', QT_QPA_PLATFORM='offscreen')

    def call(action, payload=None):
        return json.loads(subprocess.check_output([helper, action], env=env, input=json.dumps(payload).encode(), timeout=8))

    def save(values, **changes):
        return call('--set-frames', dict(before=values, changes=changes))

    path = config / 'kwinrc'
    path.write_text('[Compositing]\nEnabled=true\n[org.kde.kdecoration2]\nBorderSize=Large\nButtonsOnLeft=MZZ\n')
    original = call('--frames')
    before = original['values']
    assert original['themes'] and before['buttons'][0] == 'MZZ' and before['border'] == 'Auto'
    assert 'error' in save(before, border='Wrong')
    assert save(before, style={'library': 'missing', 'theme': 'gone'}) == {'error': 'missing'}
    assert 'error' in save(before, buttons=['MZZZ', 'X'])
    assert 'error' in save(before, buttons=['M', 'MM'])
    assert 'error' in save(before, closeOnMenu='false')
    assert save(before, tips=False)['notified'] is False
    text = path.read_text()
    assert 'ButtonsOnLeft=MZZ' in text and 'BorderSize=Large' in text and 'library=' not in text
    assert save(before, tips=True) == {'error': 'changed'}
    assert save(before, buttons=['MZ_', '_ZX'])['values']['buttons'] == ['MZ_', '_ZX']
    assert save(before, buttons=['X', 'M'], border='Huge') == {'error': 'changed'}
    assert 'BorderSize=Large' in path.read_text()
    assert save(before, border='Huge')['values']['border'] == 'Huge'
    now = call('--frames')['values']
    assert save(now, border='Auto')['values']['border'] == 'Auto'
    assert 'BorderSize=Huge' in path.read_text() and 'Enabled=true' in path.read_text()
    (policy / 'kwinrc').write_text('[org.kde.kdecoration2]\nShowToolTips[$i]=true\n')
    locked = call('--frames')
    assert 'tips' in locked['locked']
    assert save(locked['values'], tips=False, border='Tiny') == {'error': 'locked'}
    assert call('--frames')['values']['border'] == 'Auto'
    print('PASS installed catalog, scoped edits, custom buttons, stale layout, validation, policy, offline save')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        check(Path(sys.argv[1]).resolve(strict=True), Path(folder))
