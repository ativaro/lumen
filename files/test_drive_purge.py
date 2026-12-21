"""A confirmed permanent deletion must not stop unrelated Drive uploads."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import drive_sync as drive


class PurgedVersionTest(unittest.TestCase):
    def setUp(self):
        self.folder, self.device = str(uuid4()), str(uuid4())
        self.local = Path(self.enterContext(TemporaryDirectory()))
        info = self.local.stat()
        self.cache = dict(cursor="3:owner:21", files={}, folders={
            self.folder: dict(id=self.folder, name="Test", parent_id=None, can_write=True, trashed=False)
        })
        self.root = dict(id="root", path=str(self.local), folder=self.folder,
                         version=2, identity=[info.st_dev, info.st_ino], enabled=True,
                         device=self.device, entries={}, dirs={}, cache=self.cache, conflicts={})
        self.doc = self.local / "letter.txt"
        self.doc.write_bytes(b"original")
        item = drive.local.scan(self.root)[0][self.doc.name]
        self.root["scan"] = {self.doc.name: item}
        self.key, self.version = str(uuid4()), str(uuid4())
        self.root["entries"][self.key] = dict(
            path=self.doc.name, signature=None, base=dict(
                id=self.version, path=self.doc.name, hash=item["hash"], trashed=False, revision=2))
        self.enterContext(patch.object(drive, "refresh"))
        self.enterContext(patch.object(drive.lumen_connect, "request",
                                       return_value=dict(device_id=self.device, capabilities=["drive"])))
        self.proofs = []
        self.enterContext(patch.object(drive, "request", side_effect=self.confirm))
        self.upload = self.enterContext(patch.object(drive.transport, "upload", side_effect=self.publish))

    def confirm(self, config, path, body):
        self.assertEqual(path, "/changes")
        self.assertEqual(body, dict(cursor="3:owner:21", files=[self.version], folders=[]))
        self.proofs.append(body)
        return body

    def publish(self, config, root, staged, folder, request_id, digest, previous, progress, **options):
        self.assertIsNone(previous)
        self.assertEqual(folder, self.folder)
        self.assertNotIn(request_id, (self.key, self.version))
        identity = str(uuid4())
        options["remember"](identity)
        return dict(id=identity, family=identity, revision=1, name=options["filename"],
                    folder_id=folder, sha256=digest, trashed=False, current=True, can_write=True)

    def sync(self):
        drive.reconcile({}, self.root, lambda: None, lambda *_: None)

    def test_archive_once_and_continue(self):
        (self.local / "next.txt").write_bytes(b"other")
        self.sync()
        self.sync()
        self.assertNotIn(self.key, self.root["entries"])
        self.assertEqual(len(self.proofs), 1)
        self.assertEqual(self.upload.call_count, 1)
        self.assertFalse(self.doc.exists())
        self.assertEqual([p.read_bytes() for p in (self.local / ".lumen-drive/history").iterdir()], [b"original"])

    def test_rename_needs_a_choice_bound_to_the_current_content(self):
        moved = self.doc.rename(self.local / "edited.txt")
        self.sync()
        self.root["conflicts"][self.key]["choice"] = "local"
        moved.write_bytes(b"changed")
        self.sync()
        self.upload.assert_not_called()
        self.assertEqual(moved.read_bytes(), b"changed")
        self.root["conflicts"][self.key]["choice"] = "local"
        self.sync()
        self.sync()
        self.assertEqual(self.upload.call_count, 1)
        self.assertNotIn(self.key, self.root["entries"])

    def test_an_incomplete_reply_does_not_authorize_a_change(self):
        with patch.object(drive, "request", return_value=dict(cursor=self.cache["cursor"], files=[], folders=[])):
            with self.assertRaises(ValueError):
                self.sync()
        self.assertEqual(self.doc.read_bytes(), b"original")
        self.assertIn(self.key, self.root["entries"])
        self.upload.assert_not_called()
