"""Opening a Store converts nothing in an older database and refuses a newer one."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lumen_store import Store
import lumen_history
import lumen_transfers


class StoreOpenTest(unittest.TestCase):
    def snapshot(self, directory):
        with sqlite3.connect(Path(directory) / 'lumen.sqlite3') as db:
            return dict(db.execute('SELECT key,CAST(value AS BLOB) FROM settings')), db.execute('PRAGMA user_version').fetchone()[0]

    def test_an_older_database_keeps_its_rows_and_its_version(self):
        with tempfile.TemporaryDirectory() as directory:
            Store(directory)
            ticket = '{"id": "' + 'a' * 32 + '", "status": "paused", "created": 1, "updated": 1}'
            entry = '{"id": "' + 'b' * 32 + '", "created": 2, "title": "x"}'
            seed = {'workplace/transfer/' + 'a' * 32: ticket, 'workplace/history/' + 'b' * 32: entry, 'memory/revision': '7'}
            with sqlite3.connect(Path(directory) / 'lumen.sqlite3') as db:
                db.executemany('INSERT INTO settings VALUES (?,?)', seed.items()); db.execute('PRAGMA user_version=2')
            store = Store(directory)
            self.assertEqual(self.snapshot(directory), ({key: value.encode() for key, value in seed.items()}, 2))
            self.assertEqual(lumen_transfers.tickets(store), [])
            self.assertEqual(lumen_history.entries(store), [])

    def test_a_newer_database_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            Store(directory)
            with sqlite3.connect(Path(directory) / 'lumen.sqlite3') as db: db.execute('PRAGMA user_version=4')
            with self.assertRaises(ValueError): Store(directory)


if __name__ == '__main__':
    unittest.main()
