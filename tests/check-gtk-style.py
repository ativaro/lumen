#!/usr/bin/env python3
"""Exercise GTK style selection in a temporary profile on a test display."""
import base64
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(helper, root):
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
               XDG_DATA_HOME=str(root / 'data'), GSETTINGS_BACKEND='keyfile')
    env.pop('GTK_THEME', None)
    # Keep the compositor socket available, but isolate the helper's session lock.
    runtime = root / 'runtime'
    runtime.mkdir(mode=0o700)
    display = env.get('WAYLAND_DISPLAY')
    if display and not os.path.isabs(display):
        env['WAYLAND_DISPLAY'] = str(Path(env['XDG_RUNTIME_DIR']) / display)
    env['XDG_RUNTIME_DIR'] = str(runtime)

    def call(op, **request):
        raw = subprocess.check_output([helper, '--gtk-' + op], env=env,
                                      input=json.dumps(request).encode(), timeout=12)
        return json.loads(raw)

    def select():
        return dict(theme='QA-Lumen', stamp=call('preview', theme='QA-Lumen')['stamp'],
                    before=call('list')['state'])

    themes = root / 'data/themes'
    css = themes / 'QA-Lumen/gtk-3.0/gtk.css'
    css.parent.mkdir(parents=True)
    css.write_text('button { background-image: none; background-color: #ea501d; }')
    (themes / 'QA-Keys/gtk-3.0').mkdir(parents=True)
    (themes / 'QA-Keys/gtk-3.0/gtk-keys.css').touch()
    ids = {row['id'] for row in call('list')['themes']}
    assert {'Adwaita', 'QA-Lumen'} <= ids and 'QA-Keys' not in ids
    assert call('preview', theme='../unavailable')['error'] == 'invalid'
    assert call('preview', theme='QA-Keys')['error'] == 'missing'
    sample = call('preview', theme='QA-Lumen')
    assert len(sample['images']) == 3
    assert all(base64.b64decode(img).startswith(b'\x89PNG\r\n\x1a\n') for img in sample['images'])

    config = root / 'config'
    gtk3, gtk4 = (config / f'gtk-{v}.0/settings.ini' for v in (3, 4))
    for p in (gtk3, gtk4):
        p.parent.mkdir(parents=True)
    original = b'# custom\r\n[Other]\r\ngtk-theme-name=X\r\n[Settings]\r\n# preserved\r\ngtk-theme-name=Before\r\n'
    gtk3.write_bytes(original)
    gtk3.chmod(0o640)
    req = select()
    assert req['before']['outOfSync'] and not gtk4.exists()
    assert gtk3.read_bytes() == original
    css.write_text(css.read_text().replace('#ea501d', '#06b410'))
    assert call('apply', **req)['error'] == 'changed' and gtk3.read_bytes() == original
    req = select()
    gtk4.write_text('[Settings]\ngtk-theme-name=External\n')
    assert call('apply', **req)['error'] == 'changed' and gtk3.read_bytes() == original
    gtk4.unlink()
    with (runtime / 'lumen-gtk-style.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert call('apply', **select())['error'] == 'busy'
    attrs = select()
    gtk3.write_bytes(original + b'# concurrent unrelated edit\r\n')
    result = call('apply', **attrs)['state']
    assert result['theme'] == 'QA-Lumen' and result['userSet'] and not result['outOfSync']
    assert gtk3.read_bytes() == original.replace(b'=Before', b'=QA-Lumen') + b'# concurrent unrelated edit\r\n'
    assert gtk3.stat().st_mode & 0o777 == 0o640
    assert gtk4.read_text() == '[Settings]\ngtk-theme-name=QA-Lumen\n'
    assert call('apply', **select())['state'] == result

    # Leave the administrator's policy, linked files and the other profile intact.
    for text in ('[Settings][$i]\n', '[Settings]\ngtk-theme-name[$i]=Other\n'):
        gtk3.write_text(text)
        assert call('apply', **select())['error'] == 'locked'
        assert gtk3.read_text() == text
    gtk3.write_text('[Settings]\n')
    os.link(gtk3, root / 'protected')
    assert call('apply', **select())['error'] == 'locked'
    gtk3.unlink()
    gtk3.symlink_to(root / 'protected')
    assert call('list')['error'] == 'profile'
    assert (root / 'protected').read_text() == '[Settings]\n'
    gtk3.unlink()
    # If the second write cannot be made, the first one's original absence is restored.
    gtk4.write_bytes(b'[Settings]\n#' + b' ' * (1024 * 1024 - len(b'[Settings]\n#')))
    failed = call('apply', **select())
    assert failed.get('error') == 'profile' and not gtk3.exists(), failed
    print('PASS GTK previews, stale input, file preservation, concurrent edits, lock and rollback')


if __name__ == '__main__':
    with TemporaryDirectory(prefix='lumen-gtk-style-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
