import unittest
from unittest.mock import Mock, patch

from files_reveal import normalize_place, validate_paths
from network_places import destination, detail, dispatch


class NetworkPlacesTest(unittest.TestCase):
    def test_nested_targets_decode_exactly_once(self):
        self.assertEqual(destination('webdavs://host/Projekt%20A', 'Plan%20%231%25.txt'),
                         ('server', 'webdavs://host/Projekt%20A/Plan%20%231%25.txt'))
        self.assertEqual(destination('file:///tmp', 'A%252FB'), ('file', '/tmp/A%2FB'))
        self.assertEqual(destination('mtp:/', 'Device/DCIM'), ('device', 'mtp:/Device/DCIM'))

    def test_validation_and_private_addresses(self):
        for url in ['remote:/bad%ff', 'remote:/a/%2e%2e', 'network:/a/b%2fc',
                    'remote://server/x', 'network:/a?query', 'remote:/a#fragment']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_paths(['/tmp', url])
        for target in ['sftp://u:p@host', 'smb://host/share/%2e%2e', 'exec:/bin/date',
                       'file://server/etc', 'smb://host/?secret=1']:
            with self.subTest(target=target), self.assertRaises(ValueError):
                destination(target)
        self.assertNotIn('account', detail({'target': 'sftp://account@host/share'}))
        self.assertEqual(normalize_place('remote:'), 'remote:/')

    def test_device_targets_keep_authority_and_encoded_filenames(self):
        target = 'kdeconnect://phone/Fotos/A%252FB%23%3F.txt'
        self.assertEqual(normalize_place(target), target)
        self.assertEqual(destination('kdeconnect://phone/Fotos', 'A%252FB%23%3F.txt'), ('device', target))
        self.assertEqual(destination('smb://host/share')[0], 'server')
        for key in ('afc', 'bluetooth', 'mtp', 'smb', 'kdeconnect'):
            self.assertEqual(normalize_place(key + ':/'), key + ':/')
        for value in ('kdeconnect://user@phone/path', 'mtp://phone:99/a', 'afc:/a%00b',
                      'bluetooth:/a%2fb', 'kdeconnect://phone/a/%2e%2e', 'mtp:/a?f'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_paths(['/tmp', value])

    def test_mixed_device_request_dispatches_once(self):
        window, receive = Mock(), Mock()
        phone = 'kdeconnect://phone/Fotos/A%23.txt'
        with patch('network_places.device_action') as view, patch('lumen_activation.present'):
            dispatch(window, [phone, '/tmp/doc'], 'items', receive)
            view.assert_called_once_with(window, 'items', [phone])
            receive.assert_called_once_with(window, ['/tmp/doc'])

    def test_mixed_invalid_bookmark_stops_before_open(self):
        window, action = Mock(), Mock()
        def listed(_w, _parent, _root, callback):
            callback({'good': {'id': 'good', 'target': 'sftp://host/share'}}, '')
        with patch('network_places.load', side_effect=listed):
            dispatch(window, ['/tmp', 'remote:/good/sub', 'remote:/missing'], 'folders', action)
        window.error.assert_called_once()
        action.assert_not_called()
