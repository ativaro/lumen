#!/usr/bin/env python3
"""Check a real GTK package lifecycle using only a disposable profile and a test display."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile

from PIL import Image


def bundle(path, color='#13734d'):
    with tarfile.open(path, 'w:gz') as archive:
        def add(name, data=b'', link=None):
            member = tarfile.TarInfo(name)
            if link is not None:
                member.type = tarfile.SYMTYPE
                member.linkname = link
                archive.addfile(member)
            else:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        add('themes/LICENSE', b'QA licence')
        for name in ('Lumen QA Green', 'Lumen QA Blue'):
            root = 'themes/' + name + '/'
            add(root + 'gtk-3.0/gtk.css', b'@import "../art/controls.css";')
            add(root + 'gtk-4.0/gtk.css', b'button { color: white; }')
            add(root + 'common/controls.css', f'button {{ background-image: none; background-color: {color}; }}'.encode())
            add(root + 'art', link='common')
            add(root + 'installer.sh', b'# not artwork')
            add(root + 'gtk-3.0/settings.ini', b'[Settings]\n')
            add(root + 'xfwm4/style.svg', b'in another component')


def check(helper, root):
    environment = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root/'config'),
                       XDG_DATA_HOME=str(root/'data'), GSETTINGS_BACKEND='keyfile')
    run = root/'runtime'
    run.mkdir(mode=0o700)
    if environment.get('WAYLAND_DISPLAY') and not os.path.isabs(environment['WAYLAND_DISPLAY']):
        environment['WAYLAND_DISPLAY'] = str(Path(environment['XDG_RUNTIME_DIR'])/environment['WAYLAND_DISPLAY'])
    environment['XDG_RUNTIME_DIR'] = str(run)

    def call(op, **request):
        output = subprocess.check_output([helper, '--gtk-' + op], env=environment,
                                         input=json.dumps(request).encode(), timeout=55)
        return json.loads(output)

    def listing():
        return {row['id']: row for row in call('list')['themes']}

    def apply(name):
        preview = call('preview', theme=name)
        return call('apply', before=call('list')['state'], stamp=preview['stamp'], theme=name)

    archive = root/'Bundle.tar.gz'
    package_dir = root/'data/themes'
    name = 'Lumen QA Green'
    original = call('list')['state']
    bundle(archive)
    choices = call('install', path=str(archive))
    assert {x['id'] for x in choices['choices']} == {name, 'Lumen QA Blue'}
    assert name not in listing() and not any(package_dir.iterdir())
    bundle(archive, color='#f3852f')
    args = dict(path=str(archive), choice=name, digest=choices['digest'])
    assert call('install', **args)['error'] == 'changed'
    args['digest'] = call('install', path=str(archive))['digest']
    assert call('install', **args) == {'installed': name}
    assert call('list')['state'] == original
    package = package_dir/name
    assert (package/'LICENSE').read_bytes() == b'QA licence'
    assert (package/'art/controls.css').is_file() and not (package/'art').is_symlink()
    assert not any((package/p).exists() for p in ['gtk-3.0/settings.ini', 'xfwm4', 'installer.sh'])
    assert call('install', **args)['error'] == 'exists'
    raw = call('preview', theme=name)['images'][0]
    image = Image.open(io.BytesIO(base64.b64decode(raw))).convert('RGB')
    assert (243,133,47) in image.getdata(), 'Preview must use artwork from the archive'
    token = listing()[name]['removal']
    assert token and apply(name)['state']['theme'] == name
    assert call('remove', theme=name, token=token)['error'] == 'protected'
    assert apply('Adwaita')['state']['theme'] == 'Adwaita'
    gtk4 = root/'config/gtk-4.0/settings.ini'
    gtk4.write_text('[Settings]\ngtk-theme-name=' + name + '\n')
    assert call('remove', theme=name, token=token)['error'] == 'protected'
    gtk4.unlink()
    (package/'xfwm4').mkdir()
    assert listing()[name]['removal'] is None
    (package/'xfwm4').rmdir()
    assert call('remove', theme=name, token=token)['error'] == 'changed'
    assert call('remove', theme=name, token=listing()[name]['removal']) == {'removed': name}
    assert name not in listing()
    assert any((d/'gtk-3.0/gtk.css').is_file() for d in (root/'data/Trash/files').iterdir())

    flat = root/'Flat style.zip'
    with ZipFile(flat,'w') as archive:
        archive.writestr('gtk-3.0/gtk.css','button { color: red; }')
    assert call('install', path=str(flat)) == {'installed':'Flat style'}
    # A style which lives outside the new library in an older GTK personal directory.
    legacy = root/'.themes'/'Legacy'
    (legacy/'gtk-3.0').mkdir(parents=True)
    (legacy/'gtk-3.0/gtk.css').write_text('button { color: blue; }')
    assert listing()['Legacy']['removal']
    (package_dir/'Legacy').mkdir()
    assert listing()['Legacy']['removal'] is None
    assert not listing()['Adwaita']['removal']
    with ZipFile(flat,'w') as archive:
        archive.writestr('Odd/README','no GTK style')
    assert call('install', path=str(flat))['error'] == 'invalid-package'
    assert not list((root/'data').glob('.lumen-style-*'))
    print('PASS GTK archive import, variant confirmation, preview pixels, protected styles, trash and old user themes')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-gtk-library-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
