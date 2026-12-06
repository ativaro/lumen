import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QProgressDialog, QPushButton

from app import Window, create_app
from file_action_menu import entries
from files_zip_create import create_zip, zip_error
from lumen_i18n import tr
from lumen_jobs import Job


class ZipCreationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or create_app()

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / 'Team'
        self.folder.mkdir()
        (self.folder / 'Text.txt').write_text('Änderung')
        self.file = self.root / 'Plan.txt'
        self.file.write_text('Plan')
        self.paths = [str(self.file), str(self.folder)]
        self.target = self.root / 'Ergebnis.zip'
        self.enterContext(patch.dict(os.environ, LUMEN_DATA=str(self.root/'state'), LUMEN_TOOLS_DATA=str(self.root/'tools')))
        self.window = Window(str(self.root), QSettings(str(self.root/'prefs.ini'), QSettings.IniFormat))
        self.addCleanup(self.window.close)

    def action(self, paths):
        menu = self.window.build_context_menu(paths)
        return next((a for a, group in entries(menu) if a.text() == tr('ZIP-Archiv erstellen …')), None)

    def wait_job(self):
        for _ in range(500):
            if self.window.file_job is None:
                return
            QTest.qWait(10)
        self.fail('ZIP job did not finish')

    def test_local_menu_save_dialog_and_completed_archive(self):
        with patch('files_zip_create.choose_local_path', return_value='') as pick:
            self.action(self.paths).trigger()
            self.assertIsNone(self.window.file_job)
            self.assertEqual(pick.call_args.kwargs, dict(mode='save', default_suffix='zip', confirm_overwrite=False))
            self.assertEqual(Path(pick.call_args.args[2]).name, tr('Archiv.zip'))
        self.target.write_text('old')
        with patch('files_zip_create.choose_local_path', return_value=str(self.target)), patch.object(self.window, 'error') as error:
            self.action(self.paths).trigger()
            self.assertIsNotNone(self.window.file_job)
            self.wait_job()
            error.assert_not_called()
        actual = self.root / 'Ergebnis (2).zip'
        self.assertIn(str(actual), self.window.activity.text())
        self.assertEqual(self.target.read_text(), 'old')
        with ZipFile(actual) as archive:
            self.assertEqual(archive.read('Team/Text.txt').decode(), 'Änderung')
            self.assertEqual(archive.read('Plan.txt'), b'Plan')
        self.assertFalse(list(self.root.glob('.lumen-zip-*')))

    def test_menu_excludes_remote_background_and_any_mixed_source(self):
        self.assertIsNone(self.action([]))
        url = 'lumen-drive://file/00000000-0000-0000-0000-000000000001'
        self.window.drive.entries[url] = ('file',dict(name='Remote.pdf',can_write=False))
        self.assertIsNone(self.action([url]))
        self.window.network.mounts[str(self.folder)] = 'smb://host/team'
        self.assertIsNone(self.action(self.paths))
        self.assertIsNone(self.action([str(self.folder / 'Text.txt')]))
        self.assertIsNotNone(self.action([self.paths[0]]))

    def test_destination_inside_source_even_through_alias_never_starts_writer(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.folder, target_is_directory=True)
        with patch('files_zip_create.archive_command') as writer:
            for path in (self.folder, alias):
                with self.assertRaisesRegex(ValueError, tr('Wähle einen Zielordner außerhalb der ausgewählten Ordner.')):
                    create_zip(Job(None), self.paths, path / 'bad.zip', ())
            with self.assertRaises(ValueError):
                create_zip(Job(None), [str(self.file)], alias/'bad.zip', (str(self.folder),))
            writer.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [self.folder/'Text.txt'])

    def test_cancellation_removes_staged_data_and_allows_next_job(self):
        def hold(job, args, timeout):
            Path(args[1]).write_bytes(b'partial')
            if not job.cancelled.wait(5):
                raise AssertionError('no cancel')
            job.check()
        with patch('files_zip_create.archive_command', side_effect=hold), \
             patch('files_zip_create.choose_local_path', return_value=str(self.target)), \
             patch.object(self.window, 'error') as error:
            self.action(self.paths).trigger()
            dialog = self.window.findChild(QProgressDialog, 'zipCreateProgress')
            self.assertIsNotNone(dialog)
            for _ in range(100):
                if list(self.root.glob('.lumen-zip-*/archive.zip')):
                    break
                QTest.qWait(10)
            QTest.mouseClick(dialog.findChild(QPushButton), Qt.LeftButton)
            self.wait_job()
            error.assert_not_called()
        self.assertEqual(self.window.activity.text(), tr('Packen abgebrochen.'))
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.root.glob('.lumen-zip-*')))

    def test_late_collision_and_writer_failure_only_remove_our_stage(self):
        def compete(job, args, timeout):
            self.target.write_text('other process')
            Path(args[1]).write_bytes(b'complete')
        with patch('files_zip_create.archive_command', side_effect=compete):
            saved = Path(create_zip(Job(None), self.paths, self.target, ()))
        self.assertEqual(saved.read_bytes(), b'complete')
        self.assertEqual(self.target.read_text(), 'other process')
        def fail(job, args, timeout):
            Path(args[1]).write_bytes(b'partial')
            raise ValueError('prlimit: [zip-changed] private content')
        with patch('files_zip_create.archive_command', side_effect=fail):
            with self.assertRaises(ValueError) as caught:
                create_zip(Job(None), self.paths, self.target, ())
        self.assertEqual(str(caught.exception), zip_error('prlimit: [zip-changed]'))
        self.assertNotIn('private content', str(caught.exception))
        self.assertFalse(list(self.root.glob('.lumen-zip-*')))

    def test_replaced_destination_is_untouched_and_our_moved_stage_is_cleaned(self):
        dest = self.root / 'destination'
        dest.mkdir()
        original = self.root / 'moved'
        def replace_parent(job, args, timeout):
            stage = Path(args[1])
            stage.write_bytes(b'complete')
            dest.rename(original)
            dest.mkdir()
            (dest / stage.parent.name).mkdir()
            (dest / stage.parent.name / 'keep').write_text('foreign')
        with patch('files_zip_create.archive_command', side_effect=replace_parent), self.assertRaises(ValueError):
            create_zip(Job(None), self.paths, dest/'out.zip', ())
        self.assertFalse((dest/'out.zip').exists())
        self.assertEqual(list(original.iterdir()), [])
        self.assertEqual(next(dest.glob('.lumen-zip-*/keep')).read_text(), 'foreign')
