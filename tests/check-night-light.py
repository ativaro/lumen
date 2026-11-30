#!/usr/bin/env python3
"""Check KConfig policy and stale writes without connecting to a desktop session."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(binary, root):
    config, system, runtime = [root / name for name in ('config', 'etc', 'runtime')]
    for folder in (config, system, runtime):
        folder.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(system),
               XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
               XDG_CACHE_HOME=str(root / 'cache'), XDG_RUNTIME_DIR=str(runtime), QT_QPA_PLATFORM='offscreen',
               DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable', DBUS_SYSTEM_BUS_ADDRESS='unix:path=/unavailable')
    def platform(op='night-state', **kwargs):
        return json.loads(subprocess.check_output([binary], input=json.dumps(dict(op=op, **kwargs)).encode(),
                                                 env=env, timeout=8))
    user = config / 'kwinrc'
    user.write_text('[MouseBindings]\nCommandActiveTitlebar2=Lower\n[NightColor]\nUnrelated=keep\n')
    before = platform()['state']
    assert before['mode'] == before['modes']['DarkLight'] and not before['active']
    def save(stamp, **changes):
        return platform('night-apply', stamp=stamp, changes=changes)
    original = user.read_bytes()
    for changes in ({'active': 'true'}, {'nightTemperature': 999}, {'dayTemperature': 6501}, {'other': 1},
                    {'mode': 999}, {'dayTemperature': False}, {'nightTemperature': 5500.5}):
        assert save(before['stamp'], **changes) == {'error': 'invalid'} and user.read_bytes() == original
    result = save(before['stamp'], active=True, mode=before['modes']['Constant'],
                  nightTemperature=3850, dayTemperature=6200)['state']
    assert result['active'] and result['nightTemperature'] == 3850
    assert result == platform()['state']
    assert save(before['stamp'], active=False) == {'error': 'changed'}
    assert 'Unrelated=keep' in user.read_text() and 'CommandActiveTitlebar2=Lower' in user.read_text()

    (system / 'kwinrc').write_text('[NightColor]\nNightTemperature[$i]=4000\n')
    locked = platform()['state']
    assert locked['nightTemperature'] == 4000 and locked['locked']['nightTemperature']
    original = user.read_bytes()
    assert save(locked['stamp'], active=False, nightTemperature=4300) == {'error': 'locked'}
    assert user.read_bytes() == original
    assert not save(locked['stamp'], active=False)['state']['active']


if __name__ == '__main__':
    with TemporaryDirectory(prefix='lumen-night-light-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS night light settings, native mode encoding, independent system locks, stale writes and preservation')
