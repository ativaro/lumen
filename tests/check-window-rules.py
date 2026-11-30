#!/usr/bin/env python3
"""Exercise the installed rule helper and KConfig policy against isolated user and system profiles."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check(helper, root):
    config, policy, runtime = [root / folder for folder in ('config', 'policy', 'runtime')]
    for path in (config, policy, runtime):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(policy),
               XDG_DATA_HOME=str(root / 'data'), XDG_RUNTIME_DIR=str(runtime),
               DBUS_SESSION_BUS_ADDRESS='unix:path=/unavailable', QT_QPA_PLATFORM='offscreen')
    book = config / 'kwinrulesrc'

    def run(action, req=None):
        return json.loads(subprocess.check_output([helper, action], env=env, input=json.dumps(req).encode(), timeout=8))

    def view():
        return run('--window-rules')

    def save(state, op, row=None, rule=None):
        return run('--set-window-rule', {'stamp': state['stamp'], 'op': op, 'id': row, 'rule': rule})

    custom = '[old]\nDescription=By title\nwmclassmatch=3\nwmclass=App.*\ntitle=Invoices\ntitlematch=1\n'
    book.write_text('[General]\ncount=1\nrules=old\ncustomSetting=keep\n\n' + custom)
    before = view()
    assert [r['id'] for r in before['rows']] == ['old'] and before['rows'][0]['rule'] is None
    assert save(before, 'remove', 'old')['error'] == 'advanced'
    rule = dict(name='Editor', app='My.Editor', maximize='initially-on', above='always-on', enabled=True, all_types=False)
    assert save(before, 'add', rule=dict(rule, app=''))['error'] == 'invalid'
    assert save(before, 'add', rule=dict(rule, above='ignore', maximize='ignore'))['error'] == 'invalid'
    saved = save(before, 'add', rule=rule)
    assert saved['notified'] is False
    key = saved['id']
    assert [r['id'] for r in saved['rows']] == ['old', key] and saved['rows'][1]['rule'] == rule
    assert save(before, 'add', rule=rule)['error'] == 'changed'
    assert 'title=Invoices' in book.read_text() and 'customSetting=keep' in book.read_text()
    moved = save(saved, 'earlier', key)
    assert [r['id'] for r in moved['rows']] == [key, 'old']
    assert save(moved, 'earlier', key)['error'] == 'changed'
    assert save(moved, 'later', key)['rows'][0]['id'] == 'old'
    old = view()
    book.write_text(book.read_text().replace('title=Invoices', 'title=Receipts'))
    assert save(old, 'update', key, dict(rule, enabled=False))['error'] == 'changed'
    changed = save(view(), 'update', key, dict(rule, enabled=False, above='initially-off'))
    assert changed['rows'][1]['rule']['above'] == 'initially-off' and not changed['rows'][1]['enabled']
    # Another editor may extend a formerly simple rule: never overwrite or delete the new condition.
    text = book.read_text()
    book.write_text(text.replace(f'[{key}]', f'[{key}]\ntitlematch=3\ntitle=Important'))
    assert save(changed, 'remove', key)['error'] == 'changed'
    assert save(view(), 'remove', key)['error'] == 'advanced'
    book.write_text(text)
    removed = save(view(), 'remove', key)
    assert [r['id'] for r in removed['rows']] == ['old'] and key not in book.read_text()
    # A common existing KWin rule omits types, which means it covers dialogs as well.
    book.write_text(book.read_text() + '\n[standard]\nwmclass=Editor\nwmclassmatch=1\nabove=true\naboverule=3\n')
    state = view()
    existing = next(row for row in state['rows'] if row['id'] == 'standard')['rule']
    assert existing['all_types']
    save(state, 'update', 'standard', dict(existing, name='Keep all window types'))
    assert run('--window-rules')['rows'][0]['rule']['all_types']
    assert 'types=' not in book.read_text().split('[standard]')[1].split('[')[0]
    save(view(), 'remove', 'standard')
    # Size-only rules and title filters round-trip through KWin's own config format.
    dim = dict(mode='initial', width=730, height=460)
    exact = dict(mode='exact', text='Plan Δ')
    sized = dict(rule, maximize='ignore', above='ignore', dimensions=dim, title_filter=exact)
    state = save(view(), 'add', rule=sized)
    sized_key = state['id']
    def selected(state):
        return next(r['rule'] for r in state['rows'] if r['id'] == sized_key)
    assert selected(state) == sized
    assert 'size=730,460' in book.read_text() and 'titlematch=1' in book.read_text()
    legacy = dict(rule, name='Legacy rename')
    state = save(state, 'update', sized_key, legacy)
    assert selected(state) == dict(legacy, dimensions=dim, title_filter=exact)
    fixed = dict(legacy, title_filter=dict(mode='contains', text='Δ'), dimensions=dict(dim, mode='fixed'))
    state = save(state, 'update', sized_key, fixed)
    assert selected(state) == fixed and 'sizerule=2' in book.read_text()
    # Remembered dimensions and regex matches have additional compositor semantics.
    # The simpler editor must leave these rules to the advanced editor.
    supported = book.read_text()
    for before_field, after_field in [('sizerule=2', 'sizerule=4'), ('size=730,460', 'size=0,460'),
                                      ('titlematch=2', 'titlematch=3')]:
        book.write_text(supported.replace(before_field, after_field))
        external = view()
        assert selected(external) is None
        assert save(external, 'remove', sized_key)['error'] == 'advanced'
        assert after_field in book.read_text()
    book.write_text(supported)
    for invalid in (dict(fixed, dimensions=dict(dim, height=0)),
                    dict(fixed, dimensions=dict(dim, width=32768)),
                    dict(fixed, title_filter=dict(exact, text=''))):
        assert save(state, 'update', sized_key, invalid)['error'] == 'invalid'
    state = save(state, 'update', sized_key, dict(legacy, dimensions=None, title_filter=None))
    assert selected(state) == legacy
    save(state, 'remove', sized_key)
    # System-provided rules and policy on rule order must survive normal editing.
    (policy / 'kwinrulesrc').write_text('[central]\nDescription=Central\nwmclass=Editor\nwmclassmatch=1\ntypes=1\nabove=true\naboverule=2\n')
    shared = view()
    central = next(r for r in shared['rows'] if r['id'] == 'central')
    assert central['locked'] and central['rule']
    assert save(shared, 'remove', 'central')['error'] == 'locked'
    central_index = shared['rows'].index(central)
    neighbor = shared['rows'][1 - central_index]['id']
    assert save(shared, 'earlier' if central_index == 0 else 'later', neighbor)['error'] == 'locked'
    (policy / 'kwinrulesrc').write_text('[General][$i]\nOrder=old\n')
    locked = view()
    assert locked['locked'] and save(locked, 'add', rule=rule)['error'] == 'locked'
    print('PASS title filters, initial and fixed size, size-only rules, legacy client edits and explicit clearing')
    print('PASS legacy rule list, append order, scoped updates, stale writes, advanced rules, system policy and removal')

    # The Lumen placement store is separate from the ordered compositor rulebook.
    env['XDG_DATA_DIRS'] = str(root / 'empty-data')
    placement = config / 'kwinrc'
    assert run('--window-placements')['status'] == 'missing'
    assert not placement.exists()
    plugin = Path(env['XDG_DATA_HOME']) / 'kwin/scripts/lumen-window-placement'
    code = plugin / 'contents/code'
    code.mkdir(parents=True)
    (code / 'main.js').write_text('')
    (plugin / 'metadata.json').write_text(json.dumps({
        'KPackageStructure': 'KWin/Script', 'X-Plasma-API': 'javascript',
        'KPlugin': {'Id': 'lumen-window-placement', 'Name': 'Placement', 'EnabledByDefault': True},
    }))
    disconnected = run('--window-placements')
    assert disconnected['status'] == 'unavailable' and disconnected['active'] is False
    assert not placement.exists()
    output = {'name': 'DP-1', 'manufacturer': '', 'model': '', 'serial': ''}
    row = {'app': 'example.Editor', 'output': output}
    placement.write_text('[Script-lumen-window-placement]\nPlacements=' + json.dumps([row]) + '\n')
    (policy / 'kwinrc').write_text('[Plugins]\nlumen-window-placementEnabled[$i]=false\n')
    disabled = run('--window-placements')
    assert disabled['status'] == 'disabled' and disabled['rows'] == [row]
    before = placement.read_bytes()
    request = dict(app=row['app'], output=None, stamp=disabled['stamp'])
    assert 'error' in run('--set-window-placement', request) and placement.read_bytes() == before
    (policy / 'kwinrc').write_text('[Script-lumen-window-placement][$i]\nPlacements=[]\n')
    protected = run('--window-placements')
    assert protected['locked'] and run('--set-window-placement', dict(request, stamp=protected['stamp']))['error'] == 'locked'
    (policy / 'kwinrc').unlink()
    placement.write_text('[Script-lumen-window-placement]\nPlacements={broken\n')
    assert run('--window-placements')['locked'] and '{broken' in placement.read_text()
    print('PASS placement discovery, explicit disablement, offline and immutable policies, damaged store preservation')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lumen-rule-test-') as folder:
        check(Path(sys.argv[1]).resolve(strict=True), Path(folder))
