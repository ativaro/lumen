import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
api = runpy.run_path(str(ROOT / 'bin/lumen-files-integration'))
configure, key = api['configure'], api['KEY']


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.bin, self.data, self.config, self.state = (root / d for d in ('bin','data','config','state'))
        self.bin.mkdir()
        (self.bin/'lumen-file-integration').touch()
        (root/'desktop').symlink_to(ROOT/'desktop',target_is_directory=True)
        self.pref = self.config/'xdg-desktop-portal/kde-portals.conf'
        self.pref.parent.mkdir(parents=True)
        self.args = self.bin, self.data, self.config, self.state

    def test_only_changes_file_chooser_and_restores_edits(self):
        initial = f'[preferred]\ndefault=kde\n# keep\n{key}=custom\n'
        self.pref.write_text(initial)
        for _ in range(2):
            configure('enable', *self.args)
        self.assertIn(f'{key}=lumen;kde;', self.pref.read_text())
        self.pref.write_text(self.pref.read_text()+'another=gtk\n')
        configure('disable',*self.args)
        self.assertEqual(self.pref.read_text(),initial+'another=gtk\n')

    def test_inherits_generic_user_preferences_and_restores_absent_file(self):
        (self.pref.parent/'portals.conf').write_text('[preferred]\ndefault=kde\norg.freedesktop.impl.portal.Secret=kwallet\n')
        configure('enable',*self.args)
        self.assertIn('Secret=kwallet',self.pref.read_text())
        configure('disable',*self.args)
        self.assertFalse(self.pref.exists())

    def test_changing_folder_manager_releases_only_automatic_registration(self):
        initial = f'[preferred]\ndefault=kde\n{key}=kde\n'
        self.pref.write_text(initial)
        configure('auto', *self.args)
        configure('release-auto', *self.args)
        self.assertEqual(self.pref.read_text(), initial)
        self.assertFalse((self.state/'file-integration.disabled').exists())
        configure('auto', *self.args)
        configure('enable', *self.args)
        configure('auto', *self.args)
        configure('release-auto', *self.args)
        self.assertIn(api['VALUE'], self.pref.read_text())
        configure('disable', *self.args)
        configure('release-auto', *self.args)
        configure('auto', *self.args)
        self.assertEqual(self.pref.read_text(), initial)

    def test_legacy_registration_with_unknown_origin_is_kept(self):
        configure('auto', *self.args)
        receipt = self.state/'file-integration.json'
        legacy = json.loads(receipt.read_text())
        legacy.pop('followFolderDefault', None)
        receipt.write_text(json.dumps(legacy))
        configure('auto', *self.args)
        configure('release-auto', *self.args)
        self.assertIn(api['VALUE'], self.pref.read_text())
        self.assertTrue(receipt.exists())

    def test_releasing_after_a_custom_service_link_keeps_that_link_and_restores_the_rest(self):
        configure('auto', *self.args)
        services = self.data/'dbus-1/services'
        manager = services/api['MANAGER']
        other = self.config/'my-manager.service'
        other.write_text('new choice')
        manager.unlink()
        manager.symlink_to(other)
        configure('release-auto', *self.args)
        self.assertEqual(manager.readlink(), other)
        self.assertEqual(other.read_text(), 'new choice')
        self.assertFalse((services/api['CHOOSER']).exists())
        self.assertFalse(self.pref.exists())

    def test_automatic_installation_respects_opt_out_and_custom_choices(self):
        self.pref.write_text(f'[preferred]\n{key}=custom\n')
        configure('auto', *self.args)
        self.assertFalse((self.state/'file-integration.json').exists())
        configure('enable', *self.args)
        configure('disable', *self.args)
        self.pref.unlink()
        configure('auto', *self.args)
        self.assertFalse(self.pref.exists())
        configure('enable', *self.args)
        self.assertTrue(self.pref.exists())
        configure('remove', *self.args)
        self.assertFalse((self.state/'file-integration.disabled').exists())

    def interrupt_move(self):
        configure('enable', *self.args)
        moved = self.bin.parent/'new installation/bin'
        moved.mkdir(parents=True)
        (moved/'lumen-file-integration').touch()
        (moved.parent/'desktop').symlink_to(ROOT/'desktop', target_is_directory=True)
        manager = self.data/'dbus-1/services'/api['MANAGER']
        original = api['write']
        def fail_after_first_service(path, text):
            if path == manager:
                raise OSError('interrupted during relocation')
            original(path, text)
        with patch.dict(configure.__globals__, write=fail_after_first_service):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                configure('auto', moved, self.data, self.config, self.state)
        self.assertIn(str(self.bin) + '/', manager.read_text())
        chooser = manager.with_name(api['CHOOSER'])
        self.assertIn(str(moved) + '/', chooser.read_text())
        return moved, manager, chooser

    def test_interrupted_relocation_resumes_and_repeat_keeps_files_in_place(self):
        moved, manager, chooser = self.interrupt_move()
        args = moved, self.data, self.config, self.state
        configure('auto', *args)
        self.assertIn(str(moved) + '/', manager.read_text())
        receipt = self.state/'file-integration.json'
        self.assertFalse(json.loads(receipt.read_text())['installing'])
        watched = manager, chooser, receipt, self.pref
        before = [p.stat().st_ino for p in watched]
        configure('auto', *args)
        self.assertEqual([p.stat().st_ino for p in watched], before)

    def test_interrupted_relocation_can_return_to_previous_file_chooser(self):
        initial = f'[preferred]\ndefault=kde\n{key}=kde\n'
        self.pref.write_text(initial)
        moved, manager, chooser = self.interrupt_move()
        configure('disable', moved, self.data, self.config, self.state)
        self.assertFalse(manager.exists())
        self.assertFalse(chooser.exists())
        self.assertEqual(self.pref.read_text(), initial)

    def test_interrupted_relocation_keeps_an_independently_changed_manager(self):
        moved, manager, chooser = self.interrupt_move()
        manager.write_text('custom manager')
        configure('auto', moved, self.data, self.config, self.state)
        self.assertEqual(manager.read_text(), 'custom manager')
        self.assertTrue(json.loads((self.state/'file-integration.json').read_text())['installing'])
        configure('remove', moved, self.data, self.config, self.state)
        self.assertEqual(manager.read_text(), 'custom manager')
        self.assertFalse(chooser.exists())

    def test_respects_existing_other_manager_and_later_user_choice(self):
        p = self.data/'dbus-1/services/org.freedesktop.FileManager1.service'
        p.parent.mkdir(parents=True)
        p.write_text('custom')
        with self.assertRaises(ValueError):
            configure('enable',*self.args)
        self.assertEqual(p.read_text(),'custom')
        self.assertFalse(self.pref.exists())
        p.unlink()
        configure('enable',*self.args)
        self.pref.write_text(f'[preferred]\n{key}=gtk\n')
        configure('disable',*self.args)
        self.assertEqual(self.pref.read_text(),f'[preferred]\n{key}=gtk\n')


if __name__ == '__main__':
    unittest.main()
