import sys
import tempfile
import unittest
from pathlib import Path


class LumenOSTest(unittest.TestCase):
    def test_generated_background_services_follow_shared_runtime_without_custom_changes(self):
        import os
        from unittest.mock import patch
        from lumen_migrate import migrate_launchers
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/'data'; config=root/'config'; bins=data/'lumen/bin'
            bins.mkdir(parents=True); (bins/'lumen-python').write_text('#!/bin/sh\n')
            units=config/'systemd/user'; units.mkdir(parents=True)
            unit=units/'lumen-sound.service'
            original='[Service]\nExecStart=/usr/bin/python3 "'+str(data/'lumen/files/sound_data.py')+'" --tick\nNice=10\n'
            unit.write_text(original)
            custom=units/'lumen-jobs.service'; custom.write_text('[Service]\nExecStart=/custom/worker\n')
            with patch.dict(os.environ,{'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(config)}),patch('pathlib.Path.home',return_value=root):
                self.assertEqual(migrate_launchers(bins),[str(unit)])
                self.assertIn('ExecStart="'+str(bins/'lumen-python')+'"',unit.read_text())
                self.assertIn('Nice=10',unit.read_text())
                self.assertEqual(unit.with_name('lumen-sound.service.pre-lumen').read_text(),original)
                self.assertEqual(migrate_launchers(bins),[])
                self.assertIn('/custom/worker',custom.read_text())

    def test_retired_backup_units_are_disabled_and_removed_without_touching_others(self):
        import os
        from unittest.mock import patch
        from lumen_migrate import retire_vault_units
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); units=root/'config/systemd/user'; units.mkdir(parents=True)
            wants=units/'timers.target.wants'; wants.mkdir()
            for name in ('lumen-vault.timer','lumen-vault.service','lumen-jobs.timer','lumen-sound.service'):(units/name).write_text('[Unit]\n')
            (units/'lumen-vault.service.pre-lumen').write_text('kept')
            fake=root/'bin'; fake.mkdir(); log=root/'systemctl.log'
            (fake/'systemctl').write_text('#!/bin/sh\necho "$@" >> '+str(log)+'\n'); (fake/'systemctl').chmod(0o755)
            with patch.dict(os.environ,{'XDG_CONFIG_HOME':str(root/'config'),'PATH':str(fake)+os.pathsep+os.environ['PATH']}):
                self.assertEqual(retire_vault_units(),[str(units/'lumen-vault.timer'),str(units/'lumen-vault.service')])
                self.assertEqual(log.read_text().splitlines(),['--user disable --now lumen-vault.timer','--user stop lumen-vault.service','--user daemon-reload'])
                self.assertEqual(sorted(p.name for p in units.iterdir()),['lumen-jobs.timer','lumen-sound.service','lumen-vault.service.pre-lumen','timers.target.wants'])
                self.assertEqual(retire_vault_units(),[])
                self.assertEqual(len(log.read_text().splitlines()),3)

    def test_cached_vision_launcher_reaches_current_app_and_preserves_arguments(self):
        import json
        import os
        import shutil
        import subprocess
        from unittest.mock import patch
        from lumen_migrate import migrate_launchers
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); data = root / 'data'
            legacy = data / 'opencode-lumen/bin'; legacy.mkdir(parents=True)
            current = root / 'new install/bin'; current.mkdir(parents=True)
            shutil.copy2(repo / 'bin/lumen-python', current / 'lumen-python')
            template = (repo / 'bin/lumen-agent-app').read_text()
            target = current / 'lumen-agent-app'; target.write_text(template); target.chmod(0o755)
            old = legacy / 'lumen-agent-app'
            original = template.replace('/share/lumen/', '/share/opencode-lumen/')
            old.write_text(original); old.chmod(0o755)
            shutil.copy2(repo / 'bin/lumen-vision', legacy / 'lumen-vision')
            main = current.parent / 'agent-app/main.py'; main.parent.mkdir()
            main.write_text('import sys,json\nfrom pathlib import Path\n'
                            'assert Path(sys.argv[sys.argv.index("--file")+1]).read_bytes()==b"test-image"\n'
                            'print(json.dumps(sys.argv[1:]))\n')
            capture = current / 'lumen-region'
            capture.write_text('#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n'
                               'assert sys.argv[1]=="--screen" and len(sys.argv)==3\nPath(sys.argv[2]).write_bytes(b"test-image")\n')
            capture.chmod(0o755)
            with patch.dict(os.environ, {'XDG_DATA_HOME':str(data), 'XDG_CONFIG_HOME':str(root/'config')}), \
                 patch('pathlib.Path.home', return_value=root):
                self.assertEqual(migrate_launchers(current), [str(old)])
                self.assertEqual(migrate_launchers(current), [])
                result = subprocess.run([str(legacy / 'lumen-vision'), 'screen'],
                    env=os.environ | {'PATH':str(current)+':'+os.environ['PATH'], 'LUMEN_VISION_PROMPT':'Bild mit Leerzeichen erklären'},
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                arguments = json.loads(result.stdout)
                self.assertIn('--prompt=Bild mit Leerzeichen erklären', arguments)
                self.assertFalse(Path(arguments[arguments.index('--file')+1]).exists())
                self.assertEqual(old.with_name('lumen-agent-app.pre-lumen').read_text(), original)
                old.write_text('#!/bin/sh\necho custom-launcher\n')
                self.assertEqual(migrate_launchers(current), [])
                self.assertIn('custom-launcher', old.read_text())

    def test_old_screen_command_follows_the_installed_picker(self):
        import os
        import subprocess
        from unittest.mock import patch
        from lumen_migrate import migrate_vision_launchers
        fixture = Path(__file__).resolve().parents[1]/'tests/desktop/fixtures/legacy-vision.sh'
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            old = home/'.local/bin/lumen-vision'
            old.parent.mkdir(parents=True)
            original = fixture.read_bytes()
            old.write_bytes(original)
            old.chmod(0o755)
            installed = home/"Lumen's install"/'bin'
            installed.mkdir(parents=True)
            for name in ('lumen-vision', 'lumen-region'):
                tool = installed/name
                tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
                tool.chmod(0o755)
            with patch.dict(os.environ, {'XDG_DATA_HOME': str(home/'data')}), patch.object(Path, 'home', return_value=home):
                self.assertEqual(migrate_vision_launchers(installed), [str(old)])
                self.assertEqual(migrate_vision_launchers(installed), [])
                self.assertEqual(old.with_name('lumen-vision.pre-lumen').read_bytes(), original)
                self.assertEqual(subprocess.check_output([old, 'screen', 'two words'], text=True), 'screen\ntwo words\n')
                old.write_bytes(original + b'# custom\n')
                self.assertEqual(migrate_vision_launchers(installed), [])
                old.unlink()
                old.symlink_to(fixture)
                self.assertEqual(migrate_vision_launchers(installed), [])
                self.assertTrue(old.is_symlink())

    def test_region_launcher_attaches_only_completed_captures(self):
        import os
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = root / 'lumen-vision'
            shutil.copy2(Path(__file__).resolve().parents[1] / 'bin/lumen-vision', launcher)
            region = root / 'lumen-region'
            region.write_text('#!/bin/sh\nprintf "%s" "$1" > "$QA/target"\n'
                              'test ! -e "$1" || exit 9\n'
                              'printf fixture > "$1"\nexit "$RESULT"\n')
            recipient = root / 'lumen-agent-app'
            recipient.write_text('#!/bin/sh\ntest "$1" = --file && cp "$2" "$QA/received"\n')
            for script in (region, recipient):
                script.chmod(0o755)
            for result, expected_status in ((2, 0), (1, 1), (0, 0)):
                with self.subTest(result=result):
                    completed = subprocess.run([str(launcher), 'region'],
                        env=os.environ | {'QA': tmp, 'TMPDIR': tmp, 'RESULT': str(result)}, timeout=5)
                    self.assertEqual(completed.returncode, expected_status)
                    path = Path((root / 'target').read_text())
                    self.assertFalse(path.parent.exists())
                    self.assertEqual((root / 'received').exists(), result == 0)
            self.assertEqual((root / 'received').read_bytes(), b'fixture')

    def test_upgrade_ignores_virtual_legacy_package_provider(self):
        from subprocess import CompletedProcess
        from unittest.mock import patch
        import lumen_upgrade
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(lumen_upgrade, 'STATE', Path(tmp) / 'upgrade.json'), \
             patch.object(lumen_upgrade, 'run', return_value=CompletedProcess([], 0, 'lumen\n')), \
             patch.object(lumen_upgrade, 'copy_missing') as copy:
            lumen_upgrade.before()
        copy.assert_not_called()

    def test_quit_runs_shutdown_slots_before_deleting_windows(self):
        import os
        import subprocess
        script = """
from app import create_app
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget
app = create_app()
window = QWidget()
timer = QTimer(window)
timer.start(100)
app.aboutToQuit.connect(lambda: timer.stop())
window.show()
QTimer.singleShot(0, app.quit)
app.exec()
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, '-c', script],
                                    cwd=Path(__file__).resolve().parent,
                                    env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'XDG_CONFIG_HOME': tmp},
                                    capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_persistent_tasks_changes_and_conflict_safe_undo(self):
        from lumen_store import Store
        from lumen_actions import execute, undo
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); work = root / 'work'; work.mkdir()
            store = Store(root / 'state')
            task = store.create_task('Bericht', directory=str(work), roots=[str(work)],
                                     steps=[{'action': 'write', 'path': str(work / 'result.md'), 'text': 'Ergebnis'}])
            self.assertEqual(Store(root / 'state').task(task)['title'], 'Bericht')
            with self.assertRaises(PermissionError):
                execute(store, task, store.task(task)['steps'][0])
            store.update_task(task, approved=True, status='running')
            execute(store, task, store.task(task)['steps'][0])
            self.assertEqual((work / 'result.md').read_text(), 'Ergebnis')
            change = store.changes(task)[0]
            (work / 'result.md').write_text('Extern geändert')
            with self.assertRaises(ValueError): undo(store, change['id'])
            self.assertEqual((work / 'result.md').read_text(), 'Extern geändert')
            (work / 'result.md').write_text('Ergebnis')
            (work / 'result.md').chmod(0o644)
            with self.assertRaises(ValueError): undo(store, change['id'])
            (work / 'result.md').chmod(0o600)
            undo(store, change['id'])
            self.assertFalse((work / 'result.md').exists())
            store.update_task(task, status='cancelled')
            with self.assertRaises(PermissionError): execute(store, task, store.task(task)['steps'][0])
            store.update_task(task, status='running')
            lease = store.acquire(task)
            store.recover()
            self.assertEqual(store.task(task)['status'], 'running')
            import os
            os.close(lease)
            Store(root / 'state').recover()
            self.assertEqual(store.task(task)['status'], 'interrupted')
            with self.assertRaises(PermissionError):
                execute(store, task, {'action': 'write', 'path': str(root / 'outside'), 'text': 'x'})
            (work / 'escape').symlink_to(root, target_is_directory=True)
            with self.assertRaises((PermissionError, OSError)):
                execute(store, task, {'action': 'write', 'path': str(work / 'escape' / 'outside'), 'text': 'x'})

    def test_knowledge_roots_and_memories(self):
        from lumen_store import Store
        from lumen_knowledge import index_root, search
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); shared = root / 'shared'; shared.mkdir()
            (shared / 'invoice.txt').write_text('Rechnung Monitor 500 Franken')
            (shared / 'passwords.txt').write_text('Monitor geheim')
            (shared / '.secret.txt').write_text('Monitor Passwort')
            (root / 'private.txt').write_text('Monitor Geheimnis')
            (shared / 'escape.txt').symlink_to(root / 'private.txt')
            store = Store(root / 'state')
            index_root(store, str(shared))
            rows = search(store, 'Monitor')
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['path'], str(shared / 'invoice.txt'))
            self.assertIn('Rechnung', rows[0]['snippet'])
            memory = store.save_memory('Schreibtisch', 'Monitor links', source='Von mir')
            self.assertEqual(store.memories()[0]['id'], memory)
            store.delete_memory(memory)
            store.remove_root(str(shared / '..' / 'shared'))
            self.assertEqual(search(store, 'Monitor'), [])
            self.assertEqual(store.memories(), [])

    def test_migration_preserves_originals_newer_files_and_symlinks(self):
        from lumen_migrate import copy_missing
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); old=root/'old';new=root/'new';old.mkdir();new.mkdir()
            (old/'report.md').write_text('old');(old/'missing.md').write_text('keep')
            (new/'report.md').write_text('new');(old/'link').symlink_to(root);(old/'latest').symlink_to(old/'missing.md')
            copy_missing(old,new);copy_missing(old,new)
            self.assertEqual((new/'report.md').read_text(),'new')
            self.assertEqual((new/'missing.md').read_text(),'keep')
            self.assertEqual((new/'latest').read_text(),'keep')
            self.assertTrue((old/'missing.md').exists());self.assertFalse((new/'link').exists())
            import os
            from unittest.mock import patch
            from lumen_migrate import migrate_launchers
            data=root/'data';(data/'applications').mkdir(parents=True)
            launcher=data/'applications/lumen.desktop'
            launcher.write_text('[Desktop Entry]\nName=Mein Lumen\nExec='+str(data/'opencode-lumen/bin/lumen-agent-app')+'\n')
            with patch.dict(os.environ, {'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(root/'config')}), patch('pathlib.Path.home', return_value=root):
                self.assertEqual(migrate_launchers('/usr/bin'), [str(launcher)])
                self.assertEqual(migrate_launchers('/usr/bin'), [])
            self.assertIn('Name=Mein Lumen',launcher.read_text())
            self.assertIn('Exec=/usr/bin/lumen-agent-app',launcher.read_text())
            self.assertTrue(launcher.with_name('lumen.desktop.pre-lumen').exists())
            files_launcher=data/'applications/lumen-files.desktop'
            files_launcher.write_text('[Desktop Entry]\nName=Lumen — Dateien\nName[en]=Lumen — Files\nExec=/usr/bin/lumen-files %u\nStartupWMClass=Lumen\nComment=Meine Dateien\n')
            with patch.dict(os.environ, {'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(root/'config')}), patch('pathlib.Path.home', return_value=root):
                self.assertEqual(migrate_launchers('/usr/bin'), [str(files_launcher)])
                self.assertEqual(migrate_launchers('/usr/bin'), [])
            self.assertIn('Name=Lumen Files\n', files_launcher.read_text())
            self.assertIn('Name[en]=Lumen Files\n', files_launcher.read_text())
            self.assertIn('StartupWMClass=lumen-files\n', files_launcher.read_text())
            self.assertIn('Comment=Meine Dateien\n', files_launcher.read_text())
            applet=data/'plasma/plasmoids/org.lumen.agent/contents/ui/main.qml'
            applet.parent.mkdir(parents=True)
            applet.write_text('onClicked: root.expanded = !root.expanded\n// Meine Anpassung\n')
            with patch.dict(os.environ, {'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(root/'config')}), patch('pathlib.Path.home', return_value=root):
                self.assertEqual(migrate_launchers('/usr/bin'), [])
                self.assertEqual(migrate_launchers('/usr/bin'), [])
            self.assertEqual(applet.read_text(), 'onClicked: root.expanded = !root.expanded\n// Meine Anpassung\n')
            wrapper = root / '.local/bin/lumen-files'; wrapper.parent.mkdir(parents=True)
            wrapper.write_text('#!/bin/sh\nexec "' + str(data / 'opencode-lumen/bin/lumen-files') + '" "$@"\n')
            wrapper.chmod(0o755)
            with patch.dict(os.environ, {'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(root/'config')}), patch('pathlib.Path.home', return_value=root):
                self.assertEqual(migrate_launchers('/usr/bin'), [str(wrapper)])
                self.assertEqual(migrate_launchers('/usr/bin'), [])
            self.assertEqual(wrapper.read_text(), '#!/bin/sh\nexec "/usr/bin/lumen-files" "$@"\n')
            self.assertEqual(wrapper.stat().st_mode & 0o777, 0o755)
            self.assertIn('opencode-lumen', wrapper.with_name(wrapper.name + '.pre-lumen').read_text())



class LumenIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import create_app
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or create_app()

    def test_native_pages_workflow_and_result(self):
        import importlib.util
        import os
        import time
        from unittest.mock import patch
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtTest import QTest
        spec = importlib.util.spec_from_file_location('lumen_desktop_test', Path(__file__).resolve().parents[1] / 'agent-app/main.py')
        desktop = importlib.util.module_from_spec(spec); spec.loader.exec_module(desktop)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}), patch('lumen_detail_routes.launch'):
            settings = QSettings(tmp + '/desktop.ini', QSettings.IniFormat)
            with patch.object(desktop, 'QSettings', return_value=settings): window = desktop.LumenWindow(tmp, file_settings=QSettings(tmp+'/files.ini', QSettings.IniFormat))
            window.chat.backend.refresh_sessions = lambda *, overview=False: None
            try:
                window.show()
                for index in range(8): window.show_page(index); QTest.qWait(15)
                # Files is its own window, hosted by Lumen.
                self.assertEqual(window.file_window.lumen_host, window)
                space = window.task_controller
                space.store.set_setting('modelPolicy', {'gpu_limit': 100, 'pause_on_activity': False})
                space.store.create_task('Bericht', directory=tmp, roots=[tmp], steps=[{'action': 'write', 'path': tmp+'/bericht.md', 'text': 'Prüfung bestanden'}], approved=True, status='queued')
                space.start_process([str(Path(__file__).with_name('lumen_tasks.py')), '--tick'])
                deadline = time.monotonic()+10
                while space.processes and time.monotonic() < deadline: QTest.qWait(20)
                self.assertFalse(space.processes)
                self.assertEqual(Path(tmp+'/bericht.md').read_text(), 'Prüfung bestanden')
                self.assertEqual(space.store.tasks()[0]['status'], 'completed')
                space.refresh_tasks(); self.assertTrue(space.close_task.isEnabled())
                completed_id = space.store.tasks()[0]['id']
                from wissen_data import activate
                activate(space.store);space.select_task(completed_id);space.task_to_knowledge()
                deadline=time.monotonic()+5
                while space.knowledge_job and time.monotonic()<deadline:QTest.qWait(20)
                self.assertIsNone(space.knowledge_job)
                self.assertIn(completed_id,space.store.memories()[0]['source'])
                space.close_task.click(); self.assertEqual(space.tasks.count(), 0)
                self.assertFalse(space.close_task.isEnabled())
                self.assertEqual(space.store.task(completed_id)['status'], 'completed')
                space.show_closed.setChecked(True)
                self.assertEqual([space.tasks.item(i).data(Qt.UserRole) for i in range(space.tasks.count()) if space.tasks.item(i).data(Qt.UserRole)], [completed_id])
                cancelled_id = space.store.create_task('Abgebrochener Auftrag', directory=tmp, status='cancelled')
                space.select_task(cancelled_id)
                self.assertTrue(space.close_task.isEnabled())
                self.assertEqual(space.close_task.text(), 'Löschen')
                space.close_task.click(); self.assertEqual(space.tasks.count(), 0)
                self.assertEqual(space.store.task(cancelled_id)['status'], 'cancelled')
                self.assertIn('Prüfung bestanden', Path(tmp+'/bericht.md').read_text())
                self.assertFalse(window.chat.backend.busy)
            finally:
                window.close(); window.deleteLater(); QTest.qWait(30)

    def test_failed_page_assertion_does_not_start_detached_apps(self):
        from unittest.mock import patch
        # Native page checks must not leave standalone apps behind when an assertion aborts.
        with patch('lumen_detail_routes.QProcess.startDetached',side_effect=AssertionError('Unexpected detached app')), \
             patch.object(self,'assertEqual',side_effect=AssertionError('Synthetic page assertion')):
            with self.assertRaisesRegex(AssertionError,'Synthetic page assertion'):
                self.test_native_pages_workflow_and_result()

    def test_local_policy_blocks_prompt_before_remote_submission(self):
        import os
        from unittest.mock import patch
        from assistant_backend import OpenCodeBackend
        from lumen_store import Store
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp+'/state'}):
            Store().set_setting('modelPolicy', {'privacy':'local','local_model':'remote/model','timeout_seconds':60})
            import json, threading, time
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            from PySide6.QtTest import QTest
            calls = []; failed = []
            class Engine(BaseHTTPRequestHandler):
                def log_message(self, *_): pass
                def do_GET(self): self.answer()
                def do_POST(self): self.answer()
                def answer(self):
                    path = self.path.split('?')[0]; calls.append((self.command, path))
                    data = {'provider': {'remote': {'options': {'baseURL': 'https://example.com'}}}} if path == '/config' else \
                        {'providers': [{'id': 'remote', 'models': {'model': {}}}]} if path == '/config/providers' else {}
                    raw = json.dumps(data).encode(); self.send_response(200)
                    self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw)))
                    self.end_headers(); self.wfile.write(raw)
            server = ThreadingHTTPServer(('127.0.0.1', 0), Engine)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
            # The service checks the local-only policy before any session or prompt exists.
            backend = OpenCodeBackend(tmp, server_url=f'http://127.0.0.1:{server.server_port}')
            backend.failed.connect(failed.append)
            backend.send('Privat bleiben')
            deadline = time.monotonic() + 8
            while not failed and time.monotonic() < deadline: QTest.qWait(10)
            self.assertIn('Loopback', failed[0])
            self.assertFalse(any(method == 'POST' for method, path in calls))
            self.assertFalse(backend.busy); backend.shutdown()


if __name__ == '__main__':
    unittest.main()
