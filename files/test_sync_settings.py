"""Only true local data synchronize; Server Notes are never replicated."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from lumen_store import Store
from lumen_i18n import tr
from wissen_data import Notebook
import lumen_connect as connector
import memory_sync
import sync_identity
import sync_settings as sync


class SettingsTest(unittest.TestCase):
    def test_binding_preserves_other_areas_without_reopening_old_notebook(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state')
            store.set_setting('knowledge/notebook',str(root/'missing-old-notebook'))
            store.set_setting('knowledge/background-sync',dict(enabled=True,root=str(root/'missing-old-notebook'),identity=[1,2],scope='old'))
            cfg=dict(server='https://test.invalid',device_id=str(uuid4()),token='synthetic')
            user=dict(id=str(uuid4()),device_id=cfg['device_id'])
            with patch.object(sync,'Store',return_value=store),patch.object(connector,'ROOT',root/'config'),patch.object(connector,'CONFIG',root/'config/connection.json'),patch.object(connector,'read_config',return_value=cfg),patch.object(connector,'request',return_value=user),patch('wissen_data.Notebook.__init__',side_effect=AssertionError('retired notebook')):
                prepared=sync.prepare_connection()
                aliases=prepared['sync_binding']['aliases']
                self.assertEqual(aliases, {sync_identity.key(["memory"]): memory_sync.connection_scope(cfg)})
                self.assertTrue(store.setting('knowledge/background-sync')['enabled'])
                self.assertFalse((root/'missing-old-notebook').exists())

    def test_old_note_toggle_cannot_reenable_replication_or_change_originals(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'state');book=Notebook(store,Path(temp)/'notes',create=True);note=book.create('Original','Keep me')
            with patch.object(sync,'Store',return_value=store),patch.object(sync,'prepare_connection') as prepare:
                for domain in ('notes','attachments','projects'):
                    self.assertEqual(sync.configure(domain,False),dict(enabled=False,reason='server_owned'))
                    with self.assertRaisesRegex(ValueError,'Lumen Server'):sync.configure(domain,True)
                prepare.assert_not_called()
            self.assertEqual(book.read(note['path']),note)

    def test_snapshot_has_no_note_replica_status_and_preserves_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(temp);store.set_setting('memory/sync-choice',dict(enabled=True,scope='m'))
            store.set_setting('memory/server-sync/m',dict(last_sync=1))
            with patch.object(sync,'Store',return_value=store),patch('drive_sync.read',return_value=dict(roots=[])),patch.object(connector,'read_config',side_effect=FileNotFoundError):
                result=sync.snapshot()
            self.assertNotIn('notes',result);self.assertNotIn('attachments',result);self.assertTrue(result['memory']['enabled'])
            self.assertEqual(set(result),{'memory','preferences','drive','server'})

    def test_an_outdated_pairing_says_to_reconnect_and_changes_nothing_local(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state');book=Notebook(store,root/'notes',create=True);note=book.create('Original','Keep me')
            choice=dict(enabled=True,scope='m',connection='c',protocol=2);store.set_setting('memory/sync-choice',choice)
            cfg=dict(server='https://test.invalid',device_id=str(uuid4()),token='synthetic',sync_binding=dict(version=1,identity={},aliases={}))
            roots=[dict(id='r',path=str(root/'folder'),enabled=True,folder=str(uuid4()),entries={})]
            with patch('lumen_i18n.language',return_value='de'),patch.object(sync,'Store',return_value=store), \
                 patch.object(connector,'ROOT',root/'config'),patch.object(connector,'CONFIG',root/'config/connection.json'), \
                 patch.object(connector,'read_config',return_value=cfg),patch.object(connector,'request',return_value=dict(id=str(uuid4()),device_id=cfg['device_id'])), \
                 patch.object(connector,'save_private') as save,patch('drive_sync.read',return_value=dict(roots=roots)), \
                 patch('lumen_notifications.report') as notify:
                page=sync.snapshot()
                self.assertRegex(page['notice'],'neu verbinden')
                self.assertRegex(page['drive'][0]['notice'],'neu verbinden')
                dialog=memory_sync.info(store)
                self.assertEqual((dialog['server'],dialog['notice']),(cfg['server'],page['notice']))
                with self.assertRaises(sync_identity.Outdated):sync.sync_now()
                self.assertIn(page['notice'],notify.call_args.args)
            save.assert_not_called()
            self.assertEqual(store.setting('memory/sync-choice'),choice)
            self.assertEqual(book.read(note['path']),note)

    def test_memory_choice_of_another_format_is_not_continued_and_says_so(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'state')
            cfg=dict(server='https://test.invalid',device_id=str(uuid4()),token='synthetic')
            user=dict(id=str(uuid4()),device_id=cfg['device_id'],name='Person',capabilities=['memory_sync'],sync_features=['memory_sync_v1'])
            with patch('lumen_i18n.language',return_value='de'),patch.object(connector,'read_config',return_value=cfg),patch.object(connector,'request',return_value=user):
                connection=memory_sync.connection_scope(cfg)
                old=dict(enabled=True,connection=connection,user_id=user['id'],scope='stored-under-another-key')
                store.set_setting('memory/sync-choice',old)
                self.assertNotEqual(memory_sync.binding(store,cfg,user)['scope'],old['scope'])
                dialog=memory_sync.info(store)
                self.assertFalse(dialog['enabled']);self.assertRegex(dialog['notice'],'neu einschalten')
                with self.assertRaises(ValueError):memory_sync.synchronize(store)
                self.assertEqual(store.setting('memory/sync-choice'),old)
                current=dict(memory_sync.binding(store,cfg,user),enabled=True,scope='kept')
                store.set_setting('memory/sync-choice',current)
                self.assertEqual(memory_sync.binding(store,cfg,user)['scope'],'kept')
                dialog=memory_sync.info(store)
                self.assertTrue(dialog['enabled']);self.assertNotIn('notice',dialog)

    def test_status_never_claims_old_success_is_current(self):
        self.assertEqual(sync.state_label(dict(enabled=True,last_sync=1)), tr('Wartet auf Abgleich'))
        self.assertEqual(sync.state_label(dict(enabled=False)), tr('Pausiert'))
        self.assertEqual(sync.state_label(dict(enabled=True,conflicts=1)), tr('Konflikt / neue Fassung prüfen'))
