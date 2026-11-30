#!/usr/bin/env python3
"""Check KWin's live libinput settings inside a disposable guest with QA devices."""
import argparse
import json
from pathlib import Path
import subprocess

import dbus

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('helper', type=Path)
args = parser.parse_args()
if (Path('/etc/hostname').read_text().strip() != 'lumen-qa'
        or subprocess.run(['systemd-detect-virt', '--vm', '--quiet']).returncode):
    parser.error('Requires the disposable Lumen input VM')
bus = dbus.SessionBus()
service = 'org.kde.KWin'
iface = 'org.kde.KWin.InputDevice'
root = '/org/kde/KWin/InputDevice/'
def run(*flags, payload=None):
    return json.loads(subprocess.check_output([args.helper, *flags], input=json.dumps(payload), text=True))
def properties(row):
    return dbus.Interface(bus.get_object(service, root+row['id']), 'org.freedesktop.DBus.Properties')
def request(row, prop, old, new, **overrides):
    data = dict(owner=data_set['owner'], id=row['id'], identity=row['identity'],
                property=prop, before=old, value=new)
    return run('--set', payload={**data, **overrides})
data_set = run('--list')
rows = data_set['devices']
mouse, = (r for r in rows if r['name'] == 'QEMU Virtio Mouse' and not r['touchpad'])
pad, = (r for r in rows if r['name'] == 'Lumen QA Touchpad' and r['touchpad'])
assert 'tapToClick' not in mouse['values']
assert {'scrollMethod', 'clickMethod', 'tapToClick', 'lmrTapButtonMap', 'tapAndDrag'} <= pad['values'].keys()
assert 'accelerationProfile' in mouse['values']
methods = {
    'accelerationProfile': ('pointerAccelerationProfileFlat', 'pointerAccelerationProfileAdaptive'),
    'scrollMethod': ('scrollTwoFinger', 'scrollEdge'),
    'clickMethod': ('clickMethodAreas', 'clickMethodClickfinger'),
}

def current(props, prop):
    if prop in methods:
        modes = [k for k in methods[prop] if props.Get(iface, k)]
        assert len(modes) == 1, (prop, modes)
        return modes[0]
    return props.Get(iface, prop)

success = []
for row in (mouse, pad):
    props = properties(row)
    for prop, before in row['values'].items():
        if prop in methods:
            value = next(k for k in methods[prop] if k != before)
        elif prop == 'pointerAcceleration':
            value = -.45 if before == .45 else .45
        else:
            value = not before
        assert current(props, prop) == before
        try:
            assert request(row, prop, before, value) == {'ok': True}, (row['name'], prop)
            assert current(props, prop) == value
            assert request(row, prop, before, value) == {'error': 'changed'}
            success.append((row['name'], prop))
        finally:
            if current(props, prop) == value:
                assert request(row, prop, value, before) == {'ok': True}
        assert current(props, prop) == before
assert request(pad, 'clickMethod', pad['values']['clickMethod'], 'scrollEdge') == {'error':'invalid'}
assert request(mouse, 'scrollMethod', None, 'scrollEdge') == {'error':'unsupported'}
assert request(mouse,'tapToClick',False,True) == {'error':'unsupported'}
assert request(pad,'enabled',True,False) == {'error':'unsupported'}
assert request(pad,'naturalScroll',False,True, owner=':999.999') == {'error':'changed'}
assert request(pad,'naturalScroll',False,True, identity='outdated') == {'error':'changed'}
assert request(pad,'pointerAcceleration',pad['values']['pointerAcceleration'],10) == {'error':'invalid'}
assert request(pad,'naturalScroll',pad['values']['naturalScroll'],1) == {'error':'invalid'}
assert request(pad,'naturalScroll',False,True, id='../') == {'error':'invalid'}
assert bus.request_name('org.lumen.PointerSettingsWrite',dbus.bus.NAME_FLAG_DO_NOT_QUEUE)==dbus.bus.REQUEST_NAME_REPLY_PRIMARY_OWNER
try:
    assert request(mouse,'naturalScroll',False,True)=={'error':'busy'}
finally:
    bus.release_name('org.lumen.PointerSettingsWrite')
assert run('--list') == data_set
print(json.dumps({'appliedAndRestored':success, 'staleValueRejected': True,
                  'otherDevicesUnchanged': True,'uncheckedPropertiesRejected': True,'lockHonored':True}))
