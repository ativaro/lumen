import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QSettings

from search_saved_places import SavedPlaces, saved_target


class SavedPlaceTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'Files.ini'
        self.settings = QSettings(str(self.store), QSettings.IniFormat)
        self.source = SavedPlaces(self.settings)

    def test_local_server_aliases_ranking_and_privacy(self):
        self.settings.setValue('favorites', ['/tmp/Design', '/tmp/Design notes', 'file:///tmp/Design',
                                             '/tmp/Report/Design history', '/tmp/Lesen #%'])
        self.settings.setValue('network_servers', ['sftp://alice@example.test:2222/Design/',
                                                  r'\\server\share', 'https://web.example.test/Documents'])
        self.assertEqual(self.source.matches('design'), [])
        self.assertTrue(self.source.refresh())
        self.assertFalse(self.source.refresh())
        results = self.source.matches('design')
        self.assertEqual(results[0]['title'], 'Design')
        self.assertEqual(len(results), 4)
        self.assertTrue(all(row['kind'] == 'place' and len(row['value']) == 64 for row in results))
        self.assertEqual(self.source.matches('alice'), [])
        server, = self.source.matches('example.test DESIGN')
        self.assertNotIn('alice', str(server))
        self.assertIn('sftp://example.test:2222/Design/', server['detail'])
        self.assertEqual(self.source.local_path(server['value']), '')
        self.assertEqual(self.source.local_path(results[0]['value']), '/tmp/Design')
        self.assertEqual(self.source.matches('design', limit=1), results[:1])
        self.assertFalse(self.source.matches(''))
        self.assertEqual(self.source.matches('server share')[0]['title'], 'share · server')
        self.assertIn('webdavs://', self.source.matches('web.example')[0]['detail'])
        self.assertEqual(self.source.watch_paths(), (self.store, self.store.parent))
        with patch('lumen_detail_routes.launch') as launch:
            self.source.activate(server['value'])
            launch.assert_called_once_with('lumen-files', ['--open-folders', 'sftp://alice@example.test:2222/Design/'])

    def test_invalid_legacy_values_cannot_leak_or_be_opened(self):
        local = [7, None, '', '../local', 'relative', '//host/data', 'file://host/etc', 'file:///tmp/a?token',
                 'file:///tmp/a%2Fb', 'file:///tmp/%2e%2e/hidden', '/tmp/../hidden', 'file:///tmp/%00name',
                 'file:///tmp/%ffname', 'file:///tmp/a%E2%80%AE', 'sftp://unsafe@server/path', '/evil\nname']
        remote = [False, None, 'javascript://host/path', 'file:///home/user', '/tmp/local', 'webdavs://safe/a?q=token',
                  'https://guest:secret@host/name', 'sftp://guest%3Asecret@host/hidden', 'smb://bad%0Auser@host/share',
                  'smb://host/a%2Fb', 'smb://host/a%0Db', 'smb://host/%2E%2E/test', 'smb://host/a%E2%80%AE',
                  'smb://host/share#hidden', 'nfs://host/%ff', 'sftp://guest:@host/']
        for key, values in [('favorites', local), ('network_servers', remote)]:
            for i, raw in enumerate(values):
                with self.subTest(key=key, index=i):
                    self.assertIsNone(saved_target(key, raw))
            self.settings.setValue(key, values)
        self.source.refresh()
        self.assertEqual(self.source.matches('safe'), [])
        with patch('lumen_detail_routes.launch') as launch:
            for attempted in ['smb://host/share', '/tmp/local', '0' * 64]:
                with self.assertRaises(ValueError):
                    self.source.activate(attempted)
            launch.assert_not_called()

    def test_matching_has_no_io_and_runs_without_an_online_server_or_mounted_folder(self):
        self.settings.setValue('favorites', ['/not-mounted/Offline folder'])
        self.settings.setValue('network_servers', ['smb://offline.invalid/Photos'])
        self.source.refresh()
        def unexpected(*args, **kwargs):
            self.fail('Typing tried to access settings, storage, a process or a network destination')
        for name in ['os.stat', 'os.lstat', 'subprocess.Popen', 'network.Network.mount',
                     'PySide6.QtCore.QProcess.startDetached', 'PySide6.QtCore.QSettings.value',
                     'PySide6.QtCore.QSettings.sync']:
            self.enterContext(patch(name, side_effect=unexpected))
        for count in range(1, len('offline') + 1):
            self.assertEqual(len(self.source.matches('offline'[:count])), 2)

    def test_click_reloads_source_and_rejects_replaced_location(self):
        self.settings.setValue('network_servers', ['sftp://one@host/share'])
        self.source.refresh()
        old, = self.source.matches('share')
        other = QSettings(str(self.store), QSettings.IniFormat)
        other.setValue('network_servers', ['sftp://two@host/share'])
        other.sync()
        with patch('lumen_detail_routes.launch') as launch:
            with self.assertRaises(ValueError):
                self.source.activate(old['value'])
            launch.assert_not_called()
            new, = self.source.matches('share')
            self.assertNotEqual(old['value'], new['value'])
            self.source.activate(new['value'])
            launch.assert_called_once_with('lumen-files', ['--open-folders', 'sftp://two@host/share'])
            other.remove('network_servers')
            other.sync()
            with self.assertRaises(ValueError):
                self.source.activate(new['value'])
            self.assertEqual(launch.call_count, 1)

    def test_shared_server_folder_identifies_each_account_and_collapses_slash_aliases(self):
        from lumen_i18n import tr
        default = 'sftp://nas.example.test/Team'
        guest = 'sftp://guest@nas.example.test/Team'
        personal = 'sftp://j%C3%B6rg@nas.example.test/Team'
        saved = [personal + '/', guest, personal, default]
        self.settings.setValue('network_servers', saved)
        self.source.refresh()
        base = 'Team · nas.example.test'
        rows = {row['title']: row for row in self.source.matches('Team')}
        guest_title = tr('Konto {account} · {title}', account='guest', title=base)
        personal_title = tr('Konto {account} · {title}', account='jörg', title=base)
        default_title = tr('Standardanmeldung · {title}', title=base)
        self.assertEqual(set(rows), {guest_title, personal_title, default_title})
        ids = {title: row['value'] for title, row in rows.items()}
        self.assertEqual(len(set(ids.values())), 3)
        for account in ('guest', 'jörg', 'j%C3%B6rg'):
            self.assertFalse(self.source.matches(account))
        self.settings.setValue('network_servers', list(reversed(saved)))
        self.source.refresh()
        self.assertEqual({row['title']: row['value'] for row in self.source.matches('Team')}, ids)
        with patch('lumen_detail_routes.launch') as launch:
            for title, target in ((personal_title, personal), (guest_title, guest), (default_title, default)):
                self.source.activate(ids[title])
                launch.assert_called_with('lumen-files', ['--open-folders', target])
            # Only the slash alias remains. It is still the very same saved account and folder.
            self.settings.setValue('network_servers', [personal + '/'])
            self.source.activate(ids[personal_title])
            launch.assert_called_with('lumen-files', ['--open-folders', personal + '/'])
            self.assertEqual(self.source.matches('Team')[0]['title'], base)
            # The other logins disappeared. Neither may silently fall back to the remaining account.
            launch.reset_mock()
            for title in (guest_title, default_title):
                with self.assertRaises(ValueError):
                    self.source.activate(ids[title])
            launch.assert_not_called()

    def test_older_single_favorite_and_safe_separate_argv(self):
        path = '/tmp/Files $(echo x); *.sh'
        self.settings.setValue('favorites', path)
        self.source.refresh()
        row, = self.source.matches('*.sh')
        with patch('lumen_detail_routes.launch') as launch:
            self.source.activate(row['value'])
            launch.assert_called_once_with('lumen-files', ['--open-folders', path])

    def test_unchanged_refresh_skips_parsing_and_an_invalid_source_can_be_repaired(self):
        self.settings.setValue('favorites', ['/team/source'])
        self.source.refresh()
        row, = self.source.matches('team')
        with patch('search_saved_places.saved_target', side_effect=AssertionError('unexpected reparse')):
            self.assertFalse(self.source.refresh())
        self.store.write_text('[General]\nfavorites=/unsafe/partial\nmalformed line\n')
        self.assertTrue(self.source.refresh())
        self.assertFalse(self.source.refresh())
        self.assertEqual(self.source.matches('partial'), [])
        with patch('lumen_detail_routes.launch') as launch, self.assertRaises(ValueError):
            self.source.activate(row['value'])
        launch.assert_not_called()
        self.store.write_text('[General]\nfavorites=/repaired/source\n')
        self.assertTrue(self.source.refresh())
        self.assertEqual(self.source.local_path(self.source.matches('repaired')[0]['value']), '/repaired/source')

    def test_files_keeps_saved_trailing_slash_and_unrelated_legacy_values(self):
        from app import Window
        original = ['sftp://user@host/folder/', 'sftp://host/old/../accepted', 23, 'invalid']
        self.settings.setValue('network_servers', original)
        window = SimpleNamespace(settings=self.settings, populate_places=lambda: None)
        window.saved_servers = lambda: Window.saved_servers(window)
        self.assertEqual(window.saved_servers(), original[:2])
        self.source.refresh()
        self.assertFalse(self.source.matches('accepted'))
        Window.remember_server(window, original[0])
        self.assertEqual(self.settings.value('network_servers'), original)
        Window.remember_server(window, 'smb://another/new')
        self.assertEqual(self.settings.value('network_servers'), original + ['smb://another/new'])
        self.assertEqual(window.saved_servers(), [*original[:2], 'smb://another/new'])


if __name__ == '__main__':
    unittest.main()
