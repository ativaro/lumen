"""Bindings of another format are refused: never run, migrated or rewritten."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import drive_sync as drive


class OutdatedTest(unittest.TestCase):
    def setUp(self):
        # The assertions name the German source text; do not depend on the language of the test machine.
        language = patch('lumen_i18n.language', return_value='de'); language.start(); self.addCleanup(language.stop)

    def roots(self):
        folder, pending = str(uuid4()), dict(request_id=str(uuid4()), staged='outgoing')
        return dict(
            whole_area=dict(folder=None, entries={'q': dict(pending=dict(pending))}),
            no_folder=dict(entries={}),
            # Complete and healthy under the previous format: it still has no marker and is not run.
            previous_format=dict(folder=folder, device=str(uuid4()), entries={'q': dict(request_id=str(uuid4()))}),
            queued_upload=dict(folder=folder, entries={'q': dict(pending=dict(pending))}),
            later_format=dict(version=3, folder=folder, entries={}),
        )

    def test_old_binding_is_refused_before_file_or_network_and_keeps_its_queue(self):
        for name, root in self.roots().items():
            with self.subTest(name):
                root.update(id=name, enabled=True); before = deepcopy(root); saved = []
                with patch.object(drive, 'request') as network, patch.object(drive.transport, 'upload') as upload, \
                     patch.object(drive.transport, 'request') as wire, patch.object(drive.local, 'directory') as local:
                    with self.assertRaisesRegex(ValueError, 'neu verbinden'):
                        drive.reconcile({}, root, lambda: saved.append(True), lambda *_: None)
                network.assert_not_called(); upload.assert_not_called(); wire.assert_not_called(); local.assert_not_called()
                self.assertTrue(saved); self.assertFalse(root['enabled'])
                self.assertEqual(root, dict(before, enabled=False))

    def test_old_binding_cannot_be_resumed_or_resolved_but_the_user_can_remove_it(self):
        for name, root in self.roots().items():
            with self.subTest(name):
                root.update(id=name, enabled=False, conflicts={'k': {}}); state = dict(scope='s', roots=[root]); before = deepcopy(state)
                with patch.object(drive, 'locked'), patch.object(drive, 'read', return_value=state), patch.object(drive, 'save') as save:
                    with self.assertRaisesRegex(ValueError, 'neu verbinden'): drive.toggle(name, True)
                    with self.assertRaisesRegex(ValueError, 'neu verbinden'): drive.choose(name, 'k', 'local')
                    save.assert_not_called(); self.assertEqual(state, before)
                    drive.toggle(name, remove=True)
                    save.assert_called_once_with(dict(scope='s', roots=[]))

    def test_current_binding_runs_and_is_not_rewritten(self):
        root = dict(version=2, folder=str(uuid4()), enabled=True,
                    entries={'new': dict(pending=dict(request_id=str(uuid4()), staged='new-outgoing'))})
        before = deepcopy(root); saved = []
        self.assertFalse(drive.outdated(root))
        with patch.object(drive.local, 'directory', side_effect=RuntimeError('file-boundary')), patch.object(drive, 'request') as network:
            with self.assertRaisesRegex(RuntimeError, 'file-boundary'): drive.reconcile({}, root, lambda: saved.append(True), lambda *_: None)
        network.assert_not_called(); self.assertFalse(saved); self.assertEqual(root, before)

    def test_a_folder_can_be_connected_again_after_the_connection_was_renewed(self):
        config = dict(server='https://test.invalid', token='renewed')
        folder = str(uuid4())
        cache = dict(files={}, folders={folder: dict(id=folder, name='Remote', parent_id=None, trashed=False, can_write=True)}, cursor='c')
        with tempfile.TemporaryDirectory() as temporary:
            chosen = Path(temporary) / 'chosen'; chosen.mkdir(); (chosen / 'Kept.txt').write_text('Local original')
            # The state of the earlier pairing after its bindings were removed.
            with patch.object(drive, 'HOME', Path(temporary) / 'drive'), patch.dict(os.environ, {
                     'LUMEN_DATA': temporary + '/state', 'LUMEN_TOOLS_DATA': temporary + '/tools'}), \
                 patch.object(drive.lumen_connect, 'read_config', return_value=config), \
                 patch.object(drive.lumen_connect, 'request', return_value=dict(capabilities=['drive'], device_id=str(uuid4()))), \
                 patch.object(drive, 'inventory', return_value=cache):
                drive.save(dict(scope='earlier-pairing', roots=[]))
                root = drive.configure(str(chosen), folder)
                self.assertFalse(drive.outdated(root))
                self.assertEqual(drive.read()['scope'], drive.scope(config))
                self.assertEqual((chosen / 'Kept.txt').read_text(), 'Local original')

    def test_addresses_name_no_area_and_old_area_addresses_are_invalid(self):
        old, folder, family = [str(uuid4()) for _ in range(3)]
        self.assertEqual(drive.parse_address(drive.location(folder)), ('folder', folder))
        self.assertEqual(drive.parse_address('lumen-drive:///file/' + family + '/sample'), ('file', family))
        self.assertEqual(drive.parse_address('lumen-drive://'), ('root', None))
        for bad in ['https://x', 'lumen-drive:///folder/not-a-uuid', drive.location(folder) + '?workspace=' + old,
                    'lumen-drive://' + old, 'lumen-drive://' + old + '/' + folder, 'lumen-drive://' + old + '/file/' + family + '/sample']:
            with self.assertRaises(ValueError): drive.parse_address(bad)

    def test_account_inventory_limit_includes_folders_on_last_page(self):
        page = dict(items=[], folders=[dict(id=str(i)) for i in range(100001)], cursor='known', next=None)
        with patch.object(drive, 'request', return_value=page), patch.object(drive, 'refresh') as refresh:
            with self.assertRaises(ValueError): drive.inventory({})
            refresh.assert_not_called()


if __name__ == '__main__': unittest.main()
