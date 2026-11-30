#!/usr/bin/env python3
"""Verify widget style selection in a private profile using actual Qt style plugins."""
import base64
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image


def check(program, root):
    config = root / 'config'
    policy = root / 'policy'
    runtime = root / 'run'
    for path in (config, policy, runtime):
        path.mkdir(mode=0o700)
    env = {**os.environ, 'HOME': str(root), 'XDG_CONFIG_HOME': str(config), 'XDG_CONFIG_DIRS': str(policy),
           'XDG_DATA_HOME': str(root / 'data'), 'XDG_DATA_DIRS': '/usr/share', 'XDG_CURRENT_DESKTOP': 'KDE',
           'XDG_RUNTIME_DIR': str(runtime), 'XDG_CACHE_HOME': str(root / 'cache'), 'QT_QPA_PLATFORM': 'offscreen',
           'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/dev/null', 'DBUS_SYSTEM_BUS_ADDRESS': 'unix:path=/dev/null'}
    globals_file = config / 'kdeglobals'
    globals_file.write_text('[KDE]\nwidgetStyle=bReEzE\nunionStyle=remember\n[Other]\nkeep=yes\n')
    initial = globals_file.read_bytes()

    def call(op, **req):
        return json.loads(subprocess.check_output([program, '--' + op], env=env,
                                                  input=json.dumps(req).encode(), timeout=16))

    def select(theme):
        return dict(theme=theme, before=call('list')['state'], stamp=call('preview', theme=theme)['stamp'])

    def rejected(request, expected):
        before = globals_file.read_bytes()
        assert call('apply', **request).get('error') == expected
        assert globals_file.read_bytes() == before

    listing = call('list')
    assert listing['state']['theme'] == 'qt:breeze'
    ids = [t['id'] for t in listing['themes']]
    assert {'qt:breeze', 'qt:fusion', 'qt:windows'} <= set(ids)
    displayed = call('preview', theme='qt:fusion')
    assert len(displayed['images']) == 3 and all(displayed['images'])
    assert displayed['images'] != call('preview', theme='qt:windows')['images']
    for color in ('23,40,54', '235,243,249'):
        globals_file.write_bytes(initial + f'[Colors:Window]\nBackgroundNormal={color}\n'.encode())
        sample = call('preview', theme='qt:fusion')['images'][1]
        checkbox = Image.open(io.BytesIO(base64.b64decode(sample))).convert('RGB')
        assert checkbox.getpixel((checkbox.width - 1, 0)) == tuple(map(int, color.split(',')))
    globals_file.write_bytes(initial)
    selected = select('qt:fusion')
    assert globals_file.read_bytes() == initial
    with (runtime / 'lumen-app-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rejected(selected, 'busy')
    rejected({**selected, 'stamp': 'another preview'}, 'changed')
    assert call('apply', **selected)['state']['theme'] == 'qt:fusion'
    assert 'unionStyle=remember' in globals_file.read_text() and 'keep=yes' in globals_file.read_text()
    rejected(selected, 'changed')
    rejected({**selected, 'theme': 'qt:not-installed'}, 'missing')

    override = root / 'data/kstyle/themes/qtwindows.themerc'
    override.parent.mkdir(parents=True)
    metadata = '[KDE]\nWidgetStyle=Windows\n[Misc]\nName=QA Windows\n'
    override.write_text(metadata)
    assert any(row['id'] == 'qt:windows' and row['name'] == 'QA Windows' for row in call('list')['themes'])
    pending = select('qt:windows')
    override.write_text(metadata + '[Desktop Entry]\nHidden=true\n')
    assert all(row['id'] != 'qt:windows' for row in call('list')['themes'])
    rejected(pending, 'missing')
    override.unlink()

    base = Path('/usr/share/union/styles/breeze')
    if base.is_dir() and 'union:breeze' in ids:
        variant = root / 'data/union/styles/lumen-qa'
        shutil.copytree(base, variant)
        css = variant / 'contents/css/button.css'
        # Make this package visually identifiable independent of its display name.
        css.write_text(css.read_text().replace('custom-color("kcolorscheme", "active", "button", "background", "normal")', '#dc3388')
                       .replace('custom-color("kcolorscheme", "inactive", "button", "background", "normal")', '#dc3388'))
        custom = select('union:lumen-qa')
        source = call('preview', theme=custom['theme'])['images'][0]
        rgb = Image.open(io.BytesIO(base64.b64decode(source))).convert('RGB')
        assert any(color == (220, 51, 136) for _, color in rgb.getcolors(rgb.width * rgb.height)), 'Union preview must render the selected package'
        assert call('apply', **custom)['state']['theme'] == 'union:lumen-qa'
        assert 'unionStyle=lumen-qa' in globals_file.read_text()
        assert call('apply', **select('union:breeze'))['state']['theme'] == 'union:breeze'
        stale = select(custom['theme'])
        shutil.rmtree(variant)
        rejected(stale, 'missing')
        print('PASS named Union package pixels, switch and removal')

    (policy / 'kdeglobals').write_text('[KDE]\nwidgetStyle[$i]=Fusion\n')
    listing = call('list')
    assert listing['state']['widgetLocked']
    assert all(row['locked'] for row in listing['themes'] if row['id'] != 'qt:fusion')
    rejected(select('qt:windows'), 'locked')
    (policy / 'kdeglobals').write_text('[KDE]\nunionStyle[$i]=breeze\n')
    assert call('apply', **select('qt:windows'))['state']['theme'] == 'qt:windows'


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-app-style-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS widget style preview, selection, stale state, policy and unrelated settings')
