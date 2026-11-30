"""KRunner refresh, filters, and preservation of user autostart preferences."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QRegularExpression

ROOT = Path(__file__).resolve().parents[1]
AUTOSTART = Path('autostart/lumen-krunner-runner.desktop')
LEGACY = '''[Desktop Entry]
Type=Application
Name=Lumen KRunner Runner
Comment=KRunner DBus runner for Lumen
Exec={binary}
Icon=lumen
Terminal=false
NoDisplay=true
X-KDE-autostart-after=panel
'''


class KRunnerTest(unittest.TestCase):
    def test_unknown_package_frontend_retains_configuration_and_pacnew(self):
        # This caller, unlike pacman, cannot tell the scriptlet which NoUpgrade
        # policy it used. Even an untouched old entry must remain in place.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entry = root/'etc/xdg'/AUTOSTART
            entry.parent.mkdir(parents=True)
            stock = LEGACY.format(binary='/usr/bin/lumen_krunner.py')
            entry.write_text(stock)
            mask = (ROOT/'desktop'/entry.name).read_bytes()
            packaged = root/'usr/share/lumen/desktop'/entry.name
            packaged.parent.mkdir(parents=True)
            packaged.write_bytes(mask)
            candidate = entry.with_suffix('.desktop.pacnew')
            candidate.write_bytes(mask)
            subprocess.run(['bash', '-ec', 'source "$1"; post_upgrade 1.2.0-240 1.2.0-239',
                            'installer-check', ROOT/'packaging/arch/lumen.install'],
                           cwd=root, check=True, capture_output=True)
            self.assertEqual(entry.read_text(), stock)
            self.assertEqual(candidate.read_bytes(), mask)

    def test_kde_filter_matches_executable_queries(self):
        spec = importlib.util.spec_from_file_location('lumen_runner', ROOT/'bin/lumen_krunner.py')
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        lines = (ROOT/'data/krunner-dbusplugins/lumen-runner.desktop').read_text().splitlines()
        expression = next(line.split('=', 1)[1] for line in lines if line.startswith('X-Plasma-Runner-Match-Regex='))
        regex = QRegularExpression(expression.replace(r'\\', '\\'))
        self.assertTrue(regex.isValid(), regex.errorString())
        for language, description in [('en', 'Discuss with Lumen'), ('de', 'Mit Lumen besprechen')]:
            with self.subTest(language=language), patch.dict(os.environ, LUMEN_LANGUAGE=language):
                for prefix in ('lumen', 'ai', 'oc', 'opencode', '?'):
                    for term in ('Änderung', ' 日本語 ', 'λ\u00a0β', '\u2003É'):
                        text = '\u2009' + prefix.upper() + ' ' + term + '\n'
                        self.assertTrue(regex.match(text).hasMatch(), repr(text))
                        items = runner.Runner.Match(None, text)
                        self.assertEqual(len(items), 1)
                        self.assertEqual(items[0][:2], (term.strip(), 'Lumen: '+term.strip()))
                        self.assertEqual(items[0][-1]['subtext'], description)
                for text in ('', 'ai', 'aix', 'calendar', 'mail ai test', 'ai \u2003', '? ',
                             'ai\u00a0test', 'ai\ttest', 'openCodeX test'):
                    self.assertFalse(regex.match(text).hasMatch(), repr(text))
                    self.assertEqual(runner.Runner.Match(None, text), [])

    def test_user_install_and_rollback_over_old_system_and_user_entries(self):
        for prior in ('missing', 'stock', 'modified', 'symlink', 'edited-later',
                      'renamed-stock', 'renamed-modified', 'old-home-prefix'):
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary)
                prefix, backup, data, config = (base/p for p in ('Lumen With Spaces', 'backup', 'data', 'config'))
                previous = prefix
                if prior.startswith('renamed-'):
                    previous = data/'opencode-lumen'
                elif prior == 'old-home-prefix':
                    previous = base/'.local/share/opencode-lumen'
                legacy = LEGACY.format(binary=previous/'bin/lumen_krunner.py')
                changed = prior in ('modified', 'renamed-modified')
                system = base/'system'/AUTOSTART
                system.parent.mkdir(parents=True)
                system.write_text(LEGACY.format(binary='/usr/bin/lumen_krunner.py'))
                autostart = config/AUTOSTART
                autostart.parent.mkdir(parents=True)
                user_copy = legacy+'OnlyShowIn=KDE;\n'
                if prior == 'symlink':
                    target = base/'my autostart'
                    target.write_text(user_copy)
                    autostart.symlink_to(target)
                elif prior not in ('missing', 'edited-later'):
                    autostart.write_text(user_copy if changed else legacy)
                env = dict(os.environ, HOME=temporary, XDG_DATA_HOME=str(data),
                           XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(base/'system'),
                           XDG_CACHE_HOME=str(base/'cache'), XDG_STATE_HOME=str(base/'state'),
                           DBUS_SESSION_BUS_ADDRESS='unix:path=/nonexistent')
                def step(action):
                    subprocess.run([sys.executable, ROOT/'packaging/install-transaction.py',
                                    action, prefix, backup], env=env, check=True, capture_output=True)
                step('snapshot')
                step('install-session-launchers')
                subprocess.run([sys.executable, ROOT/'files/lumen_migrate.py', '--bin', prefix/'bin'],
                               env=env, check=True, capture_output=True)
                self.assertEqual(autostart.read_text(), user_copy if changed or prior == 'symlink'
                                 else (ROOT/'desktop'/AUTOSTART.name).read_text())
                self.assertEqual(autostart.is_symlink(), prior=='symlink')
                service = data/'dbus-1/services/org.lumen.runner.service'
                self.assertIn(f'Exec="{prefix}/bin/lumen_krunner.py"', service.read_text())
                if prior == 'edited-later':
                    autostart.write_text(user_copy)
                step('restore')
                self.assertFalse(service.exists())
                self.assertEqual(autostart.exists(), prior != 'missing')
                if autostart.exists():
                    expected = user_copy if changed or prior in ('edited-later', 'symlink') else legacy
                    self.assertEqual(autostart.read_text(), expected)
                self.assertEqual(autostart.is_symlink(), prior=='symlink')
                self.assertEqual(system.read_text(), LEGACY.format(binary='/usr/bin/lumen_krunner.py'))


if __name__ == '__main__':
    unittest.main()
