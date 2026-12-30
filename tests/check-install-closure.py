#!/usr/bin/python3
"""Check both installer payloads and a user update in disposable directories."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

REPO = Path(__file__).resolve().parents[1]
ASSETS = ('translations', 'qml', 'fonts', 'notes_icons', 'memory-runtime', 'window-controls')


def check(root, applications):
    count = 0
    for directory in ASSETS:
        for source in (REPO/'files'/directory).rglob('*'):
            if not source.is_file() or '__pycache__' in source.parts or source.suffix == '.pyc': continue
            target = root/'files'/source.relative_to(REPO/'files')
            assert target.read_bytes() == source.read_bytes(), str(target)
            count += 1
    manifest = json.loads((root/'install.json').read_text())
    assert manifest['source_url'] == 'https://github.com/ativaro/lumen.git'
    assert manifest['revision'] == subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], text=True).strip()
    for desktop in applications.glob('*.desktop'):
        result = subprocess.run(['desktop-file-validate', str(desktop)], capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
    for template in (REPO/'data/kio-servicemenus').glob('*.desktop'):
        installed = applications.parent/'kio/servicemenus'/template.name
        assert installed.is_file() and os.access(installed, os.X_OK), str(installed)
    plugin = Path('kwin/scripts/lumen-window-placement')
    for asset in ('metadata.json', 'contents/code/main.js', 'contents/code/outputs.js'):
        installed = applications.parent / plugin / asset
        assert installed.read_bytes() == (REPO / 'data' / plugin / asset).read_bytes(), str(installed)
    return count


def check_search_session(data, units, bindir):
    from configparser import ConfigParser
    from shlex import split

    def entry(path, section):
        config = ConfigParser(interpolation=None)
        config.read_string(path.read_text())
        return config[section]

    launcher = entry(data/'applications/org.lumen.Desktop.desktop', 'Desktop Entry')
    service = entry(data/'dbus-1/services/org.lumen.Desktop.service', 'D-BUS Service')
    assert launcher.getboolean('DBusActivatable')
    assert service['Name'] == 'org.lumen.Desktop'
    assert split(service['Exec']) == [str(bindir/'lumen-agent-app'), '--prepare-search']
    assert 'lumen-search-ready.service' in entry(units/'lumen-topbar.service', 'Unit')['Wants'].split()
    unit = (units/'lumen-search-ready.service').read_text()
    assert 'PartOf=graphical-session.target' in unit
    assert not (units/'graphical-session.target.wants/lumen-search-ready.service').exists()
    def command(name):
        return split(next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith(name + '=')))
    assert command('ExecStart') == [':/usr/bin/env', str(bindir/'lumen-agent-app'), '--prepare-search']
    assert command('ExecCondition') == [':/usr/bin/env', str(bindir/'lumen-shortcuts'), '--search-shortcut-assigned']


def check_krunner(data, config, bindir):
    from configparser import ConfigParser
    from shlex import split
    mask = config/'autostart/lumen-krunner-runner.desktop'
    assert mask.read_bytes() == (REPO/'desktop'/mask.name).read_bytes()
    metadata = data/'krunner/dbusplugins/lumen-runner.desktop'
    assert metadata.read_bytes() == (REPO/'data/krunner-dbusplugins'/metadata.name).read_bytes()
    service = ConfigParser(interpolation=None)
    service.read(data/'dbus-1/services/org.lumen.runner.service')
    assert split(service['D-BUS Service']['Exec']) == [str(bindir/'lumen_krunner.py')]
    assert 'Hidden=true' in mask.read_text().splitlines()


def check_runner_preferences(program, env):
    result = subprocess.run([str(program), '--list'], env=env, capture_output=True,
                            text=True, check=True, timeout=10)
    settings = json.loads(result.stdout)
    assert settings['favorites'] == ['old-search-plugin', 'krunner_services', 'offline-search-plugin']
    matching = [row for row in settings['modules'] if row['id'] == 'lumen-runner']
    assert len(matching) == 1 and matching[0]['enabled'] is False


def check_network_removal(root, bindir, env):
    name = 'settings_profile_removal.py'
    assert (root/'files'/name).read_bytes() == (REPO/'files'/name).read_bytes()
    # An older helper rejects the operation as invalid. The installed pair
    # must recognize it even in this test profile with no NetworkManager bus.
    output = subprocess.check_output(
        [bindir/'lumen-network-profiles', '--prepare-removal', '00000000-0000-4000-8000-000000000001'],
        env=env, text=True, timeout=10)
    assert json.loads(output) == {'error': 'unavailable'}, output


def check_zip_creation(bindir, env):
    # Exercise the packaged reader as well as an independent ZIP implementation.
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'Grün'
        folder.mkdir()
        (folder / 'empty').mkdir()
        (folder / 'note.txt').write_bytes(b'one\ntwo\n')
        archive = Path(tmp) / 'result.zip'
        helper = bindir / 'lumen-document'
        subprocess.run([helper, 'zip', 'create', archive, folder], env=env,
                       check=True, capture_output=True, timeout=15)
        with zipfile.ZipFile(archive) as reader:
            assert reader.read('Grün/note.txt') == b'one\ntwo\n'
            assert reader.getinfo('Grün/empty/').is_dir()
        listing = subprocess.check_output([helper, 'zip', 'list', archive], env=env, timeout=15)
        assert any(row[0] == 'Grün/note.txt' and row[3] for row in json.loads(listing)['entries'])


def check_search_startup(run, root):
    run([str(REPO/'bin/lumen-python'), '-c',
         'import sys; from pathlib import Path; from test_topbar_question import TopbarQuestionTest; '
         'TopbarQuestionTest().check_search_startup(Path(sys.argv[1]))',
         str(root/'agent-app/main.py')], {'PYTHONPATH': str(REPO/'files')})


def check_saved_places(run, root):
    run([str(REPO/'bin/lumen-python'), '-c', """
