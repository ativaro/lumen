"""Permanent deletion with the built lumen-trash and KDE's trash worker, inside a sandbox that cannot see the
person's trash: no home, no drives, no session or system bus, no network (bwrap). It refuses to delete anything
unless that holds. usage: check-trash-delete.py path/to/lumen-trash [--shots DIR]"""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from urllib.parse import quote

HOME = Path('/home/probe')
TRASH = HOME / 'data/Trash'
HELPER = '/probe/lumen-trash'


def outer(helper, shots):
    repo = Path(__file__).resolve().parents[1]
    if not shutil.which('bwrap'):
        raise SystemExit('Not run: bwrap is missing, so the real trash cannot be kept out of reach.')
    command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv', '--ro-bind', '/usr', '/usr']
    for name, target in (('bin', 'usr/bin'), ('sbin', 'usr/bin'), ('lib', 'usr/lib'), ('lib64', 'usr/lib')):
        command += ['--symlink', target, '/' + name]
    for name in ('passwd', 'group', 'nsswitch.conf', 'ld.so.cache', 'fonts', 'xdg', 'machine-id'):
        command += ['--ro-bind-try', '/etc/' + name, '/etc/' + name]
    command += ['--proc', '/proc', '--dev', '/dev']
    for name in ('/tmp', '/run', '/home', '/media/stick'):
        command += ['--tmpfs', name]
    # One deleted folder holds a mount, so the worker cannot remove it: the entry that stays.
    for name in (TRASH, TRASH / 'files', TRASH / 'info', TRASH / 'files/stuck'):
        command += ['--perms', '0700', '--dir', str(name)]
    command += ['--ro-bind', '/usr/share/zoneinfo', str(TRASH / 'files/stuck/held'),
                '--ro-bind', str(repo), '/probe/source', '--ro-bind', str(Path(helper).resolve(strict=True)), HELPER]
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)
        command += ['--bind', str(Path(shots).resolve()), '/probe/shots']
    env = dict(HOME=str(HOME), PATH='/usr/bin', LANG='C.UTF-8', QT_QPA_PLATFORM='offscreen', PYTHONDONTWRITEBYTECODE='1',
               LUMEN_LANGUAGE=os.environ.get('LUMEN_LANGUAGE', 'de'), XDG_DATA_HOME=str(HOME / 'data'), XDG_CONFIG_HOME=str(HOME / 'config'),
               XDG_CACHE_HOME=str(HOME / 'cache'), XDG_STATE_HOME=str(HOME / 'state'),
               XDG_RUNTIME_DIR='/run/probe', DBUS_SYSTEM_BUS_ADDRESS='unix:path=/run/no-system-bus')
    for name, value in env.items():
        command += ['--setenv', name, value]
    command += ['--perms', '0700', '--dir', '/run/probe', 'dbus-run-session',
                '--config-file=/probe/source/tests/session-bus.conf', '--',
                'python3', '/probe/source/tests/check-trash-delete.py', '--inside']
    sys.exit(subprocess.run(command, timeout=120).returncode)


def run(*args, data=None, expected=0):
    reply = subprocess.run([HELPER, *args], input=data, capture_output=True, check=False, timeout=30)
    assert reply.returncode == expected, (args, reply.returncode, reply.stderr)
    return json.loads(reply.stdout) if reply.stdout else None


def delete(rows):
    return run('delete', data=json.dumps([{key: row[key] for key in ('id', 'path', 'deleted')} for row in rows]).encode())


def listed():
    return {row['id']: row for row in run('list')}


