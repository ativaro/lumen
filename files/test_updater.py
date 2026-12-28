"""Updater contracts with a synthetic Git remote; no real installation/network."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import updater_data as updater

DISCOVER = updater.component_definitions


class UpdateCommandTest(unittest.TestCase):
    def test_code_one_preserves_stage_and_safe_reason_only(self):
        with patch.dict(os.environ, LUMEN_LANGUAGE='de'), patch.object(updater, 'tr', side_effect=lambda s,*a:s.format(*a)):
            for stream in ('stdout', 'stderr'):
                script = "import sys; print('An installation is already running. PRIVATE-MARKER', file=sys."+stream+"); sys.exit(1)"
                with self.subTest(stream=stream), self.assertRaises(RuntimeError) as failed:
                    updater.run([updater.sys.executable, '-c', script], step='Benutzerinstallation')
                message = str(failed.exception)
                self.assertIn('Benutzerinstallation', message)
                self.assertIn('Code 1', message)
                self.assertIn('Eine andere Installation läuft', message)
                self.assertNotIn('PRIVATE-MARKER', message)

    def test_missing_makepkg_dependencies_name_packages_and_command(self):
        script = ("echo 'Missing dependencies: libnm>=1.40 rust' >&2; "
                  "echo '/private/path' >&2; exit 8")
        with self.assertRaises(RuntimeError) as failed:
            updater.run(['sh', '-c', script], step='Systempaket bauen')
        self.assertIn('libnm>=1.40', str(failed.exception))
        self.assertIn('sudo pacman -S --needed -- libnm rust', str(failed.exception))
        self.assertNotIn('/private/path', str(failed.exception))

    def test_package_build_checks_all_declared_dependencies_before_build(self):
        import shutil
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root/'packaging/arch'
            package.mkdir(parents=True)
            for name in ('PKGBUILD', 'build-package.sh'):
                shutil.copy2(repo/'packaging/arch'/name, package/name)
            shutil.copy2(repo/'packaging/source-identity.py', root/'packaging')
            for args in (['init', '-q'], ['remote', 'add', 'origin', 'https://example.test/lumen.git'],
                         ['add', '.'], ['-c','user.name=Test','-c','user.email=test@example.test',
                                        'commit','-qm','Synthetic package']):
                subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)
            with tempfile.TemporaryDirectory() as commands:
                commands = Path(commands)
                pacman = commands/'pacman'
                pacman.write_text(r"""#!/bin/sh