from PySide6.QtCore import QSettings
from search_saved_places import SavedPlaces

assert QSettings('Lumen', 'Assistant').value('search/places', True, type=bool) is False
places = SavedPlaces()
places.refresh()
assert places.matches('sample-local')
assert places.matches('sample-server')
"""], {'PYTHONPATH': str(root/'files')})


with tempfile.TemporaryDirectory(prefix='lumen-install-closure-') as tmp:
    home = Path(tmp); runtime = home/'runtime'; runtime.mkdir(mode=0o700)
    env = dict(PATH='/usr/bin:/bin', HOME=tmp, LANG='C.UTF-8', QT_QPA_PLATFORM='offscreen',
               XDG_CONFIG_HOME=str(home/'config'), XDG_DATA_HOME=str(home/'data'),
               XDG_CACHE_HOME=str(home/'cache'), XDG_STATE_HOME=str(home/'state'),
               XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=/nonexistent',
               DBUS_SYSTEM_BUS_ADDRESS='unix:path=/nonexistent',
               LUMEN_SOURCE_URL='https://github.com/ativaro/lumen.git')
    command = ['bash', str(REPO/'install.sh'), '--no-mcp', '--no-timer']
    with (home/'installer.log').open('w+') as log:
        def run(args, extra=None):
            result = subprocess.run(args, cwd=REPO, env=env | (extra or {}), stdout=log, stderr=subprocess.STDOUT, timeout=180)
            if result.returncode:
                log.seek(0); raise AssertionError(log.read()[-6000:])
        # Existing Files accounts can already have bookmarks when upgrading.
        run([str(REPO/'bin/lumen-python'), '-c', """
