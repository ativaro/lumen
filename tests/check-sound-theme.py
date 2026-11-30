#!/usr/bin/env python3
"""Exercise desktop sound preferences with real KConfig layers in a private XDG profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(binary, root):
    config = root / 'config'
    system = root / 'etc'
    data = root / 'data'
    share = root / 'shared'
    for folder in (config, system, data, share):
        folder.mkdir()
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(system),
               XDG_DATA_HOME=str(data), XDG_DATA_DIRS=str(share), DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable')

    def theme(folder, name, content):
        directory = folder / 'sounds' / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'index.theme').write_text(content)

    theme(share, 'ocean', '[Sound Theme]\nName=Ocean\nDirectories=stereo\n')
    theme(share, 'masked', '[Sound Theme]\nName=System\nDirectories=stereo\n')
    theme(data, 'masked', '[Sound Theme]\nName=Local\nHidden=true\nDirectories=stereo\n')
    theme(data, 'local', '[Sound Theme]\nName=Custom\nExample=../../../other\nDirectories=stereo\n')
    theme(share, 'base', '[Sound Theme]\nName=Base\nDirectories=stereo\n')
    (data / 'sounds' / 'base').mkdir()
    theme(share, 'invalid', '[No Theme]\nName=Not a theme\n')
    user = config / 'kdeglobals'
    vendor = system / 'kdeglobals'
    vendor.write_text('[Sounds]\nTheme=base\nEnable=false\n')
    user.write_text('[General]\nOther=keep\n[Sounds]\nUnrelated=true\n')
    notice = config / 'custom.notifyrc'
    notice.write_text('[Event/complete]\nAction=Sound|Popup\nSound=/existing/audio.wav\n')

    def call(*args):
        return json.loads(subprocess.check_output([binary, *args], env=env, timeout=8))

    def state():
        return call('--sound-themes')['state']

    def apply(before, enabled, choice):
        return call('--set-sound-theme', before['token'], str(int(enabled)), choice)

    def restore():
        return call('--reset-sound-theme', state()['token'])

    listing = call('--sound-themes')
    themes = {row['id']: row for row in listing['themes']}
    assert set(themes) == {'ocean', 'local', 'base'}
    assert themes['local']['example'] == 'dialog-information'
    before = listing['state']
    original_user = user.read_bytes()
    original_rule = notice.read_bytes()
    assert before['theme'] == 'base' and not before['enabled'] and not before['canReset']
    assert apply(before, True, 'masked') == {'error': 'missing'} and user.read_bytes() == original_user
    assert apply(before, True, '../../bad') == {'error': 'missing'}
    changed = apply(before, True, 'local')['state']
    assert changed['theme'] == 'local' and changed['enabled'] and changed['canReset']
    assert apply(before, False, 'base') == {'error': 'changed'}
    (data / 'sounds' / 'local' / 'index.theme').unlink()
    assert apply(changed, False, 'local')['state']['theme'] == 'local'
    restored = restore()['state']
    assert not restored['canReset'] and not restored['enabled'] and restored['theme'] == 'base'
    assert 'Unrelated=true' in user.read_text() and 'Other=keep' in user.read_text()
    assert all(name not in user.read_text() for name in ('Theme=', 'Enable='))
    vendor.write_text('[Sounds]\nEnable[$i]=false\nTheme=base\n')
    before = state()
    assert before['enabledLocked'] and not before['themeLocked']
    assert apply(before, True, 'ocean') == {'error': 'locked'} and state() == before
    assert apply(before, False, 'ocean')['state']['theme'] == 'ocean'
    assert restore()['state']['theme'] == 'base'
    vendor.write_text('[Sounds][$i]\nTheme=ocean\nEnable=false\n')
    before = state()
    assert before['themeLocked'] and before['enabledLocked']
    assert apply(before, False, 'base') == {'error': 'locked'}
    assert call('--preview-sound-theme', '../../unknown') == {'error': 'missing'}
    assert notice.read_bytes() == original_rule


if __name__ == '__main__':
    with TemporaryDirectory(prefix='lumen-sound-theme-') as folder:
        check(Path(sys.argv[1]).resolve(strict=True), Path(folder))
    print('PASS desktop sound settings, XDG precedence, absent theme, independent locks, stale writes, inheritance and per-event preservation')
