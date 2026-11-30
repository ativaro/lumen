"""Exercise local freedesktop theme packages and their lifecycle using an isolated XDG profile."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from PIL import Image


def package(path, variants=('dusk', 'dawn'), color='#9e284a', artwork=None):
    with tarfile.open(path, 'w:gz') as archive:
        def write(name, data=b'', link=None):
            member = tarfile.TarInfo(name)
            if link:
                member.type, member.linkname = tarfile.SYMTYPE, link
                archive.addfile(member)
            else:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        image = io.BytesIO()
        Image.new('RGB', (48, 48), color).save(image, format='PNG')
        for variant in variants:
            prefix = f'palette/{variant}/'
            write(prefix+'index.theme', ('[Icon Theme]\nName=Palette '+variant.title()+'\nInherits=breeze\n'
                  'Directories=48/places\nScaledDirectories=96/places\n[48/places]\nSize=48\n'
                  'Context=Places\n[96/places]\nSize=48\nScale=2\nContext=Places\n').encode())
            write(prefix+'48/places/folder.png', image.getvalue() if artwork is None else artwork)
            write(prefix+'48/places/folder-alias.png', link='folder.png')
            write(prefix+'96', link='48')
            write(prefix+'unused.txt', b'extra packaging note')
        write('palette/LICENSE', b'Synthetic fixture artwork.\n')


def check(helper, root):
    def call(op, **data):
        return json.loads(subprocess.check_output([helper,'--'+op], input=json.dumps(data).encode(), timeout=58))
    def themes():
        return {v['id']:v for v in call('list')['themes']}
    def apply(id):
        return call('apply', before=call('list')['state'], stamp=call('preview',theme=id)['stamp'], theme=id)
    icons = root/'data/icons'
    archive = root/'palettes.tar.gz'
    package(archive)
    req = {'path':str(archive)}
    choice = call('install', **req)
    assert {r['id'] for r in choice['choices']} == {'dusk','dawn'} and not (icons/'dusk').exists()
    package(archive, color='#ab3249')
    assert call('install', **req, choice='dusk', digest=choice['digest']) == {'error':'changed'}
    choose = dict(req, choice='dusk', digest=call('install', **req)['digest'])
    assert call('install', **choose) == {'installed':'dusk'}
    assert call('install', **choose) == {'error':'exists'}
    dest = icons/'dusk'
    assert (dest/'LICENSE').is_file() and not (dest/'unused.txt').exists() and not (icons/'dawn').exists()
    raster=dest/'48/places/folder.png'
    assert raster.samefile(dest/'96/places/folder-alias.png')
    state=call('list')['state']
    preview=call('preview',theme='dusk')
    assert Image.open(io.BytesIO(base64.b64decode(preview['images'][0]))).convert('RGB').getpixel((24,24))==(171,50,73)
    assert call('list')['state']==state and state['theme']!='dusk'
    token=themes()['dusk']['removal'];assert token
    assert apply('dusk')['state']['theme']=='dusk'
    assert call('remove', theme='dusk',token=token)=={'error':'protected'}
    apply(state['theme'])
    hidden=icons/'hidden-dependent';hidden.mkdir()
    (hidden/'index.theme').write_text('[Icon Theme]\nHidden=true\nName=Dependent\nInherits=dusk\n')
    assert call('remove',theme='dusk',token=token)=={'error':'protected'}
    (hidden/'index.theme').unlink();hidden.rmdir()
    (dest/'cursors').mkdir()
    assert themes()['dusk']['removal'] is None
    (dest/'cursors').rmdir()
    assert call('remove',theme='dusk',token=token)=={'error':'changed'}
    assert call('remove',theme='dusk',token=themes()['dusk']['removal'])=={'removed':'dusk'}
    assert not dest.exists() and (root/'data/Trash/files/dusk/index.theme').is_file()
    package(archive,variants=('solo',))
    assert call('install',**req)=={'installed':'solo'}
    package(archive,variants=('incomplete',),artwork=b'Placeholder for missing artwork')
    assert call('install',**req)=={'error':'invalid-package'} and not (icons/'incomplete').exists()
    with tarfile.open(archive,'w:gz') as z:
        data=b'No theme supplied';i=tarfile.TarInfo('note.txt');i.size=len(data);z.addfile(i,io.BytesIO(data))
    assert call('install',**req)=={'error':'invalid-package'}
    assert not any((root/'data').glob('.lumen-style-*'))
    print('PASS icon package choices, digest, alias and scaled directory, credits, rendered RGB, collisions, active and inherited protections, stale removal, trash and single theme')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-icon-library-') as tmp:
        p=Path(tmp); (p/'runtime').mkdir(mode=0o700)
        os.environ.update(HOME=tmp, XDG_CONFIG_HOME=str(p/'config'), XDG_CONFIG_DIRS=str(p/'site'),
                          XDG_CACHE_HOME=str(p/'cache'), XDG_RUNTIME_DIR=str(p/'runtime'), XDG_DATA_HOME=str(p/'data'),
                          DBUS_SESSION_BUS_ADDRESS='unix:path='+str(p/'absent'), QT_QPA_PLATFORM='offscreen')
        check(Path(sys.argv[1]).resolve(),p)
