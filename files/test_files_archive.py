import json
from pathlib import Path
import stat
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

from files_archive import export_selection
from lumen_jobs import Job
from lumen_office import program


class ZipWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'Test.zip'
        self.job = Job(lambda _: None)
        self.program = program()

    def preview(self):
        return json.loads(self.job.command([self.program, 'zip', 'list', str(self.path)]))

    def test_preview_and_selective_export(self):
        with ZipFile(self.path, 'w') as archive:
            archive.writestr('empty/', '')
            archive.writestr('nested/Text.txt', 'One')
            archive.writestr('Other.txt', 'Two')
        stamp = self.preview()['stamp']
        (self.root / 'Test').mkdir()
        (self.root / 'Test/keep').write_text('Original')
        folder = Path(export_selection(self.job, self.path, stamp, self.root, [0, 1]))
        self.assertEqual(folder.name, 'Test (2)')
        self.assertTrue((folder / 'empty').is_dir())
        self.assertEqual((folder / 'nested/Text.txt').read_text(), 'One')
        self.assertFalse((folder / 'Other.txt').exists())
        self.assertEqual((self.root / 'Test/keep').read_text(), 'Original')
        with ZipFile(self.path, 'a') as archive:
            archive.writestr('Late.txt', 'Late')
        with self.assertRaises(ValueError):
            export_selection(self.job, self.path, stamp, self.root, [1])
        self.assertFalse(list(self.root.glob('.lumen-unpack-*')))

    def test_paths_and_links_rejected(self):
        for name in ('../outside', '/absolute', 'nested/link'):
            with self.subTest(name=name):
                with ZipFile(self.path, 'w') as archive:
                    member = ZipInfo(name)
                    if name.endswith('link'):
                        member.create_system = 3
                        member.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(member, 'target')
                with self.assertRaises(ValueError):
                    self.preview()
