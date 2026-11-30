"""Run the built trash helper against deleted fixtures in a private XDG profile."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import quote


def exercise(helper):
    from PySide6.QtCore import QCoreApplication, QFile
    app = QCoreApplication([])
    home = Path.home()
    folder = home / 'Plans #1'
    sub = folder / 'Grün' / 'Entwürfe'
    sub.mkdir(parents=True)
    item = sub / 'Teil %2F.txt'
    item.write_bytes(b'original')
    raw_name = os.fsencode(sub) + b'/name-\xff'
    with open(raw_name, 'wb') as raw_file:
        raw_file.write(b'preserved')
    (sub / 'Verweis').symlink_to(home, target_is_directory=True)
    assert QFile.moveToTrash(str(folder))
    index = list((Path(os.environ['XDG_DATA_HOME']) / 'Trash/info').glob('*.trashinfo'))
    assert len(index) == 1
    source_index = index[0].read_bytes()

    def run(*args, expected=0):
        reply = subprocess.run([helper, *args], capture_output=True, check=False, timeout=10)
        assert reply.returncode == expected, (args[0], reply.returncode, reply.stderr)
        return json.loads(reply.stdout) if reply.stdout else None

    root = next(row for row in run('list') if row['path'] == str(folder))
    uri = 'trash:/' + quote(root['id'], safe='')
    directory = uri + '/' + quote('Grün') + '/' + quote('Entwürfe')
    child = directory + '/' + quote(item.name, safe='')
    listing = run('children', directory)
    rows = {row['id']: row for row in listing['rows']}
    assert listing['omitted'] == 1
    assert rows[item.name]['path'] == str(item) and rows[item.name]['size'] == len(b'original')
    assert rows['Verweis']['kind'] == 'link'
    assert run('inspect', child, uri, 'trash:/')[0] == rows[item.name]
    run('children', directory + '/Verweis', expected=1)
    run('inspect', directory + '/missing', expected=1)
    for malformed in ('trash://elsewhere/0-test', 'trash:/0-..', 'trash:/0-test/a%2Fb', 'trash:/0-test/%ff'):
        run('children', malformed, expected=2)
    destination = home / 'Gerettet.txt'
    signature = rows[item.name]['identity']
    run('save-copy', child, 'changed', str(destination), expected=3)
    assert not destination.exists()
    run('save-copy', child, signature, str(destination))
    assert destination.read_bytes() == b'original'
    destination.write_bytes(b'keep this')
    run('save-copy', child, signature, str(destination), expected=4)
    assert destination.read_bytes() == b'keep this'
    assert index[0].read_bytes() == source_index
    assert not list(home.glob('.lumen-copy-*'))
    run('restore', root['id'], str(folder), root['deleted'])
    assert item.read_bytes() == b'original' and (sub / 'Verweis').is_symlink()
    with open(raw_name, 'rb') as raw_file:
        assert raw_file.read() == b'preserved'
    print('Passed deep original paths, exact metadata, missing items, contained navigation, copy, collision and restoration.')


if __name__ == '__main__':
    if len(sys.argv) == 2:
        helper = Path(sys.argv[1]).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix='lumen-trash-test-') as tmp:
            profile = Path(tmp)
            env = dict(os.environ, HOME=str(profile / 'home'), DBUS_SYSTEM_BUS_ADDRESS='unix:path=' + tmp + '/no-system-bus')
            for key, name in [('XDG_DATA_HOME','data'), ('XDG_CONFIG_HOME','config'), ('XDG_CACHE_HOME','cache'),
                              ('XDG_STATE_HOME','state'), ('XDG_RUNTIME_DIR','runtime')]:
                path = profile / name
                path.mkdir(mode=0o700)
                env[key] = str(path)
            (profile / 'home').mkdir()
            subprocess.run(['dbus-run-session','--',sys.executable,__file__,'--isolated',str(helper)],env=env,check=True)
    elif len(sys.argv) == 3 and sys.argv[1] == '--isolated':
        exercise(sys.argv[2])
    else:
        raise SystemExit('Usage: check-trash-folders.py path/to/lumen-trash')
