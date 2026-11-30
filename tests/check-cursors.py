"""Exercise the shipped cursor binaries with disposable XDG directories and a private bus."""
import base64
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import tarfile


def check(binary, root):
    icons = root / 'icons'
    config = root / 'config' / 'kcminputrc'
    defaults = root / 'defaults' / 'kcminputrc'
    defaults.write_text('[Mouse]\ncursorTheme=example\ncursorSize=32\n')
    config.write_text('[Mouse]\notherSetting=keep\n')
    # One static 4x4 Xcursor frame (nominal size 24).
    image = b'Xcur' + struct.pack('<15I', 16, 65536, 1, 0xfffd0002, 24, 28,
                                  36, 0xfffd0002, 24, 1, 4, 4, 0, 0, 0) + b'\xff' * 64
    for name in ('example', 'other', 'hidden'):
        directory = icons / name / 'cursors'
        directory.mkdir(parents=True)
        index = directory.parent / 'index.theme'
        index.write_text('[Icon Theme]\nName=Example\nName[de]=Beispiel\n' +
                         ('Hidden=true\n' if name == 'hidden' else ''))
        for shape in ('left_ptr', 'hand2', 'xterm'):
            (directory / shape).write_bytes(image)
    first = root / 'overlay' / 'example'
    first.mkdir(parents=True)
    (first / 'index.theme').write_text('[Icon Theme]\nName[de]=Überlagerung\n')

    def run(action, **args):
        data = subprocess.check_output([binary, '--' + action], input=json.dumps(args).encode(), timeout=8)
        return json.loads(data)

    def read():
        return run('list')['state']

    listing = run('list')
    assert {item['id']: item['name'] for item in listing['themes']} == {
        'default': 'default', 'example': 'Überlagerung', 'other': 'Beispiel'}
    initial = listing['state']
    assert initial == dict(theme='example', size=32, ownTheme=False, ownSize=False,
                           themeLocked=False, sizeLocked=False), initial
    before_preview = config.read_bytes()
    preview = run('preview', size=48, theme='example')['images']
    assert len(preview) == 3 and all(base64.b64decode(i).startswith(b'\x89PNG') for i in preview)
    assert config.read_bytes() == before_preview
    modified = run('apply', before=initial, theme='other', size=64)['state']
    assert modified['ownTheme'] and modified['ownSize'] and modified == read()
    assert run('apply', before=initial, theme='other', size=16) == {'error': 'changed'}
    assert run('apply', before=modified, theme='missing', size=32) == {'error': 'missing'}
    assert run('apply', before=modified, theme='other', size=999) == {'error': 'invalid'}
    assert run('apply', before=modified, theme='example', size=32,
               inheritTheme=True, inheritSize=True)['state'] == initial
    assert config.read_text() == before_preview.decode()
    automatic = run('apply', before=initial, theme='example', size=0)['state']
    assert automatic['ownSize'] and automatic['size'] == 0
    assert run('apply', before=automatic, theme='example', size=32, inheritSize=True)['state'] == initial
    defaults.write_text('[Mouse]\ncursorTheme=other\ncursorSize[$i]=36\n')
    inherited = read()
    assert inherited['theme'] == 'other' and inherited['size'] == 36 and inherited['sizeLocked']
    assert run('apply', before=inherited, theme='example', size=64) == {'error': 'locked'}
    assert read() == inherited and config.read_bytes() == before_preview
    check_library(run, root, image)
    print('PASS cursor preview, overlay themes, change, stale edits, inherited defaults and locked size')