def prove_isolation():
    """Refuses to go on unless nothing of the person's computer is within reach."""
    assert os.listdir('/home') == ['probe'] and not os.path.exists('/mnt'), 'real folders are visible'
    assert os.listdir('/run') == ['probe'], 'a real runtime folder is visible'
    assert Path(os.environ['XDG_DATA_HOME']) == HOME / 'data' and os.environ['HOME'] == str(HOME)
    allowed = ('/', '/usr', '/etc', '/proc', '/dev', '/tmp', '/run', '/home', '/media', '/probe', '/oldroot', '/newroot')
    points = [line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    assert all(point == '/' or any(point == root or point.startswith(root + '/') for root in allowed[1:])
               for point in points), points
    # A network and process namespace of its own: no socket or daemon of the running session is reachable.
    assert '/run/user' not in os.environ['DBUS_SESSION_BUS_ADDRESS'] + Path('/proc/net/unix').read_text()
    assert len([name for name in os.listdir('/proc') if name.isdigit()]) < 12, 'foreign processes are visible'


def trash(path):
    from PySide6.QtCore import QFile
    assert QFile.moveToTrash(str(path)), path


def write(path, text='x'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def exercise():
    from PySide6.QtWidgets import QApplication
    prove_isolation()
    app = QApplication([])
    (TRASH / 'info/stuck.trashinfo').write_text(
        f'[Trash Info]\nPath={HOME}/stuck\nDeletionDate=2026-12-31T08:00:00\n')
    (TRASH / 'files/stuck/loose.txt').write_text('beside the mount')
    first = listed()
    assert list(first) == ['0-stuck'], ('the trash is not the empty test trash', first)

    outside = write(HOME / 'outside/keep.txt', 'outside')
    outside.chmod(0o400)
    outside.parent.chmod(0o500)
    folder = HOME / 'Plans #1'
    write(folder / 'Grün/inside.txt')
    (folder / 'to folder').symlink_to(outside.parent, target_is_directory=True)
    (folder / 'Grün/to file').symlink_to(outside)
    write(folder / 'closed/file.txt')
    (folder / 'closed').chmod(0o500)
    (HOME / 'Verweis').symlink_to(outside.parent, target_is_directory=True)
    names = ['a.txt', 'b %2F.txt', 'Plans #1', 'Verweis']
    for name in names[:2]:
        write(HOME / name)
    for name in names:
        trash(HOME / name)
    rows = listed()
    by_name = {Path(row['path']).name: row for row in rows.values()}
    assert set(by_name) == set(names) | {'stuck'}, by_name

    def kept(ids):
        assert set(listed()) == set(ids), (sorted(listed()), sorted(ids))
        for key in ids:
            name = key.partition('-')[2]
            assert os.path.lexists(TRASH / 'files' / name) and (TRASH / 'info' / (name + '.trashinfo')).is_file()

    one = by_name['a.txt']
    for changed in (dict(one, path=one['path'] + 'x'), dict(one, deleted='2000-01-01T00:00:00'), dict(one, id='0-gone'),
                    dict(one, id=''), dict(one, id='..'), dict(one, id='0-..'), dict(one, id='0-a.txt/..')):
        assert delete([changed]) == [changed['id']], changed
    run('delete', data=b'not a list', expected=2)
    assert delete([]) == []
    kept(rows)
    print('Passed: changed path or time, unknown and malformed entries delete nothing.')

    assert delete([one]) == []
    kept(set(rows) - {one['id']})
    assert not os.path.lexists(TRASH / 'files/a.txt') and not (TRASH / 'info/a.txt.trashinfo').exists()
    print('Passed: one entry of several.')

    snapshot = list(listed().values())
    write(HOME / 'late.txt')
    trash(HOME / 'late.txt')
    late = next(key for key, row in listed().items() if row['path'].endswith('/late.txt'))
    assert delete(snapshot) == [by_name['stuck']['id']]
    kept({by_name['stuck']['id'], late})
    assert outside.read_text() == 'outside' and stat.S_IMODE(outside.stat().st_mode) == 0o400
    assert stat.S_IMODE(outside.parent.stat().st_mode) == 0o500 and os.listdir(outside.parent) == ['keep.txt']
    print('Passed: the later arrival and the held entry stay; links were removed, their targets are untouched.')
    print('Note: a file beside the held part of that entry', 'survived.' if (TRASH / 'files/stuck/loose.txt').exists()
          else 'was removed, although the entry stays.')

    stick = write(Path('/media/stick/on-stick.txt'))
    trash(stick)
    other = [row for row in listed().values() if row['path'] == str(stick)]
    if other and list(stick.parent.glob('.Trash*')):
        assert delete(other) == [] and str(stick) not in [row['path'] for row in listed().values()]
        print('Passed: an entry of another volume\'s trash.')
    else:
        print('Not covered: the worker does not list a second volume inside the sandbox.')
    window(app)


def window(app):
    """The real view with the real helper, and its pictures."""
    sys.path.insert(0, '/probe/source/files')
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QDialog, QDialogButtonBox
    import files_trash
    from appearance import apply_design
    from lumen_i18n import tr
    files_trash.executable = lambda name: HELPER
    for name in ('Urlaub 2026.jpg', 'Angebot Müller.pdf', 'Ein sehr langer Name ' * 6 + '.odt'):
        write(HOME / 'Dokumente' / name)
        trash(HOME / 'Dokumente' / name)
    theme = os.environ.get('LUMEN_PROBE_THEME', 'midnight')
    apply_design(app, theme)

    def settle(done):
        loop, timer = QEventLoop(), QTimer()
        timer.timeout.connect(lambda: done() and loop.quit())
        timer.start(20)
        QTimer.singleShot(15000, loop.quit)
        loop.exec()
        assert done(), dialog.status.text()

    def shot(widget, name):
        app.processEvents()
        if os.path.isdir('/probe/shots'):
            assert widget.grab().save(f'/probe/shots/{name}.png')

    dialog = files_trash.TrashDialog(None)
    dialog.show()
    settle(lambda: dialog.proc is None)
    count = dialog.list.topLevelItemCount()
    assert count >= 5, count
    dialog.list.topLevelItem(0).setSelected(True)
    for theme in ('midnight', 'atelier'):
        apply_design(app, theme)
        shot(dialog, 'list-' + theme)
        dialog.empty_trash.click()
        box = next(b for b in dialog.findChildren(QDialog) if b.isVisible())
        shot(box, 'empty-' + theme)
        box.reject()
        app.processEvents()
        dialog.delete.click()
        box = next(b for b in dialog.findChildren(QDialog) if b.isVisible())
        shot(box, 'one-' + theme)
        box.reject()
        app.processEvents()
    assert dialog.list.topLevelItemCount() == count and len(listed()) == count
    dialog.resize(520, 420)
    shot(dialog, 'narrow')
    dialog.empty_trash.click()
    box = next(b for b in dialog.findChildren(QDialog) if b.isVisible())
    next(b for b in box.findChild(QDialogButtonBox).buttons() if b.text() == tr('Endgültig löschen')).click()
    settle(lambda: dialog.proc is None and dialog.list.topLevelItemCount() == 1)
    shot(dialog, 'after')
    assert 'stuck' in dialog.status.text() and list(listed()) == ['0-stuck'], dialog.status.text()
    print(f'Passed: the view emptied {count - 1} entries and names the one that stays.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--inside']:
        exercise()
    elif len(sys.argv) in (2, 4):
        outer(sys.argv[1], sys.argv[3] if len(sys.argv) == 4 else None)
    else:
        raise SystemExit(__doc__)
