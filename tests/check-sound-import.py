#!/usr/bin/env python3
"""Check local sound package installation using isolated XDG roots."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor


def check(binary, root):
    data = root / 'user'
    shared = root / 'shared'
    (shared / 'sounds' / 'system').mkdir(parents=True)
    config = root / 'config'
    config.mkdir()
    prefs = config / 'kdeglobals'
    original = b'[Sounds]\nEnable=false\nTheme=system\n'
    prefs.write_bytes(original)
    env = dict(os.environ, HOME=str(root), XDG_DATA_HOME=str(data), XDG_DATA_DIRS=str(shared),
               XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(root / 'etc'))

    def run(*args):
        return json.loads(subprocess.check_output([binary, *args], env=env, timeout=10))

    def install(path, *args):
        return run('--import-sound-package', str(path), *args)

    index = b'[Sound Theme]\nName=Test Chime\nName[de]=Testklang\nDirectories=stereo\nExample=ready\n[stereo]\nOutputProfile=stereo\n'
    files = {'index.theme': index, 'stereo/ready.disabled': b'', 'COPYING': b'Example license'}
    single = root / 'clear.v2.zip'
    def archive(path, entries):
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            for name, value in entries.items():
                z.writestr(name, value)
    archive(single, files)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(install, [single, single]))
    assert sum(r.get('installed') == 'clear.v2' for r in replies) == 1, replies
    assert sum(r.get('error') == 'exists' for r in replies) == 1, replies
    target = data / 'sounds' / 'clear.v2'
    assert (target / 'COPYING').read_bytes() == files['COPYING']
    assert (target / 'stereo/ready.disabled').is_file()
    assert target.name in {s['id'] for s in run('--sound-themes')['themes']}
    (target / 'COPYING').write_text('Keep mine')
    assert install(single) == {'error': 'exists'} and (target / 'COPYING').read_text() == 'Keep mine'

    bundle = root / 'collection.tar.xz'
    with tarfile.open(bundle, 'w:xz') as tar:
        for name in ('one', 'two'):
            for rel, value in files.items():
                item = tarfile.TarInfo(f'./collection/{name}/{rel}')
                item.size = len(value)
                tar.addfile(item, io.BytesIO(value))
            alias = tarfile.TarInfo(f'./collection/{name}/stereo/alias.disabled')
            alias.type, alias.linkname = tarfile.SYMTYPE, 'ready.disabled'
            tar.addfile(alias)
    choices = install(bundle)
    assert {t['id'] for t in choices['themes']} == {'one', 'two'} and not (data/'sounds/one').exists()
    second = next(t for t in choices['themes'] if t['id'] == 'two')
    assert install(bundle, choices['token'], second['key'])['installed'] == 'two'
    assert (data / 'sounds/two/stereo/alias.disabled').is_file() and not (data / 'sounds/one').exists()
    archive(bundle, files)
    assert install(bundle, choices['token'], second['key']) == {'error': 'changed'}
    bad = root / 'empty.zip'
    archive(bad, {'README': b'empty'})
    assert install(bad) == {'error': 'invalid-package'}
    archive(bad, {'folder/index.theme': index})
    assert install(bad) == {'error': 'invalid-package'}
    archive(bad, {'system/' + k: v for k, v in files.items()})
    assert install(bad) == {'error': 'exists'}
    assert not (data / 'sounds/system').exists()
    assert prefs.read_bytes() == original
    assert {p.name for p in (data / 'sounds').iterdir()} == {'two', 'clear.v2'}

    for name, mode in [('raw.tar', 'w'), ('soft.tar.gz', 'w:gz'), ('deep.tar.bz2', 'w:bz2')]:
        path = root / name
        with tarfile.open(path, mode) as tar:
            for key, value in files.items():
                member = tarfile.TarInfo('index.desktop' if key == 'index.theme' else key)
                member.size = len(value)
                tar.addfile(member, io.BytesIO(value))
        slug = name.split('.')[0]
        assert install(path) == {'installed': slug}
        assert (data / 'sounds' / slug / 'index.theme').is_file()
    assert prefs.read_bytes() == original


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-sound-import-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS sound package import, aliases, single and multi-theme, changed input, concurrent installs and conflicts')
