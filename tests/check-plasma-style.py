#!/usr/bin/env python3
"""Check the Plasma style picker with a real style package and a disposable profile."""
import base64
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from PIL import Image


def check(executable, root):
    config = root / 'config'
    system = root / 'policy'
    runtime = root / 'run'
    for path in (config, system, runtime):
        path.mkdir(mode=0o700)
    env = {**os.environ, 'HOME': str(root), 'XDG_CONFIG_HOME': str(config),
           'XDG_CONFIG_DIRS': str(system), 'XDG_RUNTIME_DIR': str(runtime), 'QT_QPA_PLATFORM': 'offscreen',
           'XDG_DATA_HOME': str(root / 'data'), 'XDG_DATA_DIRS': str(root / 'system-data') + ':/usr/share', 'XDG_CACHE_HOME': str(root / 'cache'),
           'DBUS_SYSTEM_BUS_ADDRESS': 'unix:path=/dev/null', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/dev/null'}

    def call(operation, **kwargs):
        return json.loads(subprocess.check_output([executable, operation], input=json.dumps(kwargs).encode(),
                                                  env=env, timeout=16))

    theme = '-QA Ä'
    package = root / 'data/plasma/desktoptheme' / theme
    widgets = package / 'widgets'
    widgets.mkdir(parents=True)
    (package / 'metadata.json').write_text(json.dumps({'KPlugin': {'Id': theme, 'Name': 'QA'}}))
    asset = widgets / 'panel-background.svg'
    drawing = '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect id="center" width="32" height="32" fill="#ca126a"/></svg>'
    asset.write_text(drawing)
    plasmarc = config / 'plasmarc'
    plasmarc.write_text('[Theme]\nname=default\n[Unrelated]\nvalue=keep\n')
    initial = plasmarc.read_bytes()
    catalogue = call('--list')
    assert theme in [item['id'] for item in catalogue['themes']]
    # Panel styles are keyed by directory, even when two metadata files declare the same plugin ID.
    display_id = 'lumen-directory-name'
    system_package = root / 'system-data/plasma/desktoptheme' / display_id
    system_package.mkdir(parents=True)
    (system_package / 'metadata.json').write_text(json.dumps({'KPlugin': {'Id': theme, 'Name': 'System example'}}))
    local_package = package.parent / display_id
    local_package.mkdir()
    legacy = local_package / 'metadata.desktop'
    legacy.write_text('[Desktop Entry]\nName=Personal example\n')

    def row():
        return next(r for r in call('--list')['themes'] if r['id'] == display_id)

    assert row()['name'] == 'Personal example' and row()['removal']
    legacy.write_text('[Desktop Entry]\nName=Hidden example\nNoDisplay=true\n')
    assert row()['name'] == 'System example' and not row()['removal']
    assert call('--remove', theme=display_id, token='expired')['error'] == 'protected'
    assert local_package.is_dir() and system_package.is_dir()
    local_json = local_package / 'metadata.json'
    local_json.write_text(json.dumps({'KPlugin':{'Id':theme,'Name':'Modern example'}}))
    assert row()['name'] == 'Modern example'
    assert call('--preview', theme='../' + theme)['error'] == 'invalid'
    sample = call('--preview', theme=theme)
    assert all(sample['images']), 'missing package elements must fall back to installed artwork'
    panel = Image.open(io.BytesIO(base64.b64decode(sample['images'][0]))).convert('RGB')
    assert panel.getpixel((15, 33)) == (202, 18, 106)
    selection = dict(theme=theme, stamp=sample['stamp'], before=catalogue['state'])
    assert plasmarc.read_bytes() == initial
    with (runtime / 'lumen-plasma-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert call('--apply', **selection)['error'] == 'busy'
    asset.write_text(drawing.replace('ca126a', 'a0324f'))
    assert call('--apply', **selection)['error'] == 'changed'
    assert plasmarc.read_bytes() == initial
    selection['stamp'] = call('--preview', theme=theme)['stamp']
    assert call('--apply', **selection)['state']['theme'] == theme
    assert 'name=' + theme in plasmarc.read_text() and 'value=keep' in plasmarc.read_text()
    assert call('--apply', **selection)['error'] == 'changed'
    default = dict(theme='default', stamp=call('--preview', theme='default')['stamp'], before=call('--list')['state'])
    assert call('--apply', **default)['state']['theme'] == 'default'
    # Exercise the same package, catalogue and trash operations used by the settings page.
    style_id = 'lumen-style-example'
    archive = root / 'style.zip'
    with zipfile.ZipFile(archive, 'w') as files:
        files.writestr('Example/metadata.json', json.dumps({'KPlugin': {'Id': style_id, 'Name': 'Example'}}))
        files.writestr('Example/widgets/panel-background.svg', drawing)
        files.writestr('Example/COPYING', 'Test artwork')
    user_style = package.parent / style_id

    def installed():
        return next(r for r in call('--list')['themes'] if r['id'] == style_id)

    assert call('--install', path=str(archive)) == {'installed': style_id}
    assert call('--install', path=str(archive))['error'] == 'exists'
    assert (user_style / 'COPYING').read_text() == 'Test artwork'
    assert not list(user_style.parent.parent.glob('.lumen-style-*'))
    assert call('--list')['state']['theme'] == 'default'
    installed_preview = call('--preview', theme=style_id)
    assert installed_preview['images'] == sample['images']
    token = installed()['removal']
    assert token and call('--remove', theme=style_id, token='outdated')['error'] == 'changed'
    assert call('--remove', theme='default', token=token)['error'] == 'protected'
    assert call('--apply', theme=style_id, stamp=installed_preview['stamp'], before=call('--list')['state'])['state']['theme'] == style_id
    assert call('--remove', theme=style_id, token=token)['error'] == 'protected'
    assert call('--apply', **(default | {'before':call('--list')['state']}))['state']['theme'] == 'default'
    fallback = package / 'plasmarc'
    fallback.write_text('[Settings]\nFallbackTheme=' + style_id + '\n')
    assert not installed()['removal'] and call('--remove', theme=style_id, token=token)['error'] == 'protected'
    fallback.unlink()
    assert call('--remove', theme=style_id, token=installed()['removal']) == {'removed':style_id}
    assert not user_style.exists()
    assert (root / 'data/Trash/files' / style_id / 'metadata.json').is_file()
    with zipfile.ZipFile(archive, 'w') as files:
        files.writestr('README.txt', 'Just documentation')
    assert call('--install', path=str(archive))['error'] == 'invalid-package'
    assert not list(user_style.parent.parent.glob('.lumen-style-*'))
    generated = 'org.lumen.style-test'
    preset = package.parent / generated
    preset.mkdir()
    metadata = preset / 'metadata.json'
    fields = {'KPlugin': {'Id': generated, 'Name': 'Generated example'}}
    metadata.write_text(json.dumps(fields))
    assert call('--apply-generated', theme=generated, previous='default')['error'] == 'missing'
    metadata.write_text(json.dumps(fields | {'X-Lumen-Generated':1}))
    assert call('--apply-generated', theme=generated, previous=theme)['error'] == 'changed'
    assert call('--apply-generated', theme=generated, previous='default')['state']['theme'] == generated
    assert call('--apply', **(default | {'before':call('--list')['state']}))['state']['theme'] == 'default'
    # Choosing the built-in default should drop an unnecessary override but respect a vendor default.
    assert 'name=' not in plasmarc.read_text()
    (system / 'plasmarc').write_text('[Theme]\nname=breeze-dark\n')
    assert call('--list')['state']['theme'] == 'breeze-dark'
    assert call('--apply', **(default | {'before':call('--list')['state']}))['state']['theme'] == 'default'
    assert 'name=default' in plasmarc.read_text()
    (system / 'plasmarc').write_text('[Theme]\nname[$i]=default\n')
    assert call('--list')['state']['locked'] and call('--apply', **selection)['error'] == 'locked'
    assert call('--install', path=str(archive))['error'] == 'locked'
    assert call('--apply-generated', theme=generated, previous='default')['error'] == 'locked'
    package.rename(root / 'removed')
    assert call('--preview', theme=theme)['error'] == 'missing'


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-plasma-style-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS live catalog, user and vendor priority, legacy and modern metadata, original and inherited artwork, '
          'preview, apply, guarded presets, default, central policy, local install and trash')
