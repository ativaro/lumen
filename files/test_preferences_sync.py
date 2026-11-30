import tempfile
import unittest
from unittest.mock import patch
from lumen_store import Store
import preferences_sync as sync


class PreferencesTest(unittest.TestCase):
    def test_three_way_merge_conflicts_and_disable(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(temp)
            base=dict(language='de',appearance='glass')
            store.set_setting('sync/preferences',dict(enabled=True,scope='same',base=base))
            remote=dict(enabled=True,revision=2,profile=dict(language='en',appearance='glass'))
            with patch.object(sync.connector,'read_config',return_value={}),patch.object(sync,'scope',return_value='same'),patch.object(sync.connector,'request',return_value=remote) as request,patch.object(sync,'local',return_value=dict(language='de',appearance='graphite')),patch.object(sync,'apply') as apply:
                sync.synchronize(store)
                apply.assert_called_once_with(dict(language='en',appearance='graphite'))
                self.assertEqual(request.call_args.args[2]['revision'],2)
                store.set_setting('sync/preferences',dict(enabled=True,scope='same',base=base))
                remote['profile']=dict(language='de',appearance='midnight');apply.reset_mock()
                result=sync.synchronize(store)
                self.assertEqual(result['conflicts'],['appearance']);apply.assert_not_called()
                request.reset_mock();sync.configure(store,False);request.assert_not_called()
                self.assertFalse(store.setting('sync/preferences')['enabled'])

    def test_rejects_security_fields(self):
        with self.assertRaises(ValueError):sync.validate(dict(language='en',appearance='glass',token='no'))

    def test_frosted_stays_local_while_account_preferences_sync(self):
        local=dict(language='de',appearance='frosted')
        shared=dict(language='de',appearance='glass')
        remote=dict(enabled=False,revision=3,profile=shared)
        def exchange(config,path,data=None):
            if data:
                self.assertNotEqual(data['profile']['appearance'],'frosted')
                remote.update(data)
            return dict(remote)
        with tempfile.TemporaryDirectory() as temp, patch('sync_settings.prepare_connection',return_value={}), \
             patch.object(sync.connector,'read_config',return_value={}), patch.object(sync,'scope',return_value='same'), \
             patch.object(sync.connector,'request',side_effect=exchange), patch.object(sync,'local',return_value=local), \
             patch.object(sync,'apply') as apply:
            store=Store(temp)
            sync.configure(store,True)
            apply.assert_called_with(local)
            remote['profile']=dict(language='en',appearance='midnight')
            sync.synchronize(store)
            apply.assert_called_with(dict(language='en',appearance='frosted'))
            self.assertEqual(store.setting('sync/preferences')['base'],remote['profile'])
