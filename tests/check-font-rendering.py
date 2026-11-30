#!/usr/bin/env python3
"""Check the font settings against a separate Fontconfig client in a disposable desktop profile."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper, home):
    config, policy, runtime = (home / name for name in ('.config', 'policy', 'runtime'))
    for directory in (config, policy, runtime):
        directory.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_CACHE_HOME=str(home / '.cache'), XDG_RUNTIME_DIR=str(runtime), QT_QPA_PLATFORM='offscreen',
               DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable')
    def query(op='--smoothing', payload=None):
        return json.loads(subprocess.check_output([helper, op], input=json.dumps(payload).encode(), env=env, timeout=8))

    def save(before, **patch):
        return query('--set-smoothing', {'before': before, 'after': {**before, **patch}})

    def matched(size, prop):
        return subprocess.check_output(['fc-match', '-f', '%{' + prop + '}', f'sans:size={size}'], env=env, text=True)

    target = config / 'fontconfig/fonts.conf'
    rules = target.parent / 'conf.d'
    rules.mkdir(parents=True)
    custom = rules / '79-typeface.conf'
    custom.write_text('<fontconfig><alias><family>Lumen QA</family><prefer><family>serif</family></prefer></alias></fontconfig>')
    original = custom.read_bytes()
    kde = config / 'kdeglobals'
    kde.write_text('[General]\nfont=DejaVu Sans,11,-1,5,50,0,0,0,0,0\n[Other]\nkeep=yes\n')
    before = query()['values']
    assert not target.exists()
    with (runtime / 'lumen-app-style.lock').open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert save(before, antiAliasing=False)['error'] == 'busy'
    for patch in ({'subPixel': 5}, {'antiAliasing': 1}, {'exclude': True, 'excludeFrom': 22, 'excludeTo': 12},
                  {'exclude': True, 'excludeFrom': 0, 'excludeTo': 0}):
        assert save(before, **patch)['error'] == 'invalid'
    assert not target.exists() and custom.read_bytes() == original
    after = save(before, antiAliasing=True, hinting=3, subPixel=2, exclude=True, excludeFrom=10, excludeTo=14)['values']
    assert (matched(12, 'antialias'), matched(24, 'antialias')) == ('False', 'True')
    assert (matched(24, 'hintstyle'), matched(24, 'rgba')) == ('3', '2')
    assert custom.read_bytes() == original and target.exists()
    content = target.read_text().replace('</fontconfig>', '<alias><family>Legacy QA</family><prefer><family>serif</family></prefer></alias></fontconfig>')
    target.write_text(content)
    assert save(before, hinting=2)['error'] == 'changed'
    assert target.read_text() == content
    current = save(after, exclude=False, antiAliasing=False)['values']
    assert not current['exclude'] and matched(24, 'antialias') == 'False'
    assert 'Legacy QA' in target.read_text() and custom.read_bytes() == original
    assert 'font=DejaVu Sans,11,' in kde.read_text() and 'keep=yes' in kde.read_text()
    for key, field in [('XftHintStyle','hinting'), ('XftSubPixel','subPixel'), ('XftAntialias','antiAliasing')]:
        (policy/'kdeglobals').write_text(f'[General]\n{key}[$i]=1\n')
        state = query()
        assert field in state['locked']
        xml = target.read_bytes()
        assert save(state['values'], **{field: {'hinting': 1, 'subPixel': 0, 'antiAliasing': True}[field]})['error'] == 'locked'
        assert target.read_bytes() == xml
    (policy/'kdeglobals').unlink()
    target.write_text('<fontconfig><match')
    old_kde = kde.read_bytes()
    state = query()['values']
    assert save(state, antiAliasing=not state['antiAliasing'])['error'] == 'profile'
    assert target.read_text() == '<fontconfig><match' and kde.read_bytes() == old_kde


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-rendering-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS font rendering, independent size matches, retained custom rules, stale state, locks and malformed XML')
