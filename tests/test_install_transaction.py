import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallerRollbackTests(unittest.TestCase):
    def test_removal_restores_video_and_monitor_bindings_before_deleting_files(self):
        for receipt, flag in [('record-region', '--restore-recording-shortcuts'), ('system', '--restore-system-shortcuts'),
                              ('clipboard', '--restore-clipboard-shortcuts')]:
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                folder = home / '.local/state/lumen/settings-backups/desktop'
                folder.mkdir(parents=True)
                (folder / (receipt + '.json')).write_text('{}')
                prefix = home / 'prefix'
                helper = prefix / 'bin/lumen-desktop-setup'
                helper.parent.mkdir(parents=True)
                helper.write_text('#!/bin/sh\nprintf "%s" "$1" > "$HOME/called"\nexit 1\n')
                helper.chmod(0o755)
                # A missing restore must not invoke any real session or removal tools.
                (helper.parent / 'dirname').symlink_to(shutil.which('dirname'))
                result = subprocess.run(['/bin/bash', ROOT / 'uninstall.sh'], capture_output=True,
                                        env={'HOME': str(home), 'PREFIX': str(prefix), 'PATH': str(helper.parent)})
                self.assertEqual(result.returncode, 1)
                self.assertEqual((home / 'called').read_text(), flag)
                self.assertTrue(helper.is_file())

    def check_failure(self, failure):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source, prefix, commands = (base / name for name in ('source', 'prefix', 'commands'))
            for directory in ('bin', 'native', 'packaging/arch', 'agent-app', 'files'):
                (source / directory).mkdir(parents=True)
            commands.mkdir()
            shutil.copy2(ROOT / 'install.sh', source / 'install.sh')
            shutil.copy2(ROOT / 'packaging/install-transaction.py', source / 'packaging/install-transaction.py')
            shutil.copy2(ROOT / 'packaging/arch/native-build-deps.sh', source / 'packaging/arch')
            (source / 'packaging/third-party.py').symlink_to(ROOT / 'packaging/third-party.py')
            (source / 'packaging/source-identity.py').write_text('print(\'{"revision":"new"}\')\n')
            (source / 'bin/lumen-python').write_text('#!/bin/sh\nexit 0\n')
            (source / 'bin/lumen-python').chmod(0o755)
            for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'uninstall.sh', 'agent-app/main.py'):
                (source / name).write_text('new\n')
            for name in ('file-integration', 'capture', 'region', 'topbar', 'document', 'service'):
                body = 'exit 31\n' if failure == 'build' and name == 'service' else 'printf new > "$1"\n'
                (source / f'native/build-{name}.sh').write_text('#!/bin/sh\n' + body)
            for name in ('pkg-config', 'cargo', 'rustc', 'pacman'):
                (commands / name).write_text('#!/bin/sh\nexit 0\n')
                (commands / name).chmod(0o755)
            (commands / 'install').write_text('#!/bin/bash\nif [[ "$*" == *agent-app/main.py* ]]; then exit 32; fi\nexec /usr/bin/install "$@"\n')
            (commands / 'install').chmod(0o755)
            before = {'bin/lumen-python': b'old starter', 'files/old.py': b'old module',
                      'THIRD_PARTY_LICENSES.txt': b'old notices', 'install.json': b'{"revision":"old"}', 'qt6-env/keep': b'environment',
                      'models/keep': b'model', 'user-data/keep': b'personal'}
            for name, data in before.items():
                path = prefix / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            env = {'PATH': f'{commands}:/usr/bin:/bin', 'HOME': str(base), 'PREFIX': str(prefix), 'LANG': 'C.UTF-8'}
            result = subprocess.run(['bash', str(source / 'install.sh'), '--no-mcp', '--no-timer'],
                                    env=env, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 31 if failure == 'build' else 32, result.stderr.decode())
            after = {str(path.relative_to(prefix)): path.read_bytes() for path in prefix.rglob('*')
                     if path.is_file() and path.name != '.install.lock'}
            self.assertEqual(after, before)

    def test_restore_optional_desktop_packages(self):
        for installed in (False, True):
            with self.subTest(installed=installed), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                packages = [root / 'data/plasma/plasmoids/org.lumen.clipboard',
                            root / 'data/kwin/scripts/lumen-window-placement']
                for package in packages:
                    package.parent.mkdir(parents=True)
                    if installed:
                        package.mkdir()
                        (package / 'metadata.json').write_text('original')
                command = ['/usr/bin/python3', str(ROOT / 'packaging/install-transaction.py')]
                env = {**os.environ, 'XDG_DATA_HOME': str(root / 'data')}
                subprocess.run(command + ['snapshot', root / 'prefix', root / 'backup'], env=env, check=True)
                for package in packages:
                    package.mkdir(exist_ok=True)
                    (package / 'metadata.json').write_text('replacement')
                subprocess.run(command + ['restore', root / 'prefix', root / 'backup'], env=env, check=True)
                for package in packages:
                    self.assertEqual(package.exists(), installed, package)
                    if installed:
                        self.assertEqual((package / 'metadata.json').read_text(), 'original', package)

    def test_desktop_launchers_restore_content_modes_links_and_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data, backup, prefix = home/'data', home/'backup', home/'Lumen Files'
            config = home / 'config'
            env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=str(data), XDG_CONFIG_HOME=str(config))
            helper = ['/usr/bin/python3', str(ROOT/'packaging/install-transaction.py')]
            def step(action):
                subprocess.run([*helper, action, prefix, backup], env=env, check=True)
            for directory in ('applications', 'kglobalaccel', 'plasma_icons'):
                (data/directory).mkdir(parents=True)
            monitor = data/'kglobalaccel/lumen-system.desktop'
            monitor.write_bytes(b'original monitor')
            monitor.chmod(0o710)
            settings = data/'kglobalaccel/lumen-settings.desktop'
            settings.write_bytes(b'old settings shortcut')
            settings.chmod(0o644)
            custom = home/'my-launcher'
            custom.write_bytes(b'independent content')
            pin = data/'plasma_icons/lumen.desktop'
            pin.symlink_to(custom)
            broken = data/'applications/lumen-files.desktop'
            broken.symlink_to('optional-target')
            peer = data/'applications/other.desktop'
            peer.write_bytes(b'other launcher')
            notification = data/'plasma/plasmoids/org.lumen.notificationhost/metadata.json'
            notification.parent.mkdir(parents=True)
            notification.write_bytes(b'old host')
            unit = config/'systemd/user/lumen-topbar.service'
            unit.parent.mkdir(parents=True)
            unit.write_text('previous topbar service')
            ready = unit.with_name('lumen-search-ready.service')
            activation = data/'dbus-1/services/org.lumen.Desktop.service'
            step('snapshot')
            step('install-session-launchers')
            self.assertIn('Wants=lumen-search-ready.service', unit.read_text())
            self.assertIn(f'"{prefix}/bin/lumen-agent-app" --prepare-search', ready.read_text())
            self.assertIn(f'"{prefix}/bin/lumen-agent-app" --prepare-search', activation.read_text())
            ready.write_text('edited during install')
            edited = data/'applications/lumen-search.desktop'
            edited.write_bytes(b'my newer change')
            notification.write_bytes(b'new host')
            peer.write_bytes(b'edited during install')
            self.assertFalse(pin.is_symlink())
            calculator = data/'kglobalaccel/lumen-calculator.desktop'
            service = data/'kio/servicemenus/lumen-storage.desktop'
            self.assertEqual(service.stat().st_mode & 0o777, 0o755)
            service_lines = service.read_text().splitlines()
            self.assertIn('X-KDE-Protocols=file,desktop', service_lines)
            self.assertIn(f'Exec="{prefix}/bin/lumen-files" --analyze-storage -- %f', service_lines)
            self.assertEqual(calculator.stat().st_mode & 0o777, 0o755)
            self.assertEqual(calculator.read_bytes(), (data/'applications/lumen-calculator.desktop').read_bytes())
            for name in ('lumen-settings', 'lumen-display-switch', 'lumen-clipboard'):
                self.assertEqual((data/f'kglobalaccel/{name}.desktop').stat().st_mode & 0o777, 0o755)
            clipboard = (data/'kglobalaccel/lumen-clipboard.desktop').read_text().splitlines()
            self.assertIn(f'Exec="{prefix}/bin/lumen-clipboard"', clipboard)
            self.assertFalse(any(line.startswith('X-KDE-Shortcuts=') for line in clipboard))
            self.assertEqual(custom.read_bytes(), b'independent content')
            self.assertEqual(monitor.stat().st_mode & 0o777, 0o755)
            self.assertIn(f'Exec="{prefix}/bin/lumen-system" --page activity', monitor.read_text())
            self.assertTrue((data/'kglobalaccel/lumen-screenshot.desktop').is_file())
            step('restore')
            self.assertFalse(service.exists())
            self.assertFalse(activation.exists())
            self.assertEqual(unit.read_text(), 'previous topbar service')
            self.assertEqual(ready.read_text(), 'edited during install')
            step('restore')
            self.assertEqual({p.name for p in (data/'applications').iterdir()},
                             {'lumen-files.desktop', 'lumen-search.desktop', 'other.desktop'})
            self.assertEqual({p.name for p in (data/'kglobalaccel').iterdir()}, {monitor.name, settings.name})
            self.assertEqual(settings.read_bytes(), b'old settings shortcut')
            self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
            self.assertEqual(monitor.read_bytes(), b'original monitor')
            self.assertEqual(monitor.stat().st_mode & 0o777, 0o710)
            self.assertEqual(pin.readlink(), custom)
            self.assertEqual(str(broken.readlink()), 'optional-target')
            self.assertEqual(peer.read_bytes(), b'edited during install')
            self.assertEqual(edited.read_bytes(), b'my newer change')
            self.assertEqual(notification.read_bytes(), b'old host')

    def test_old_backup_restores_only_the_recording_launchers_it_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, backup = root/'data', root/'backup'
            legacy = backup/'recording-launchers'
            legacy.mkdir(parents=True)
            (legacy/'applications').write_bytes(b'old recording')
            for directory in ('applications','kglobalaccel'):
                (data/directory).mkdir(parents=True)
                (data/directory/'org.lumen.ScreenRecording.desktop').write_bytes(b'new')
                (data/directory/'lumen-system.desktop').write_bytes(b'keep')
            subprocess.run(['/usr/bin/python3', ROOT/'packaging/install-transaction.py', 'restore',
                            root/'prefix', backup], env=dict(os.environ, XDG_DATA_HOME=str(data)), check=True)
            self.assertEqual((data/'applications/org.lumen.ScreenRecording.desktop').read_bytes(), b'old recording')
            self.assertFalse((data/'kglobalaccel/org.lumen.ScreenRecording.desktop').exists())
            for directory in ('applications','kglobalaccel'):
                self.assertEqual((data/directory/'lumen-system.desktop').read_bytes(), b'keep')

    def test_build_failure_never_changes_active_code(self):
        self.check_failure('build')

    def test_copy_failure_restores_code_and_revision_preserving_data(self):
        self.check_failure('copy')
