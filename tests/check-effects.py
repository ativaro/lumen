"""Exercise the installed effects catalogue and KConfig policy in a private profile."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check(binary, root):
    config, system, runtime, data = (root / name for name in ('config', 'system', 'runtime', 'data'))
    for path in (config, system, runtime, data):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(system),
               XDG_DATA_HOME=str(data), XDG_RUNTIME_DIR=str(runtime), QT_QPA_PLATFORM='offscreen',
               DBUS_SYSTEM_BUS_ADDRESS='unix:path=/unavailable', DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable')

    def call(**kwargs):
        return json.loads(subprocess.check_output([binary], env=env, timeout=7, input=json.dumps(kwargs).encode()))

    def current(name):
        return call(op='effects-state')['effects'][name]

    def save(row, choice):
        return call(op='effect-apply', id=row['id'], stamp=row['stamp'], choice=choice)

    # Two ordinary package entries give the test a real mutually-exclusive pair even on a stock installation.
    template = Path('/usr/share/kwin/effects/translucency')
    for name in ('lumen-test-one', 'lumen-test-two'):
        dest = data / 'kwin/effects' / name
        shutil.copytree(template, dest)
        meta = json.loads((dest/'metadata.json').read_text())
        meta['KPlugin'].update(Id=name, Name=name, EnabledByDefault=False)
        meta['X-KWin-Exclusive-Category'] = 'lumen-example-group'
        (dest/'metadata.json').write_text(json.dumps(meta))
    user = config / 'kwinrc'
    user.write_text('[Other]\nPreserve=true\n[Plugins]\nlumen-test-twoEnabled=true\n')
    system_file = system / 'kwinrc'
    system_file.write_text('[Plugins]\nmousemarkEnabled=true\nlumen-test-twoEnabled[$i]=true\n')
    before = user.read_bytes()
    first = current('lumen-test-one')
    assert save(first, 'on') == {'error':'locked'} and user.read_bytes() == before
    admin = current('mousemark')
    assert admin['choice'] == 'default' and admin['enabled'] == 1
    off = save(admin, 'off')['effects']['mousemark']
    assert off['choice'] == 'off' and off['enabled'] == 0
    reset = save(off, 'default')['effects']['mousemark']
    assert reset['enabled'] == 1 and reset['choice'] == 'default' and 'mousemarkEnabled' not in user.read_text()
    system_file.write_text('')
    assert save(first, 'on') == {'error':'changed'}
    changed = save(current('lumen-test-one'),'on')['effects']
    assert changed['lumen-test-two']['choice'] == 'off' and changed['lumen-test-one']['choice']=='on'
    assert changed['lumen-test-two']['enabled'] == 0
    assert 'Preserve=true' in user.read_text()
    print('PASS inherited default, policy locks, exclusive effects, stale changes and unrelated entries')


if __name__=='__main__':
    with TemporaryDirectory(prefix='lumen-effects-') as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