from PySide6.QtCore import QSettings
settings = QSettings('Lumen', 'Files')
settings.setValue('favorites', ['/fixtures/sample-local'])
settings.setValue('network_servers', ['smb://sample-server.invalid/archive'])
settings.sync()
assert settings.status() == QSettings.NoError
assistant = QSettings('Lumen', 'Assistant')
assistant.setValue('search/places', False)
assistant.sync()
assert assistant.status() == QSettings.NoError
"""])
        # Disabled modules and favorite slots survive an installation, including missing plugins.
        runner_config = home/'config/krunnerrc'
        runner_choices = (b'[Plugins]\nlumen-runnerEnabled=false\nother-runnerEnabled=false\n\n'
                          b'[Plugins][Favorites]\nplugins=old-search-plugin,krunner_services,offline-search-plugin\n\n'
                          b'[Runners][other-runner]\nKeep=1\n')
        runner_config.write_bytes(runner_choices)
        run(command)
        assert runner_config.read_bytes() == runner_choices
        prefix = home/'data/lumen'
        count = check(prefix, home/'data/applications')
        check_search_session(home/'data', home/'config/systemd/user', prefix/'bin')
        check_krunner(home/'data', home/'config', prefix/'bin')
        check_runner_preferences(prefix/'bin/lumen-runner-modules', env)
        check_network_removal(prefix, prefix/'bin', env)
        check_zip_creation(prefix/'bin', env)
        check_search_startup(run, prefix)
        check_saved_places(run, prefix)
        # A normal app update must retain data and disabled timers.
        preserved = (home/'data/lumen-tools/workbench/synthetic.md',
                     home/'config/lumen-server/connection.json')
        for path in preserved:
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'synthetic-preserved')
        before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in preserved}
        placement_config = [('Plugins', 'lumen-window-placementEnabled', 'false'),
                            ('Script-lumen-window-placement', 'Placements', '[]')]
        for group, key, value in placement_config:
            run(['kwriteconfig6', '--file', 'kwinrc', '--group', group, '--key', key, value])
        run(command)
        assert runner_config.read_bytes() == runner_choices
        assert before == {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in preserved}
        for group, key, value in placement_config:
            saved = subprocess.check_output(['kreadconfig6', '--file', 'kwinrc', '--group', group, '--key', key],
                                            env=env, text=True).strip()
            assert saved == value, key
        assert not list((home/'config/systemd/user').glob('*.wants/lumen-*.timer'))
        check(prefix, home/'data/applications')
        check_search_session(home/'data', home/'config/systemd/user', prefix/'bin')
        check_krunner(home/'data', home/'config', prefix/'bin')
        check_search_startup(run, prefix)
        check_saved_places(run, prefix)

        source = home/'arch-source'; source.mkdir(); (source/'lumen-1.2.0').symlink_to(REPO)
        package = home/'package'
        run(['bash', '-ec', 'source "$1"; package', 'package-check', str(REPO/'packaging/arch/PKGBUILD')],
            dict(LOCALSRC='1', LUMEN_SOURCE_SHA256='0'*64, srcdir=str(source), pkgdir=str(package)))
        check(package/'usr/share/lumen', package/'usr/share/applications')
        check_search_session(package/'usr/share', package/'usr/lib/systemd/user', Path('/usr/bin'))
        check_krunner(package/'usr/share', package/'etc/xdg', Path('/usr/bin'))
        check_runner_preferences(package/'usr/bin/lumen-runner-modules',
                                 env | {'XDG_DATA_HOME': str(package/'usr/share')})
        check_network_removal(package/'usr/share/lumen', package/'usr/bin', env)
        check_zip_creation(package/'usr/bin', env)
        check_search_startup(run, package/'usr/share/lumen')
        check_saved_places(run, package/'usr/share/lumen')
        assert not (package/'usr/share/lumen/vault-lab').exists()
        print(json.dumps(dict(user_install='pass', user_update_preservation='pass',
                              arch_payload='pass', asset_files=count,
                              note='Payload check; no pacman installation or desktop session acceptance.')))
