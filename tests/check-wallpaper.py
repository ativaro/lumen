"""Exercise the installed helper against a private, two-output Plasma session."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit


def check(helper):
    profile = Path(os.environ.get('QA','/profile'))
    assert Path.home() == profile/'home'
    if profile == Path('/profile'):
        assert Path('/wallpaper-helper').is_file() and os.environ['WAYLAND_DISPLAY']=='wayland-test'
    else:
        assert os.environ['WAYLAND_DISPLAY']=='notice-qa' and os.environ['DBUS_SESSION_BUS_ADDRESS']==os.environ['DBUS_SYSTEM_BUS_ADDRESS']
    assert not os.environ['DBUS_SESSION_BUS_ADDRESS'].startswith('unix:path=/run/user/')
    def invoke(*args):
        return json.loads(subprocess.check_output([helper, *args], timeout=7))
    def plasma(row):
        raw = subprocess.check_output(['busctl','--user','--json=short','call','org.kde.plasmashell',
                                      '/PlasmaShell','org.kde.PlasmaShell','wallpaper','u',str(row['screen'])])
        fields = json.loads(raw)['data'][0]
        return {k:fields.get(k, {}).get('data') for k in ('wallpaperPlugin','Image','FillMode')}
    base = invoke('--list')
    first, second = sorted(base['screens'],key=lambda row:row['screen'])
    kept = plasma(first)
    with TemporaryDirectory(dir=profile) as scratch:
        photo = Path(scratch)/'Eigene #1 (Grün) 25% "Sommer".png'
        shutil.copy(next((Path(__file__).resolve().parents[1]/'desktop/wallpapers/LumenNacht/contents/images').glob('*.png')), photo)
        def apply(owner, row, path):
            return invoke('--set',owner,json.dumps(row),str(path))
        assert apply(':0.0',second,photo)=={'error':'changed'}
        assert apply(base['owner'],second,photo.with_suffix('.txt'))=={'error':'file'}
        assert apply(base['owner'],dict(second,id=0),photo)=={'error':'changed'}
        result = apply(base['owner'],second,photo)
        assert 'screens' in result, result
        modified = next(r for r in result['screens'] if r['id']==second['id'])
        assert unquote(urlsplit(modified['image']).path)==str(photo)
        for _ in range(30):
            native=plasma(second)
            if unquote(urlsplit(native['Image'] or '').path)==str(photo): break
            time.sleep(.1)
        assert native['wallpaperPlugin']=='org.kde.image' and unquote(urlsplit(native['Image']).path)==str(photo),native
        assert apply(base['owner'],second,photo)=={'error':'changed'}
        assert kept==plasma(first)
        assert first in invoke('--list')['screens']
        code = 'desktopById('+str(second['id'])+').locked = '
        def lock(value):
            subprocess.run(['qdbus6','org.kde.plasmashell','/PlasmaShell','org.kde.PlasmaShell.evaluateScript',code+value],check=True,capture_output=True)
        lock('true')
        try:
            protected = next(r for r in invoke('--list')['screens'] if r['id']==second['id'])
            assert protected['readOnly'] and apply(base['owner'],protected,photo)=={'error':'locked'}
        finally:
            lock('false')
        print('PASS real Plasma: only the chosen monitor changed, native wallpaper readback matched the file, stale desktop and stale shell rejected.')


if __name__=='__main__':
    check(sys.argv[1])
