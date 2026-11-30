"""Check the real desktop schedule model with private config and no live desktop bus."""
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(binary, root):
    config, system, runtime = (root / name for name in ('config', 'system', 'runtime'))
    for path in (config, system, runtime):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(system),
               XDG_RUNTIME_DIR=str(runtime), QT_QPA_PLATFORM='offscreen',
               DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable', DBUS_SYSTEM_BUS_ADDRESS='unix:path=/unavailable')

    def run(op, data=None):
        return json.loads(subprocess.check_output([binary, op], env=env, timeout=10,
                          input=None if data is None else json.dumps(data).encode()))

    def write(state, **changes):
        return run('--day-night-apply', {'stamp': state['stamp'], 'changes': changes})

    user = config / 'knighttimerc'
    user.write_text('[Other]\nExample=keep\n')
    start = run('--day-night')['state']
    assert start['source'] == 'Location' and start['sunsetStart'] == '18:00:00'
    original = user.read_bytes()
    for changes in ({'unknown': True}, {'source': 1}, {'automaticLocation': 1}, {'manualLongitude': 181},
                    {'manualLatitude': -91}, {'transitionDuration': 35}, {'sunriseStart': '24:00:00'}):
        assert write(start, **changes) == {'error': 'invalid'} and user.read_bytes() == original
    assert write(start, source='Times', sunriseStart='17:35:00') == {'error': 'overlap'}
    assert user.read_bytes() == original
    fixed = write(start, source='Times', sunriseStart='07:14:25', sunsetStart='20:45:30', transitionDuration=645)['state']
    assert fixed == run('--day-night')['state'] and fixed['transitionDuration'] == 645
    assert fixed['source'] == 'Times' and fixed['sunriseStart'] == '07:14:25'
    assert write(start, source='Times') == {'error': 'changed'}
    assert 'Example=keep' in user.read_text()
    solar = write(fixed, source='Location', automaticLocation=False, manualLatitude=47.34, manualLongitude=-1.67)['state']
    assert solar['manualLatitude'] == 47.34 and solar['sunsetStart'] == fixed['sunsetStart']
    (system / 'knighttimerc').write_text('[Location]\nAutomatic[$i]=false\n')
    locked = run('--day-night')['state']
    original = user.read_bytes()
    assert locked['locked']['automaticLocation']
    assert write(locked, manualLatitude=0, automaticLocation=True) == {'error': 'locked'} and user.read_bytes() == original
    assert write(locked, manualLongitude=0)['state']['manualLongitude'] == 0


if __name__ == '__main__':
    with TemporaryDirectory(prefix='lumen-day-night-') as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print('PASS fixed and solar schedules, validation, policy locks, simultaneous changes and unrelated settings')
