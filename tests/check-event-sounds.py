#!/usr/bin/env python3
"""Check per-event sound edits with synthetic definitions and real cascading KConfig files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import wave


def check(helper, root):
    data, config, policy = (root / name for name in ('data', 'config', 'policy'))
    definitions = data / 'knotifications6'
    definitions.mkdir(parents=True)
    config.mkdir()
    policy.mkdir()
    # Keep the system MIME database available without discovering real notification definitions.
    shared = root / 'shared'
    shared.mkdir()
    (shared / 'mime').symlink_to('/usr/share/mime', target_is_directory=True)
    env = dict(os.environ, HOME=str(root), XDG_DATA_HOME=str(data), XDG_DATA_DIRS=str(root / 'shared'),
               XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy), DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable')
    service = 'lumen-qa'
    definitions.joinpath(service + '.notifyrc').write_text(
        '[Global]\nName=QA\nDesktopEntry=qa.desktop\n[Event/ready]\nName=Ready\nAction=Popup|Sound\nSound=dialog-information\n'
        '[Event/empty]\nName=Empty\nAction=None\n[Event/locked]\nAction=Sound\nSound[$i]=dialog-warning\n')
    override = config / (service + '.notifyrc')
    second = data / 'knotifications5'
    second.mkdir()
    (second/(service + '.notifyrc')).write_text('[Event/other]\nName=Older version\n')
    (second/'legacy.notifyrc').write_text('[Global]\nName=Older app\n[Event/done]\nAction=Popup\n')
    custom = root / 'Mein Ton $1.wav'
    with wave.open(str(custom), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\0\0' * 2048)

    def call(*args):
        return json.loads(subprocess.check_output([helper, *args], env=env, timeout=6))
    def read(id='ready'):
        row = next(s for s in call('--events')['services'] if s['id']==service)
        return next(e for e in row['events'] if e['id']==id)
    def change(row, enabled, sound=None):
        return call('--set-event', service, row['id'], row['token'], str(int(enabled)), row['sound'] if sound is None else str(sound))
    def reset(row):
        return call('--reset-event', service, row['id'], row['token'])

    listing = call('--events')
    assert set(s['id'] for s in listing['services']) == {service, 'legacy'}
    row = read()
    assert row['enabled'] and not row['canReset'] and not override.exists()
    assert change(row, False)['saved'] and not read()['enabled']
    assert 'Action=Popup' in override.read_text()
    assert change(row, True)['error'] == 'changed'
    assert reset(read())['saved'] and not read()['canReset'] and read()['enabled']
    raw = '[Other]\na=keep\n[Event/ready]\nAction=Sound|Taskbar\nSound=dialog-warning\n'
    override.write_text(raw)
    assert change(read(), True, root/'missing.wav')['error'] == 'missing' and override.read_text() == raw
    assert change(read(), True, definitions/(service+'.notifyrc'))['error'] == 'missing'
    assert change(read(), False, custom)['saved'] and 'Action=Taskbar' in override.read_text()
    assert read()['sound'] == str(custom) and not read()['enabled']
    assert reset(read())['saved'] and not read()['canReset']
    assert read()['sound']=='dialog-information' and 'Action=Taskbar|Sound' in override.read_text() and 'a=keep' in override.read_text()
    inherited = policy/(service+'.notifyrc')
    inherited.write_text('[Event/ready]\nAction=Popup\nSound=completion-success\n')
    assert reset(read())['saved'] and read()['sound']=='completion-success' and not read()['enabled']
    empty=read('empty')
    assert change(empty, True)['error']=='missing'
    assert change(empty, True, custom)['saved'] and read('empty')['enabled']
    assert reset(read('empty'))['saved'] and not read('empty')['enabled'] and read('empty')['sound']==''
    assert read('locked')['soundLocked'] and change(read('locked'), False, custom)['error']=='locked'
    inherited.write_text('[Event/ready]\nAction[$i]=Popup\n')
    assert read()['actionLocked'] and change(read(),True)['error']=='locked'
    assert call('--set-event','../other','ready','old','1',str(custom))['error']=='changed'
    assert listing['soundsEnabled']
    (config/'kdeglobals').write_text('[Sounds]\nEnable=false\n')
    assert call('--events')['soundsEnabled'] is False


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-event-tones-') as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
    print('PASS events, layers, mute, custom file, reset, independent actions, stale state, locks and global mute')