[ "$1" = '-T' ] || exit 1
printf '%s\n' "$@" > "$0.args"
printf 'libnm>=1.40\nrust>=1.92\n'
exit 127
""")
                pacman.chmod(0o755)
                makepkg = commands/'makepkg'
                makepkg.write_text('#!/bin/sh\ntouch "$0.called"\nexit 1\n')
                makepkg.chmod(0o755)
                with self.assertRaises(RuntimeError) as failed:
                    updater.run(['bash', str(package/'build-package.sh')], cwd=root,
                                env={'PATH': str(commands)+':/usr/bin'}, step='Systempaket bauen')
                self.assertIn('sudo pacman -S --needed -- libnm rust', str(failed.exception))
                required = (commands/'pacman.args').read_text().splitlines()
                self.assertIn('libnm>=1.40', required)
                self.assertIn('rust>=1.92', required)
                self.assertFalse((commands/'makepkg.called').exists())

    def test_unknown_output_is_private_and_success_returns_stdout_only(self):
        with self.assertRaises(RuntimeError) as failed:
            updater.run(['sh', '-c', 'echo PRIVATE-MARKER >&2; exit 42'], step='Flatpak')
        self.assertIn('Flatpak', str(failed.exception))
        self.assertIn('42', str(failed.exception))
        self.assertNotIn('PRIVATE-MARKER', str(failed.exception))
        self.assertEqual(updater.run(['sh', '-c', 'echo progress >&2; echo revision']), 'revision')

    def test_background_update_displays_worker_reason_on_this_pc(self):
        import lumen_connect
        from lumen_i18n import tr
        cases = [
            ({"error": "Testgrund"}, "Testgrund", True),
            ({"finished": True, "success": False, "message": "Baufehler"}, "Baufehler", False),
            ({"message": "Zwischenstand"}, tr('Der Update-Vorgang wurde mit Code {0} beendet.', 7), True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp)/'updater_data.py'
            with patch.object(lumen_connect, '__file__', str(Path(tmp)/'lumen_connect.py')):
                for event, reason, posts_notification in cases:
                    helper.write_text("import sys\nprint('private diagnostic')\nprint(" +
                                      repr(json.dumps(event)) + ")\nsys.exit(7)\n")
                    with self.subTest(event=event), patch('lumen_notifications.announce') as announce:
                        operation = "update-apply" if "finished" in event else "update-check"
                        with self.assertRaises(ValueError) as failed:
                            lumen_connect.management_result(dict(operation=operation, revision='b'*40))
                        self.assertEqual(str(failed.exception), reason)
                        self.assertEqual(announce.called, posts_notification)
                        if posts_notification:
                            self.assertEqual(announce.call_args.args[3], reason)


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory());self.root=Path(self.temp)
        self.enterContext(patch.dict(os.environ,{'XDG_DATA_HOME':str(self.root/'data'), 'XDG_STATE_HOME':str(self.root/'state'), 'XDG_CACHE_HOME':str(self.root/'cache')}))
        self.repo=self.root/'remote';self.repo.mkdir()
        self.git('init','-b','main');self.git('config','user.email','test@example.test');self.git('config','user.name','Test')
        (self.repo/'files').mkdir();(self.repo/'files/lumen_setup.py').write_text('# synthetic installer\n')
        self.git('add','.');self.git('commit','-m','Synthetic update')
        self.revision=self.git('rev-parse','HEAD')
        self.enterContext(patch.object(updater,'REMOTE',str(self.repo)))
        self.events=[];self.enterContext(patch.object(updater,'report',side_effect=lambda **event:self.events.append(event)))
        self.install=updater.data_root();(self.install/'files').mkdir(parents=True)
        (self.install/'files/app.py').write_text('old app');(self.install/'personal.txt').write_text('private')
        self.enterContext(patch.object(updater,'installations',return_value=[self.install]))
        self.enterContext(patch.object(updater,'component_definitions',return_value=[('engine','Engine','Test engine',True,['files/lumen_setup.py'])]))

    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.repo),*args],stderr=subprocess.DEVNULL,text=True).strip()

    def test_check_does_not_install_and_dirty_or_stale_source_is_refused(self):
        with patch.object(updater,'install_bundle') as install:
            plan=updater.check();install.assert_not_called()
        self.assertEqual(plan['revision'],self.revision)
        self.assertTrue(all(row['pending'] for row in plan['rows']))
        self.assertEqual((self.install/'personal.txt').read_text(),'private')
        self.assertEqual((self.install/'files/app.py').read_text(),'old app')
        self.assertEqual(updater.read_json(updater.state_root()/'components.json'),{})
        (updater.source_root()/'files/lumen_setup.py').write_text('local change')
        with self.assertRaises(ValueError):updater.check()
        with patch.object(updater,'install_bundle') as install:
            with self.assertRaises(ValueError):updater.apply(self.revision,['lumen'])
            install.assert_not_called()

    def commit(self,message):
        self.git('add','-A');self.git('commit','-m',message);return self.git('rev-parse','HEAD')

    def add_component(self):
        (self.repo/'x').mkdir();(self.repo/'x/.gitignore').write_text('build/\n');(self.repo/'x/main.c').write_text('int main;')
        return self.commit('Add x')

    def clone_status(self):
        return updater.run(['git','status','--porcelain'],cwd=updater.source_root())

    def test_whats_new_is_the_release_text_in_the_persons_language_and_not_commit_titles(self):
        (self.repo/'packaging').mkdir()
        (self.repo/'packaging/desktop-release.json').write_text(json.dumps(
            dict(version='1.2.0-999', changes=['Neu eins', 'New one', 'Neu zwei', 'New two'])))
        self.git('add','.');self.git('commit','-m','Internal commit title')
        for language, text in (('de','Neu eins\n\nNeu zwei'), ('en','New one\n\nNew two')):
            with patch.object(updater,'language',return_value=language,create=True):
                plan=updater.check()
            self.assertEqual((plan['version'],plan['notes']),('1.2.0-999',text))

    def test_untracked_leftovers_in_the_clone_never_block_check_and_apply(self):
        updater.check();source=updater.source_root()
        (source/'native/old/target/debug').mkdir(parents=True);(source/'native/old/target/debug/out.o').write_text('built')
        (source/'stray.txt').write_text('stray')
        (source/'native/nested').mkdir();subprocess.run(['git','init','-q',str(source/'native/nested')],check=True)
        self.assertTrue(self.clone_status())
        self.assertEqual(updater.check()['revision'],self.revision)
        for leftover in ('native/old','stray.txt','native/nested'):self.assertFalse((source/leftover).exists(),leftover)
        self.assertEqual(self.clone_status(),'')
        with patch.object(updater,'install_bundle') as install:
            self.assertTrue(updater.apply(self.revision,['lumen']));install.assert_called_once()

    def test_a_removed_component_leaves_no_untracked_build_folder_behind(self):
        self.add_component();updater.check();source=updater.source_root()
        (source/'x/build').mkdir();(source/'x/build/obj.o').write_text('built')
        self.assertEqual(self.clone_status(),'')
        self.git('rm','-rq','x');removed=self.commit('Remove x')
        self.assertEqual(updater.check()['revision'],removed)
        self.assertFalse((source/'x').exists());self.assertEqual(self.clone_status(),'')
        self.assertEqual(updater.check()['revision'],removed)

    def test_ignored_build_folders_of_the_current_revision_stay(self):
        self.add_component();updater.check();source=updater.source_root()
        (source/'x/build').mkdir();(source/'x/build/obj.o').write_text('built')
        (self.repo/'files/other.py').write_text('# next');newer=self.commit('Next')
        self.assertEqual(updater.check()['revision'],newer)
        self.assertEqual((source/'x/build/obj.o').read_text(),'built');self.assertEqual(self.clone_status(),'')

    def test_changed_files_halt_with_the_folder_and_nothing_is_deleted(self):
        updater.check();source=updater.source_root()
        (source/'files/lumen_setup.py').write_text('local change');(source/'stray.txt').write_text('stray')
        with self.assertRaises(ValueError) as halted:updater.check()
        self.assertIn(str(source),str(halted.exception));self.assertNotIn('\n',str(halted.exception))
        self.assertEqual((source/'files/lumen_setup.py').read_text(),'local change')
        self.assertEqual((source/'stray.txt').read_text(),'stray')

    def test_unreadable_index_is_replaced_and_original_is_preserved(self):
        updater.check()
        source = updater.source_root()
        (source/'.git/index').write_bytes(b'broken')
        (source/'personal.txt').write_text('keep')
        self.assertEqual(updater.check()['revision'], self.revision)
        self.assertFalse((source/'personal.txt').exists())
        self.assertEqual([p.read_text() for p in source.parent.rglob('personal.txt')], ['keep'])
        with patch.object(updater, 'install_bundle') as install:
            self.assertTrue(updater.apply(self.revision, ['lumen']))
            install.assert_called_once()

    def test_cache_without_git_is_preserved_when_clone_fails_and_on_retry(self):
        source = updater.source_root()
        source.mkdir(parents=True)
        (source/'note').write_text('keep')
        offline = self.repo.with_name('offline')
        self.repo.rename(offline)
        with self.assertRaises(RuntimeError):
            updater.check()
        self.assertEqual((source/'note').read_text(), 'keep')
        offline.rename(self.repo)
        self.assertEqual(updater.check()['revision'], self.revision)
        self.assertEqual([p.read_text() for p in source.parent.rglob('note')], ['keep'])
        self.assertFalse((source/'note').exists())

    def test_offline_remote_keeps_healthy_cache_for_retry(self):
        updater.check()
        source = updater.source_root()
        old_inode = source.stat().st_ino
        offline = self.repo.with_name('offline')
        self.repo.rename(offline)
        with self.assertRaises((ValueError, RuntimeError)) as failed:
            updater.check()
        self.assertIn(updater.tr('Die Update-Quelle wurde nicht gefunden oder der Git-Zugriff fehlt. Prüfe die gespeicherte Quelle.'), str(failed.exception))
        offline.rename(self.repo)
        self.assertEqual(updater.check()['revision'], self.revision)
        self.assertEqual(source.stat().st_ino, old_inode)
        self.assertEqual(list(source.parent.iterdir()), [source])

    def test_another_source_halts_with_the_folder(self):
        updater.check();source=updater.source_root()
        updater.run(['git','remote','set-url','origin','https://forge.example.test/other.git'],cwd=source)
        with self.assertRaises(ValueError) as halted:updater.check()
        self.assertIn(str(source),str(halted.exception))

    def test_apply_uses_checked_revision_records_success_and_preserves_data(self):
        updater.check();real_run=updater.run;calls=[]
        def run(args,**kwargs):
            if args[0]=='git':return real_run(args,**kwargs)
            calls.append(args);return ''
        def install(source,revision):
            self.assertEqual(revision,self.revision)
            updater.save_json(self.install/'install.json',dict(revision=revision))
        with patch.object(updater,'run',side_effect=run),patch.object(updater,'install_bundle',side_effect=install):
            self.assertTrue(updater.apply(self.revision,['lumen','engine']))
        self.assertEqual(calls[0][-1],'engine')
        self.assertEqual((self.install/'personal.txt').read_text(),'private')
        # The mock installer recorded success but never created the executable.
        self.assertTrue(next(row for row in updater.check()['rows'] if row['id']=='engine')['pending'])
        with patch('lumen_service.engine_package',return_value={'repair':False}):
            plan=updater.check()
        self.assertFalse(any(row['pending'] for row in plan['rows'] if not row['optional']))
        self.assertTrue(self.events[-2]['message'])

    def test_an_update_ordered_from_the_server_brings_a_new_engine_along(self):
        import lumen_connect
        helper=self.root/'updater_data.py';ordered=self.root/'ordered.json'
        helper.write_text(f"import json,sys\nopen({str(ordered)!r},'w').write(json.dumps(sys.argv[1:]))\n")
        with patch.object(lumen_connect,'__file__',str(self.root/'lumen_connect.py')):
            lumen_connect.management_result(dict(operation='update-apply',revision=self.revision))
        self.assertEqual(json.loads(ordered.read_text()),['apply','--revision',self.revision])
        real_run=updater.run;ran=[]
        def run(args,**kwargs):
            if args[0]=='git':return real_run(args,**kwargs)
            ran.append(args[-1]);return ''
        with patch.object(updater,'run',side_effect=run),patch.object(updater,'install_bundle') as install, \
                patch('lumen_service.engine_package',return_value={'repair':False}):
            updater.check();self.assertTrue(updater.apply(self.revision,[]))
            self.assertEqual(ran,['engine'])
            updater.check();self.assertTrue(updater.apply(self.revision,[]))  # the same engine: Lumen alone
            self.assertEqual(ran,['engine']);self.assertEqual(install.call_count,2)

    def test_failed_bundle_stops_dependencies_and_never_marks_success(self):
        updater.check()
        with patch.object(updater,'install_bundle',side_effect=RuntimeError('test failure')):
            self.assertFalse(updater.apply(self.revision,['lumen','engine']))
        self.assertFalse(self.events[-1]['success'])
        self.assertIn('test failure', self.events[-1]['message'])
        self.assertEqual(updater.read_json(updater.state_root()/'components.json'),{})
        self.assertFalse(any(e.get('component')=='engine' for e in self.events))
        with self.assertRaises(ValueError):updater.apply('f'*40,['lumen'])
        with self.assertRaises(ValueError):updater.apply(self.revision,['engine'])
        with self.assertRaises(ValueError):updater.apply(self.revision,['unknown'])

    def test_bundle_updates_system_and_user_without_resetting_desktop(self):
        source=updater.source_root();source.mkdir(parents=True)
        package=source/'packaging/arch/lumen-test-any.pkg.tar.zst';package.parent.mkdir(parents=True);package.touch()
        def result(args,**kwargs):return str(package) if args[:2]==['makepkg','--packagelist'] else ''
        system=self.root/'system'
        with patch.object(updater,'SYSTEM_ROOT',system), patch.object(updater,'installations',return_value=[system,self.install]), patch.object(updater,'run',side_effect=result) as run:
            updater.install_bundle(source,'f'*40)
        calls=[call.args[0] for call in run.call_args_list]
        self.assertIn(['pkexec','pacman','-U','--noconfirm',str(package)],calls)
        self.assertIn([str(source/'bin/lumen-desktop-setup'),'--refresh-decoration'],calls)
        self.assertIn(['bash',str(source/'install.sh'),'--no-mcp'],calls)
        self.assertFalse(any('--desktop' in args for args in calls))
        self.assertEqual(run.call_args.kwargs['env']['PREFIX'],str(self.install))

    def test_install_source_identity_and_credential_rejection(self):
        self.assertEqual(updater.source_url(), str(self.repo))
        url = 'https://forge.example.test/team/lumen.git'
        updater.save_json(self.install/'install.json', dict(source_url=url))
        self.assertEqual(updater.source_url(), url)
        for bad in ('https://user:secret@forge.example.test/lumen.git',
                    'http://forge.example.test/lumen.git',
                    'https://forge.example.test/lumen.git?token=test', 42):
            updater.save_json(self.install/'install.json', dict(source_url=bad))
            with self.assertRaises(ValueError): updater.source_url()
        updater.save_json(self.install/'install.json', dict(source_url=url))
        with patch.object(updater, 'installations', return_value=[self.install, self.root/'legacy']):
            with self.assertRaises(ValueError): updater.source_url()

    def test_official_installations_keep_their_recorded_source(self):
        for url in ('https://forgejo.example.invalid/tester/lumen.git', 'https://github.com/ativaro/lumen.git'):
            with self.subTest(source=url):
                updater.save_json(self.install/'install.json', dict(source_url=url))
                with patch.object(updater, 'REMOTE', 'https://github.com/ativaro/lumen.git'):
                    self.assertEqual(updater.source_url(), url)
                self.assertEqual(updater.read_json(self.install/'install.json')['source_url'], url)

    def test_mixed_official_installations_do_not_silently_change_channels(self):
        system = self.root/'system'
        updater.save_json(self.install/'install.json', dict(source_url='https://forgejo.example.invalid/tester/lumen.git'))
        updater.save_json(system/'install.json', dict(source_url='https://github.com/ativaro/lumen.git'))
        with patch.object(updater, 'REMOTE', 'https://github.com/ativaro/lumen.git'), \
                patch.object(updater, 'installations', return_value=[self.install, system]):
            with self.assertRaises(ValueError): updater.source_url()

    def test_origin_change_after_check_cannot_install(self):
        plan = updater.check()
        updater.save_json(self.install/'install.json', dict(source_url='https://forge.example.test/team/lumen.git'))
        with patch.object(updater, 'install_bundle') as install:
            with self.assertRaises(ValueError): updater.apply(plan['revision'], ['lumen'])
            install.assert_not_called()

    def test_engine_repair_is_pending_even_with_current_stamp_and_no_executable(self):
        history = updater.data_root().parent/'opencode/lumen-v2.db'
        history.parent.mkdir()
        history.write_bytes(b'history')
        with patch.dict(os.environ, {'LUMEN_OPENCODE_BIN':''}), patch.object(updater,'component_definitions', DISCOVER):
            plan=updater.check()
            row=next(item for item in plan['rows'] if item['id']=='engine')
            updater.save_json(updater.state_root()/'components.json',{'engine':row['fingerprint']})
            for old_present in (False, True):
                if old_present:
                    old=updater.data_root()/'engine/1.18.34/opencode'
                    old.parent.mkdir(parents=True)
                    old.write_bytes(b'old')
                result=next(item for item in updater.check()['rows'] if item['id']=='engine')
                self.assertTrue(result['pending'])
            self.assertEqual(history.read_bytes(),b'history')

    def test_a_new_engine_pin_marks_the_engine_while_the_installed_service_still_accepts_the_old_one(self):
        pin=self.repo/'native/service/src/engine.rs';pin.parent.mkdir(parents=True);pin.write_text('// pin 1\n')
        self.git('add','.');self.git('commit','-m','Synthetic pin')
        old=updater.data_root()/'engine/2.4.6/opencode';old.parent.mkdir(parents=True);old.write_bytes(b'old')
        def engine():return next(row for row in updater.check()['rows'] if row['id']=='engine')
        with patch.object(updater,'component_definitions',DISCOVER), patch('lumen_service.engine_package',return_value={'repair':False}):
            updater.save_json(updater.state_root()/'components.json',{'engine':engine()['fingerprint']})
            self.assertFalse(engine()['pending'])
            pin.write_text('// pin 2\n');self.git('commit','-am','Synthetic next pin')
            self.assertTrue(engine()['pending'])

    def test_optional_components_follow_installed_files(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(updater,'data_root',return_value=Path(tmp)),patch.object(updater.shutil,'which',return_value=None):
            root=Path(tmp)
            for rel in ('vision/env-v1/bin/python','speech/qwen-env/bin/python','vault-lab/bin/lumen-vault-lab','vault/restic-0.19.1'):
                p=root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.touch()
            found={row[0] for row in DISCOVER() if row[3]}
            self.assertTrue({'image-search','voice-multilingual'}<=found)
            self.assertFalse({'vault','native-vault'}&{row[0] for row in DISCOVER()})
            self.assertNotIn('voice',found)

    def test_setup_knows_every_component_the_updater_offers(self):
        setup=(Path(updater.__file__).parent/'lumen_setup.py').read_text()
        actions=re.search(r"add_argument\('action', choices=\((.*?)\)\)",setup).group(1)
        self.assertEqual([row[0] for row in DISCOVER() if row[0]!='qt' and f"'{row[0]}'" not in actions],[])

    def test_bundle_cannot_replace_a_native_topbar_with_an_older_helper(self):
        (self.install/'files/topbar_data.py').touch()
        with patch.object(updater,'run') as run:
            with self.assertRaises(ValueError):
                updater.install_bundle(self.repo,self.revision)
            run.assert_not_called()

    def test_official_channel_keeps_prior_cached_checkout_and_old_plans_separate(self):
        previous=Path(os.environ['XDG_CACHE_HOME'])/'lumen/updater/source'
        previous.mkdir(parents=True);(previous/'local-edit').write_text('keep')
        updater.save_json(self.install/'install.json',dict(source_url='https://forgejo.example.invalid/tester/lumen.git'))
        self.assertEqual(updater.source_url(),'https://forgejo.example.invalid/tester/lumen.git')
        source=updater.source_root()
        self.assertNotEqual(previous,source)
        updater.save_json(self.install/'install.json',dict(source_url='https://github.com/ativaro/lumen.git'))
        self.assertNotEqual(source,updater.source_root())
        self.assertEqual((previous/'local-edit').read_text(),'keep')

    def test_native_inbox_cannot_replace_installed_server_host(self):
        (self.install/'files/server_notes_app.py').touch()
        for name in ('server_notes_app','server_app_session','server_app_window','tools_app','tools_inbox'):
            (self.repo/'files'/f'{name}.py').touch()
        with patch.object(updater,'run') as run:
            with self.assertRaises(ValueError) as rejected:
                updater.install_bundle(self.repo,self.revision)
            self.assertEqual(str(rejected.exception), updater.tr('Dieses Update würde die Server-Apps Inbox oder Notes durch ältere Desktop-Apps ersetzen.'))
            run.assert_not_called()
            (self.repo/'files/tools_inbox.py').unlink()
            updater.install_bundle(self.repo,self.revision)
            self.assertEqual(run.call_args.args[0][:2],['bash',str(self.repo/'install.sh')])

    def test_native_topbar_bundle_checks_the_actual_helper_before_copying(self):
        (self.install/'files/topbar_data.py').touch()
        for name in ('topbar_data.py','topbar_activity.py','topbar_system.py','topbar_context.py','topbar_conversation.py'):
            (self.repo/'files'/name).touch()
        (self.repo/'native/topbar').mkdir(parents=True)
        (self.repo/'native/topbar/CMakeLists.txt').touch()
        (self.repo/'bin').mkdir();(self.repo/'bin/lumen-panel').touch()
        with patch.object(updater,'run',return_value='--snapshot') as run:
            with self.assertRaises(ValueError):
                updater.install_bundle(self.repo,self.revision)
            self.assertEqual(run.call_count,1)
        with patch.object(updater,'run',return_value='--bar-snapshot --system-topic --conversation --topbar-note') as run:
            updater.install_bundle(self.repo,self.revision)
            self.assertEqual(run.call_args_list[0].args[0], [str(self.repo/'bin/lumen-panel'),'--help'])
            self.assertEqual(run.call_args_list[1].args[0][:2], ['bash',str(self.repo/'install.sh')])

    def test_another_worker_cannot_check_or_install_during_an_update(self):
        import sys
        from PySide6.QtCore import QLockFile
        updater.state_root().mkdir(parents=True)
        lock=QLockFile(str(updater.state_root()/'worker.lock'));lock.setStaleLockTime(0)
        self.assertTrue(lock.tryLock(0))
        try:
            result=subprocess.run([sys.executable,updater.__file__,'check'],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,1)
            self.assertEqual(json.loads(result.stdout)['error'], updater.tr('Eine Update-Prüfung oder Installation läuft bereits.'))
            self.assertFalse((updater.state_root()/'plan.json').exists())
        finally:lock.unlock()

    def test_system_and_flatpak_only_run_when_selected(self):
        plan=updater.check()
        plan['rows']=[row for row in plan['rows'] if row['id'] not in ('system','flatpak')]
        plan['rows'] += [dict(id=key,title=key,optional=True,pending=True) for key in ('system','flatpak')]
        updater.save_json(updater.state_root()/'plan.json',plan)
        real_run=updater.run;commands=[]
        def run(args,**kwargs):
            if args[0]=='git':return real_run(args,**kwargs)
            commands.append(args);return ''
        with patch.object(updater,'run',side_effect=run),patch.object(updater,'install_bundle') as install:
            self.assertTrue(updater.apply(self.revision,['system','flatpak']))
            install.assert_not_called()
        self.assertEqual(commands,[['pkexec','pacman','-Syu','--ignore','lumen','--noconfirm'],['flatpak','update','--noninteractive','--assumeyes']])


class UpdaterUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import create_app
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or create_app()

    def test_failed_recheck_shows_reason_and_disables_previous_plan(self):
        import sys
        from updater_app import UpdaterPage
        page = UpdaterPage()
        try:
            page.set_plan(dict(revision='a'*40, rows=[
                dict(id='lumen',title='Lumen',detail='Apps',pending=True,optional=False)]))
            reason = 'Die Update-Quelle ist nicht erreichbar.'
            page.proc.start(sys.executable, ['-c', 'import sys; print(' + repr(json.dumps(dict(error=reason))) + '); sys.exit(1)'])
            self.assertTrue(page.proc.waitForFinished(3000))
            self.assertEqual(page.status.text(), reason)
            self.assertFalse(page.install_button.isEnabled())
            page.proc.start('/nonexistent/lumen-test-worker', [])
            self.assertFalse(page.proc.waitForStarted(3000))
            self.assertEqual(page.status.text(), updater.tr('Das Update-Programm konnte nicht gestartet werden.'))
            self.assertTrue(page.check_button.isEnabled())
        finally:
            page.close()
            page.deleteLater()

    def test_the_window_names_the_installed_version_and_the_offered_one(self):
        from updater_app import UpdaterPage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'install.json').write_text(json.dumps(dict(version='1.2.0-278')))
            with patch.object(updater,'installations',return_value=[root]):
                page=UpdaterPage()
                try:
                    self.assertIn('1.2.0-278',page.version.text())
                    page.set_plan(dict(revision='a'*40,version='1.2.0-279',notes='',rows=[]))
                    self.assertIn('1.2.0-278',page.version.text());self.assertIn('1.2.0-279',page.version.text())
                finally:
                    page.close();page.deleteLater()

    def test_selection_apply_and_close_guard(self):
        from updater_app import UpdaterWindow
        from PySide6.QtGui import QCloseEvent
        from PySide6.QtCore import QCoreApplication,QEvent
        window=UpdaterWindow()
        try:
            plan=dict(revision='a'*40,notes='Test update',rows=[
                dict(id='lumen',title='Lumen',detail='Apps',pending=True,optional=False),
                dict(id='engine',title='Engine',detail='Current',pending=False,optional=False),
                dict(id='system',title='Linux',detail='Optional',pending=True,optional=True)])
            window.set_plan(plan)
            self.assertTrue(window.rows['lumen'][0].isChecked())
            self.assertFalse(window.rows['system'][0].isChecked())
            self.assertFalse(window.rows['engine'][0].isEnabled())
            with patch.object(window,'start') as start:
                window.install_button.click()
                self.assertEqual(start.call_args.args,('apply',['--revision','a'*40,'--components','lumen']))
            window.running=True;event=QCloseEvent();window.closeEvent(event)
            self.assertFalse(event.isAccepted())
            window.running=False;window.closeEvent(event);self.assertTrue(event.isAccepted())
        finally:
            window.running=False;window.close();window.deleteLater()
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
