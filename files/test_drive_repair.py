"""Restore an offline folder through two real pairing preparations and a normal sync."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import drive_sync as drive
import lumen_connect as connector
import sync_identity
import sync_settings
from lumen_i18n import tr


class DriveRepairTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.local = base / 'Offline'
        self.local.mkdir()
        self.enterContext(patch.object(drive, 'HOME', base / 'drive'))
        self.enterContext(patch.object(connector, 'ROOT', base / 'config'))
        self.enterContext(patch.object(connector, 'CONFIG', connector.ROOT / 'connection.json'))
        connector.ROOT.mkdir()
        self.user = dict(id=str(uuid4()), device_id=str(uuid4()), capabilities=['drive'])
        self.config = dict(server='https://example.invalid', device_id=self.user['device_id'], token='a' * 48)
        self.changes = []
        self.folder = str(uuid4())
        self.inventory = dict(files={}, folders={self.folder: dict(id=self.folder, name='Folder',
                              parent_id=None, trashed=False, can_write=True)}, cursor='first')
        self.enterContext(patch.object(connector, 'request', side_effect=self.server))
        self.enterContext(patch.object(drive, 'inventory', return_value=self.inventory))
        self.enterContext(patch('lumen_notifications.report'))
        self.write_connection()
        sync_settings.prepare_connection()
        self.root = drive.configure(self.local, self.folder)
        drive.synchronize(self.root['id'])

    def write_connection(self):
        connector.save_private(connector.CONFIG, json.dumps(self.config))

    def server(self, config, route, body=None):
        if route == '/bridge/me':
            return dict(self.user)
        if route.startswith('/bridge/drive/changes?'):
            return dict(cursor='current', items=[], folders=self.changes, more=False)
        if route == '/bridge/disconnect':
            return dict(ok=True, device_id=self.config['device_id'])
        self.fail('Unexpected request: ' + route)

    def restore(self, token):
        connector.disconnect(connector.read_config())
        self.config['token'] = token * 48
        self.write_connection()
        sync_settings.prepare_connection()

    def test_release_260_folder_survives_two_restores_without_resetting_its_checkpoint(self):
        state = drive.read()
        state['scope'] = drive.scope(self.config)  # The exact format written by 260.
        drive.save(state)
        self.changes = [dict(id=str(uuid4()), parent_id=self.folder, name='Neu', trashed=False, can_write=True)]
        for token in ('b', 'c'):
            self.restore(token)
            self.assertEqual(drive.read(), state)
            self.assertNotIn('notice', sync_settings.snapshot()['drive'][0])
            result = drive.synchronize(self.root['id'])
            root = result['roots'][0]
            self.assertEqual(root['id'], self.root['id'])
            self.assertEqual(root['cache']['cursor'], 'current')
            self.assertEqual(root['status'], tr('Synchronisiert'))
            self.assertTrue((self.local / 'Neu').is_dir())
            state = result

    def test_already_restored_with_release_260_uses_the_archived_pairing(self):
        state = drive.read()
        state['scope'] = drive.scope(self.config)
        drive.save(state)
        self.restore('b')
        connected = connector.read_config()
        connected['sync_binding']['aliases'][sync_identity.key(['drive'])] = drive.scope(self.config)
        connector.save_private(connector.CONFIG, json.dumps(connected))
        self.assertNotIn('notice', sync_settings.snapshot()['drive'][0])
        self.assertEqual(drive.synchronize()['roots'][0]['status'], tr('Synchronisiert'))
        self.restore('c')  # Saving the newer disconnected pairing must not lose the proof from 260.
        self.assertEqual(drive.synchronize()['roots'][0]['status'], tr('Synchronisiert'))

    def test_missing_archive_cannot_confirm_an_old_checkpoint(self):
        state = drive.read()
        state['scope'] = drive.scope(dict(self.config, token='earlier'))
        drive.save(state)
        archive = connector.ROOT / ('disconnected-' + self.user['device_id'] + '.json')
        self.assertFalse(archive.exists())
        self.assertTrue(sync_settings.snapshot()['drive'][0]['notice'])
        with self.assertRaises(ValueError):
            drive.synchronize()

    def test_other_server_with_same_account_and_device_cannot_take_over(self):
        self.config['server'] = 'https://different.invalid'
        self.restore('b')
        self.assertTrue(sync_settings.snapshot()['drive'][0]['notice'])
        with patch.object(drive, 'reconcile') as reconcile:
            with self.assertRaises(ValueError):
                drive.synchronize()
            reconcile.assert_not_called()

    def test_other_account_with_same_device_and_folder_cannot_take_over(self):
        state = drive.read()
        state['scope'] = drive.scope(self.config)
        drive.save(state)
        self.user['id'] = str(uuid4())
        self.restore('b')
        before = drive.read()
        row = sync_settings.snapshot()['drive'][0]
        self.assertEqual(row['status'], tr('Prüfung erforderlich'))
        self.assertTrue(row['notice'])
        with patch.object(drive, 'reconcile') as reconcile:
            with self.assertRaises(ValueError):
                drive.synchronize(self.root['id'])
            reconcile.assert_not_called()
        self.assertEqual(drive.read(), before)
