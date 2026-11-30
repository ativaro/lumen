"""Exercise local palette imports and variants against an isolated XDG profile."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

helper = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    runtime = root / 'runtime'
    runtime.mkdir(mode=0o700)
    data = root / 'data'
    target = data / 'color-schemes'
    config = root / 'config'
    system = root / 'system'
    library = system / 'color-schemes'
    library.mkdir(parents=True)
    fixture = library / 'Original.colors'
    fixture.write_text('[General]\nName=Original\nName[de]=Original DE\n[Colors:Window]\nBackgroundNormal=11,22,33\nForegroundNormal=255,255,255\n[Colors:Selection]\nBackgroundNormal=77,78,79\nForegroundNormal=0,0,0\n[Colors:Header][Inactive]\nBackgroundNormal=42,43,44\n')
    env = {**os.environ, 'HOME': tmp, 'XDG_DATA_HOME': str(data), 'XDG_DATA_DIRS': str(system),
           'XDG_CONFIG_HOME': str(config), 'XDG_CONFIG_DIRS': str(root / 'policies'),
           'XDG_RUNTIME_DIR': str(runtime), 'QT_QPA_PLATFORM': 'offscreen',
           'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + str(root / 'no-bus')}
    def call(op, request):
        return json.loads(subprocess.check_output([helper, op], input=json.dumps(request),
                                                  env=env, text=True, timeout=5))
    def add(path):
        return call('--scheme-import', {'path': str(path)})
    def read_color(path, group, key):
        return subprocess.check_output(['kreadconfig6', '--file', path, '--group', group, '--key', key],
                                       env=env, text=True).strip()
    source = root / 'Summer.colors'
    source.write_bytes(fixture.read_bytes().replace(b'Original', b'Summer'))
    assert add(source) == {'scheme': 'Summer'}
    assert add(source) == {'error': 'exists'}
    assert add(fixture) == {'error': 'exists'}
    state = call('--list', {})
    original = next(s for s in state['schemes'] if s['id'] == 'Summer')
    base = {'scheme': original['id'], 'file': original['file']}
    assert call('--scheme-palette', base)['palette']['window'] == '#0b1621'
    new = dict(base, name='Mondlicht', colors={'window': '#112233', 'selection': '#456789'})
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as workers:
        responses = list(workers.map(lambda _: call('--scheme-variant', new), range(4)))
    assert responses.count({'scheme': 'Mondlicht'}) == 1 and responses.count({'error': 'exists'}) == 3
    saved = target / 'Mondlicht.colors'
    assert read_color(saved, 'Colors:Window', 'BackgroundNormal') == '17,34,51'
    assert read_color(saved, 'Colors:Selection', 'BackgroundNormal') == '69,103,137'
    assert read_color(saved, 'General', 'Name') == 'Mondlicht'
    assert '[Colors:Header][Inactive]' in saved.read_text() and 'Name[de]' not in saved.read_text()
    assert not list(target.glob('*.tmp')) and not (config / 'kdeglobals').exists()
    assert call('--scheme-variant', dict(new, file='stale')) == {'error': 'changed'}
    for bad in ('../Escape', ' A', 'A\nB', '--flag', 'a=b'):
        assert call('--scheme-variant', dict(new, name=bad)) == {'error': 'name'}
    for content in (b'', b'[General]\nName=Only a name', b'\xff', b'x' * 1048577,
                    source.read_bytes() + b'[Outside]\nSetting=1',
                    source.read_bytes() + b'[Colors:Window]\nBackgroundNormal[$i]=11,22,33'):
        broken = root / 'Broken.colors'
        broken.write_bytes(content)
        assert add(broken) == {'error': 'format'}
    fifo = root / 'Pipe.colors'
    os.mkfifo(fifo)
    assert add(fifo) == {'error': 'format'}
    assert sorted(p.name for p in target.iterdir()) == ['Mondlicht.colors', 'Summer.colors']
    assert read_color(fixture, 'Colors:Window', 'BackgroundNormal') == '11,22,33'

    destination = root / 'Share.colors'
    share = dict(base, path=str(destination))
    assert call('--scheme-export', share) == {'exported': 'Summer'}
    assert destination.read_bytes() == (target / 'Summer.colors').read_bytes()
    destination.write_bytes(b'previous file')
    confirmation = call('--scheme-export', share)['overwrite']
    assert destination.read_bytes() == b'previous file'
    destination.write_bytes(b'changed since selection')
    assert call('--scheme-export', dict(share, overwrite=confirmation)) == {'error': 'destination-changed'}
    confirmation = call('--scheme-export', share)['overwrite']
    assert call('--scheme-export', dict(share, overwrite=confirmation)) == {'exported': 'Summer'}
    assert destination.read_bytes() == (target / 'Summer.colors').read_bytes()
    for path in (saved, fixture):
        assert call('--scheme-export', dict(share, path=str(path))) == {'error': 'library-path'}

    def row(id):
        return next(s for s in call('--list', {})['schemes'] if s['id'] == id)
    def editor_request(id, **extra):
        info = row(id)
        return {'scheme': id, 'name': id, 'file': info['file'], 'removal': info['removal'], **extra}

    fields = {'Colors:Button': {'ForegroundLink': '55,66,77,128'}, 'ColorEffects:Disabled': {'ContrastAmount': '0.5'}}
    proposal = editor_request('Original', changes=fields)
    assert call('--scheme-edit', proposal) == {'error': 'protected'}
    assert call('--scheme-details', proposal)['entries']['Colors:Header][Inactive']['BackgroundNormal'] == '42,43,44'
    sample = call('--scheme-edit-preview', dict(proposal, set='Button', state='active'))
    assert sample['colors']['ForegroundLink'] == '#8037424d'
    assert not list(runtime.glob('lumen-preview-*'))
    assert call('--scheme-edit-preview', dict(proposal, set='Button', state='unknown')) == {'error':'invalid'}
    assert call('--scheme-edit', dict(proposal, name='Detail Copy')) == {'scheme': 'Detail Copy'}
    copy = target / 'Detail Copy.colors'
    assert 'Name[de]' not in copy.read_text() and read_color(copy, 'KDE', 'contrast') == ''
    copy.write_bytes(copy.read_bytes() + b'; retained note\n[WM]\nVendorOption=example\n')
    before = copy.read_bytes()
    update = editor_request('Detail Copy', changes={'Colors:Button': {'ForegroundLink': '1,2,3'}})
    assert call('--scheme-edit', dict(update, removal='old')) == {'error': 'changed'}
    assert call('--scheme-edit', update) == {'scheme': 'Detail Copy'}
    assert copy.read_bytes() == before.replace(b'55,66,77,128', b'1,2,3')
    assert call('--scheme-edit', update) == {'error': 'changed'}
    reset = editor_request('Detail Copy', changes={'Colors:Button': {'ForegroundLink': None}})
    assert call('--scheme-edit', reset) == {'scheme': 'Detail Copy'}
    assert 'ForegroundLink' not in copy.read_text() and read_color(copy,'WM','VendorOption') == 'example'
    assert b'Name=Original\nName[de]=Original DE' in fixture.read_bytes() and not (config / 'kdeglobals').exists()
    print('PASS detailed editor, typed RGBA, real role sample, protected templates, stale requests, reset and metadata')

    command = {'scheme': 'Mondlicht', 'file': row('Mondlicht')['file'], 'removal': row('Mondlicht')['removal']}
    assert command['removal'] and row('Original')['removal'] is None
    defaults = data / 'plasma/look-and-feel/qa/contents/defaults'
    defaults.parent.mkdir(parents=True)
    defaults.write_text('[kdeglobals][General]\nColorScheme=Mondlicht\n')
    assert call('--scheme-remove', command) == {'error': 'protected'} and row('Mondlicht')['removal'] is None
    defaults.unlink()
    config.mkdir(exist_ok=True)
    active_config = config / 'kdeglobals'
    active_config.write_text('[General]\nColorScheme=Mondlicht\n')
    assert call('--scheme-remove', command) == {'error': 'protected'}
    active_config.unlink()
    duplicate = library / saved.name
    duplicate.write_bytes(saved.read_bytes())
    assert call('--scheme-remove', command) == {'error': 'protected'}
    duplicate.unlink()
    link = target / 'Alias.colors'
    link.symlink_to(saved)
    assert call('--scheme-remove', command) == {'error': 'protected'}
    link.unlink()
    saved.touch()
    assert call('--scheme-remove', command) == {'error': 'changed'}
    command['removal'] = row('Mondlicht')['removal']
    expected = saved.read_bytes()
    assert call('--scheme-remove', command) == {'removed': 'Mondlicht'}
    assert not saved.exists() and (data / 'Trash/files/Mondlicht.colors').read_bytes() == expected
    print('PASS exact export, confirmed replacement, stale edits, protected palettes, references and trash')

print('PASS import, private variants, palette readback, concurrent collisions, invalid files and original preserved')