def check_library(run, root, image):
    package = root / 'designs.tar.gz'
    user_icons = root / 'data' / 'icons'
    def pack(names, content=image):
        with tarfile.open(package, 'w:gz') as tar:
            for name in names:
                for path, data in [('index.theme', b'[Icon Theme]\nName=Sample\n'),
                                   ('cursors/arrow', content), ('LICENSE', b'Test license')]:
                    entry = tarfile.TarInfo(f'{name}/{path}')
                    entry.size = len(data)
                    tar.addfile(entry, io.BytesIO(data))
                for alias in ('left_ptr', 'xterm', 'hand2'):
                    entry = tarfile.TarInfo(f'{name}/cursors/{alias}')
                    entry.type, entry.linkname = tarfile.SYMTYPE, 'arrow'
                    tar.addfile(entry)

    def token(theme):
        return next(row['removal'] for row in run('list')['themes'] if row['id'] == theme)

    baseline = run('list')['state']
    pack(['local-a', 'local-b'])
    choices = run('install', path=str(package))
    assert {r['id'] for r in choices['themes']} == {'local-a', 'local-b'}
    selected = dict(path=str(package), token=choices['token'], key='local-a/')
    assert run('install', **selected) == {'installed': 'local-a'}
    assert run('install', **selected) == {'error': 'exists'}
    assert not (user_icons / 'local-b').exists()
    theme = user_icons / 'local-a'
    assert (theme / 'LICENSE').read_text() == 'Test license'
    assert (theme / 'cursors/left_ptr').samefile(theme / 'cursors/arrow')
    assert all(run('preview', size=24, theme='local-a')['images'])
    assert run('list')['state'] == baseline
    removal = token('local-a')
    assert removal and token('example') is None
    assert run('remove', theme='local-a', token='older') == {'error': 'changed'}
    current = run('apply', before=baseline, theme='local-a', size=baseline['size'])['state']
    assert token('local-a') is None
    assert run('remove', theme='local-a', token=removal) == {'error': 'protected'}
    run('apply', before=current, theme=baseline['theme'], size=baseline['size'],
        inheritTheme=not baseline['ownTheme'], inheritSize=not baseline['ownSize'])
    dependent = user_icons / 'inherited'
    dependent.mkdir()
    (dependent / 'index.theme').write_text('[Icon Theme]\nInherits=local-a\n')
    assert token('local-a') is None
    (dependent / 'index.theme').unlink()
    assert run('remove', theme='local-a', token=removal) == {'removed': True}
    assert not theme.exists() and (root / 'data/Trash/files/local-a/cursors/left_ptr').read_bytes() == image
    pack(['example'])
    assert run('install', **selected) == {'error': 'changed'}
    assert run('install', path=str(package)) == {'error': 'exists'}
    pack(['invalid'], content=b'Xcur')
    assert run('install', path=str(package)) == {'error': 'invalid-package'}
    assert not (user_icons / 'invalid').exists()
    assert run('list')['state'] == baseline
    print('PASS package selection, real preview, alias, duplicate, changed file, active and inherited protection, trash')


def main():
    binary = Path(sys.argv[1]).resolve()
    if len(sys.argv) == 3:
        check(binary, Path(sys.argv[2]))
        return
    with tempfile.TemporaryDirectory(prefix='lumen-cursors-') as tmp:
        root = Path(tmp)
        for name in ('home', 'config', 'defaults', 'run', 'data', 'cache', 'state'):
            (root / name).mkdir(mode=0o700)
        env = dict(PATH=os.environ['PATH'], HOME=str(root / 'home'), XDG_CONFIG_HOME=str(root / 'config'),
                   XDG_CONFIG_DIRS=str(root / 'defaults'), XDG_RUNTIME_DIR=str(root / 'run'),
                   XDG_DATA_HOME=str(root / 'data'), XDG_CACHE_HOME=str(root / 'cache'),
                   XDG_STATE_HOME=str(root / 'state'), LUMEN_LANGUAGE='de', QT_QPA_PLATFORM='offscreen',
                   XCURSOR_PATH=os.pathsep.join(str(root / name) for name in ('data/icons', 'overlay', 'icons')))
        subprocess.run(['dbus-run-session', '--', sys.executable, str(Path(__file__).resolve()), str(binary), tmp],
                       check=True, env=env, timeout=30)


if __name__ == '__main__':
    main()
