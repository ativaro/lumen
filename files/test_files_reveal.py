"""Regression coverage for network file-manager requests."""
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from files_reveal import entry_parts, normalize_place, place_member, resolve_desktop_location, show_folders, show_items, show_properties, validate_paths


class DesktopCollectionsTest(unittest.TestCase):
    def test_desktop_alias_uses_the_configured_directory_and_decodes_once(self):
        with patch('files_reveal.QStandardPaths.writableLocation', return_value='/home/test/Mein Tisch'):
            self.assertEqual(resolve_desktop_location('desktop:'), '/home/test/Mein Tisch')
            self.assertEqual(resolve_desktop_location('desktop:/Grün %231'), '/home/test/Mein Tisch/Grün #1')
            self.assertEqual(validate_paths(['desktop:Gr%C3%BCn%20%231', 'desktop:/A%252FB', '/tmp']),
                             ['/home/test/Mein Tisch/Grün #1', '/home/test/Mein Tisch/A%2FB', '/tmp'])
            for value in ('desktop://host/file', 'desktop:/a%2Fb', 'desktop:/%2e%2e/x',
                          'desktop:/a//b', 'desktop:/a%00b', 'desktop:/x?y', 'desktop:/x#y'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    validate_paths(['/tmp', value])

    def test_encoded_names_and_collection_roots(self):
        self.assertEqual(normalize_place('tags:'), 'tags:/')
        for value in ('recentlyused:/', 'recentlyused:/locations', 'recentlyused:/files', 'tags:/'):
            self.assertEqual(place_member(value), (value, ''))
        self.assertEqual(place_member('tags:/Gr%C3%BCn%20%231/A%252FB'), ('tags:/Gr%C3%BCn%20%231', 'A%2FB'))

    def test_validate_every_location_before_activating(self):
        for value in ('tags://other/a', 'tags:a', 'tags:/abc//def', 'tags:/x/%2e%2e', 'recentlyused:/a%2fb',
                      'tags:/bad%ff', 'tags:/a%00b', 'tags:/x?tag=a', 'tags:/a#b'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_paths(['/tmp/good', value], folders=True)

    def test_trash_names_are_decoded_once(self):
        self.assertEqual(place_member('trash:/0-Urlaub/Plan%20%231%25.txt'), ('trash:/0-Urlaub', 'Plan #1%.txt'))
        self.assertEqual(place_member('trash:/'), ('trash:/', ''))
        for url in ('trash:/file', 'trash:/0-..', 'trash:/0-', 'trash:/-1-foo', 'trash://host/0-x',
                    'trash:/1-name/%2F', 'trash:/1-name/%00', 'trash:/1-name//a'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_paths(['/tmp/local', url])

    def test_group_physical_and_virtual_selections(self):
        window = Mock()
        with patch('files_reveal.open_tabs') as tabs:
            show_items(window, ['tags:/A/one', '/tmp/local', 'tags:/B/one', 'tags:/A/two'])
            tabs.assert_called_once_with(window, {'/tmp': ['local']})
            self.assertEqual([c.args for c in window.open_desktop_place.call_args_list],
                             [('tags:/A', ['one', 'two']), ('tags:/B', ['one'])])
            window.open_desktop_place.reset_mock()
            show_folders(window, ['tags:/', 'recentlyused:/locations', 'tags:/'])
            self.assertEqual([c.args for c in window.open_desktop_place.call_args_list],
                             [('tags:/',), ('recentlyused:/locations',)])


class NetworkLocationsTest(unittest.TestCase):
    def test_decode_only_the_last_component_for_local_selection(self):
        self.assertEqual(entry_parts('davs://example.test/X%252FY/Gr%C3%BCn%20%231%25.txt'),
                         ('webdavs://example.test/X%252FY', 'Grün #1%.txt'))
        self.assertEqual(entry_parts('smb://server/share/folder/'), ('smb://server/share', 'folder'))
        self.assertEqual(entry_parts('sftp://server'), ('sftp://server/', ''))

    def test_invalid_network_items_reject_the_entire_request(self):
        for suffix in ['%2e%2e/secret', 'folder/a%2Fb', 'folder/%ff', 'folder/%00', 'file?secret=x']:
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                validate_paths(['/tmp/sample', 'sftp://example.test/' + suffix])
        with self.assertRaises(ValueError):
            validate_paths(['sftp://name:password@example.test/folder'])
        self.assertEqual(validate_paths(['trash:/'], folders=True), ['trash:/'])
        self.assertEqual(validate_paths(['trash:/']), ['trash:/'])

    def test_properties_wait_for_all_parents_and_report_failures(self):
        app = QApplication.instance() or QApplication([])
        window = QObject()
        window.show_properties = Mock()
        window.error = Mock()
        window.network = Mock(mounts={})
        opened = []

        class Mount(QObject):
            connected = Signal(str, str)
            failed = Signal(str)

            def __init__(self, parent):
                super().__init__(parent)
                self.mounts = {}
                opened.append(self)

            def mount(self, address):
                self.pending = address

            def finish(self, path):
                self.mounts[path] = self.pending
                self.connected.emit(self.pending, path)

        paths = ['/tmp/local', 'sftp://server/a/one', 'sftp://server/b/two', 'sftp://server/a/three']
        with patch('files_reveal.Network', Mount):
            for fail in (True, False):
                show_properties(window, paths)
                app.processEvents()
                net = opened[-1]
                self.assertEqual(net.pending, 'sftp://server/a')
                net.finish('/tmp/A')
                self.assertEqual(net.pending, 'sftp://server/b')
                window.show_properties.assert_not_called()
                if fail:
                    net.failed.emit('Unavailable')
                    QTest.qWait(10)
                    self.assertEqual(window.error.call_args.args[-1], 'Unavailable')
                    window.show_properties.assert_not_called()
                else:
                    net.finish('/tmp/B')
                    QTest.qWait(10)
                    window.show_properties.assert_called_once_with(
                        ['/tmp/local', '/tmp/A/one', '/tmp/B/two', '/tmp/A/three'])
