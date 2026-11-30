#!/usr/bin/env python3
"""Exercise the installed Lumen palette helpers in a disposable, offline profile."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def check(executable, root):
    config = root / 'config'
    policy = root / 'policy'
    runtime = root / 'runtime'
    schemes = root / 'data/color-schemes'
    for folder in (config, policy, runtime, schemes):
        folder.mkdir(mode=0o700, parents=True)
    env = {**os.environ, 'HOME': str(root), 'XDG_CONFIG_HOME': str(config),
           'XDG_CONFIG_DIRS': str(policy), 'XDG_RUNTIME_DIR': str(runtime),
           'XDG_DATA_HOME': str(root / 'data'), 'XDG_DATA_DIRS': '/usr/local/share:/usr/share',
           'XDG_CACHE_HOME': str(root / 'cache'), 'XDG_STATE_HOME': str(root / 'state'),
           'QT_QPA_PLATFORM': 'offscreen', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/dev/null',
           'DBUS_SYSTEM_BUS_ADDRESS': 'unix:path=/dev/null'}

    def call(operation, request=None):
        raw = subprocess.check_output([executable, operation], env=env, timeout=15,
                                      input=json.dumps(request or {}).encode())
        return json.loads(raw)

    def target(catalogue, identifier, mode, color=''):
        row = next(s for s in catalogue['schemes'] if s['id'] == identifier)
        return dict(scheme=identifier, file=row['file'], stamp=catalogue['state']['stamp'],
                    mode=mode, color=color)

    global_config = config / 'kdeglobals'
    global_config.write_text('[General]\nColorScheme=BreezeDark\n[Icons]\nTheme=LumenTest\n')
    source = schemes / 'QA Palette.colors'
    shutil.copyfile('/usr/share/color-schemes/BreezeLight.colors', source)
    request = target(call('--list'), 'QA Palette', 'custom', '#9b4877')
    before = global_config.read_bytes()
    preview = call('--preview', request)['palette']
    assert global_config.read_bytes() == before
    state = call('--apply', request)['state']
    assert (state['scheme'], state['color']) == ('QA Palette', '#9b4877')
    for role, group, field in [('window', 'Window', 'BackgroundNormal'), ('text', 'Window', 'ForegroundNormal'),
                               ('selection', 'Selection', 'BackgroundNormal'), ('selectedText', 'Selection', 'ForegroundNormal')]:
        value = subprocess.check_output(['kreadconfig6', '--file', 'kdeglobals', '--group', 'Colors:' + group,
                                         '--key', field], env=env, text=True).strip()
        assert '#' + ''.join(f'{int(v):02x}' for v in value.split(',')[:3]) == preview[role]
    assert 'Theme=LumenTest' in global_config.read_text()

    def rejected(selection, expected):
        previous = global_config.read_bytes()
        assert call('--apply', selection).get('error') == expected
        assert global_config.read_bytes() == previous

    rejected(request, 'changed')
    current = call('--list')
    request = target(current, 'QA Palette', 'scheme')
    source.write_text(source.read_text() + '\n# edited\n')
    rejected(request, 'changed')
    source.unlink()
    rejected(request, 'missing')
    restored = call('--apply', target(current, 'BreezeDark', 'scheme'))['state']
    assert restored['mode'] == 'scheme' and restored['color'] == ''
    (policy / 'kdeglobals').write_text('[General]\nColorScheme[$i]=BreezeDark\n')
    current = call('--list')
    assert current['state']['locked']
    rejected(target(current, 'BreezeLight', 'scheme'), 'locked')
    assert not list(runtime.glob('lumen-palette-*'))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-system-colors-') as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
    print('PASS isolated system color preview, apply, accent, stale selection, removal and policy')
