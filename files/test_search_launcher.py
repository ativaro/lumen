"""Warm activation skips Qt; unavailable D-Bus retains the full cold-start route."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


class SearchLauncherTest(unittest.TestCase):
    def test_packaged_python_honours_overrides_and_private_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binaries = root/'bin'
            binaries.mkdir()
            launcher = binaries/'lumen-python'
            shutil.copy2(Path(__file__).resolve().parents[1]/'bin/lumen-python', launcher)
            packaged = root/'share/lumen/system-python'
            packaged.parent.mkdir(parents=True)
            packaged.symlink_to('/usr/bin/python3')
            script = root/'app.py'
            script.write_text('import sys\nprint(sys.executable)\n')
            # Emulate an incomplete Qt installation for the fallback and repair paths.
            broken = root/'PySide6'
            broken.mkdir()
            (broken/'__init__.py').write_text('raise ImportError("Unavailable Qt")\n')
            env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=str(root/'data'), PYTHONPATH=tmp)
            env.pop('LUMEN_PYTHON', None)
            def run(*args):
                return subprocess.run([launcher, *args], env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(run(script).stdout.strip(), '/usr/bin/python3')
            self.assertIn('--install-runtime', run('-c', 'pass').stderr)
            fallback = root/'data/lumen/qt6-env/bin/python'
            fallback.parent.mkdir(parents=True)
            fallback.write_text('#!/bin/sh\necho private-qt\n')
            fallback.chmod(0o755)
            self.assertEqual(run(script).stdout.strip(), 'private-qt')
            env['LUMEN_PYTHON'] = '/usr/bin/python3'
            self.assertEqual(run(script).stdout.strip(), '/usr/bin/python3')
            del env['LUMEN_PYTHON']
            (broken/'__init__.py').write_text('')
            for module in ('QtQuick', 'QtQuickWidgets', 'QtWidgets', 'QtSvg', 'QtDBus'):
                (broken/(module+'.py')).touch()
            self.assertEqual(run(script).stdout.strip(), '/usr/bin/python3')

    def test_panel_releases_cold_start_so_the_next_click_can_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root/'files').mkdir()
            shutil.copy2(Path(__file__).resolve().parents[1]/'bin/lumen-panel', root/'lumen-panel')
            launcher = root/'lumen-search'
            # The stand-in also ends when the test's folder is gone, so a missed release never leaves it running.
            launcher.write_text('#!/usr/bin/python3\nimport os, time\nfrom pathlib import Path\n'
                                'Path(os.environ["STARTED"]).write_text(str(os.getpid()))\n'
                                'release = Path(os.environ["RELEASE"])\n'
                                'while not release.exists() and release.parent.exists(): time.sleep(.02)\n')
            launcher.chmod(0o755)
            env = dict(os.environ, STARTED=str(root/'started'), RELEASE=str(root/'release'))
            for action in ('--search', '--voice'):
                (root/'started').unlink(missing_ok=True); (root/'release').unlink(missing_ok=True)
                try:
                    subprocess.run([str(root/'lumen-panel'), action], env=env,
                                   capture_output=True, check=True, timeout=2)
                    deadline = time.monotonic()+2
                    while not (root/'started').exists() and time.monotonic()<deadline: time.sleep(.01)
                    self.assertTrue((root/'started').exists())
                finally:
                    (root/'release').touch()
                    # The panel detached the stand-in; wait until it has seen the release and ended.
                    try: child = int((root/'started').read_text())
                    except (OSError, ValueError): child = None
                    deadline = time.monotonic()+2
                    while child and time.monotonic()<deadline:
                        try: os.kill(child, 0)
                        except ProcessLookupError: break
                        time.sleep(.02)

    def test_warm_routes_and_cold_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); binaries = root/'bin'; binaries.mkdir(); (root/'files').mkdir()
            for name in ('lumen-search', 'lumen-panel', 'lumen-agent-app'):
                shutil.copy2(Path(__file__).resolve().parents[1]/'bin'/name, binaries/name)
            (root/'agent-app').mkdir()
            (root/'agent-app/main.py').touch()
            for name in ('search_qml.py', 'lumen_panel.py', 'calculator_window.py'): (root/'files'/name).touch()
            for name, script in {
                'busctl': '#!/bin/sh\nprintf "dbus:%s\\n" "$*" >> "$ACTIVATION_LOG"\nexit "$BUS_EXIT"\n',
                'gdbus': '#!/bin/sh\nexit 1\n',
                'lumen-python': '#!/bin/sh\nprintf "python:%s\\n" "$*" >> "$ACTIVATION_LOG"\n',
            }.items():
                path = binaries/name; path.write_text(script); path.chmod(0o755)
            log = root/'calls'
            env = dict(os.environ, PATH=str(binaries)+os.pathsep+os.environ['PATH'], ACTIVATION_LOG=str(log), BUS_EXIT='0')
            def run(name, *args):
                log.write_text('')
                subprocess.run([str(binaries/name), *args], env=env, check=True, timeout=5)
                deadline = time.monotonic()+2
                while not log.read_text() and time.monotonic()<deadline: time.sleep(.01)
                # The panel intentionally detaches the cold-start child.
                if env['BUS_EXIT'] == '1' and name == 'lumen-panel':
                    while 'python:' not in log.read_text() and time.monotonic()<deadline: time.sleep(.01)
                return log.read_text().splitlines()
            for name, args, voice in [('lumen-search', [], 'false'), ('lumen-search', ['--voice'], 'true'),
                                      ('lumen-panel', ['--search'], 'false'), ('lumen-panel', ['--voice'], 'true')]:
                self.assertEqual(run(name, *args), ['dbus:--user --auto-start=no --timeout=2s call org.lumen.Desktop /Lumen org.lumen.Desktop ActivateSearch b '+voice])
            # No service / unavailable bus: preserve --voice for a real first launch.
            env['BUS_EXIT'] = '1'
            for name, args, agent_args in [('lumen-search', [], '--search'), ('lumen-panel', ['--voice'], '--search --voice')]:
                calls = run(name, *args)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[-1], 'python:'+str(binaries/'../agent-app/main.py')+' '+agent_args)
            self.assertEqual(run('lumen-search', '--calculator'), ['python:'+str(binaries/'../files/calculator_window.py')])
            # Restore requests must never be swallowed by warm activation.
            calls = run('lumen-search', '--restore-state', '/tmp/saved state.json')
            self.assertEqual(calls, ['python:'+str(binaries/'../files/search_qml.py')+' --restore-state /tmp/saved state.json'])
            calls = run('lumen-panel', '--language')
            self.assertEqual(calls, ['python:'+str(binaries/'../files/lumen_panel.py')+' --language'])
