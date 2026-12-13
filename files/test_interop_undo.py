import tempfile
from pathlib import Path
import unittest
from tools_data import Library
from tools_ui import Job
from lumen_store import Store
from wissen_data import Notebook,activate
from interop_targets import apply
from interop_undo import undo

class UndoTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=Store(self.root/'state');activate(self.store)
        self.job=Job(lambda _:None)
        self.payload=dict(title='Incoming',text='Copied text',source_url='lumen://object/'+'a'*32)

    def transfer(self,action,**values):
        choice=dict(token='one',title='Incoming',mode='copy',**values)
        return apply(action,self.payload,choice,self.job,self.root,self.store)

    def test_new_record_archived_and_copied_assets_preserved(self):
        source=self.root/'source.txt';source.write_text('source stays')
        self.payload['paths']=[str(source)]
        result=self.transfer('household.add')
        undo('household.add','one',self.job,self.root,self.store)
        record=Library('household',self.root).get(result['id'])
        self.assertTrue(record['_archived']);self.assertEqual(source.read_text(),'source stays')
        self.assertTrue(Library('household',self.root).asset(record['attachments'][0]['asset']).exists())

    def test_saving_default_widget_fields_does_not_block_undo(self):
        result=self.transfer('household.add')
        library=Library('household',self.root)
        library.update(result['id'],provider='',model='',serial='',since='',until='',remind='')
        undo('household.add','one',self.job,self.root,self.store)
        self.assertTrue(library.get(result['id'])['_archived'])

    def test_retired_wissen_undo_preserves_original_and_receipt_history(self):
        from interop_undo import remember
        book=Notebook(self.store);note=book.create('Earlier note','Keep original')
        ref=dict(app='wissen',kind='note',id=note['path'],title=note['title'],locator=dict(root=str(book.root)))
        library=Library('wissen',self.root)
        with library.connect() as db:remember(db,'one',ref,None,dict(hash=note['hash']))
        with self.assertRaises(ValueError):undo('wissen.import','one',self.job,self.root,self.store)
        self.assertEqual(book.read(note['path'])['hash'],note['hash'])
        with library.connect() as db:self.assertEqual(db.execute('SELECT undone FROM interop_undo').fetchone()[0],0)

    def test_project_undo_checks_the_imported_item_itself(self):
        import hashlib
        import json
        from interop_undo import remember, snapshot
        library = Library('workbench', self.root)
        key = library.create('Projekt', questions=[])
        source = hashlib.sha256(b'0\0Frage').hexdigest()
        with library.connect() as db:
            before = snapshot(db, 'record', key)
            db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(dict(questions=[dict(text='Frage')])), key))
            db.execute('CREATE TABLE project_items(id, project, title, data, archived)')
            db.execute('CREATE TABLE project_migration(project, source)')
            data = dict(legacy_source=source, legacy_text='Frage', status='open')
            db.execute('INSERT INTO project_items VALUES (1, ?, ?, ?, 0)', (key, 'Bearbeitet', json.dumps(data)))
            db.execute('INSERT INTO project_migration VALUES (?, ?)', (key, source))
            remember(db, 'one', dict(kind='record', id=key), before, snapshot(db, 'record', key))
        with self.assertRaisesRegex(ValueError, 'bearbeitet'):
            undo('workbench.add', 'one', self.job, self.root)
        with library.connect() as db:
            self.assertEqual(db.execute('SELECT archived FROM project_items').fetchone()[0], 0)
            db.execute("UPDATE project_items SET title='Frage'")
        undo('workbench.add', 'one', self.job, self.root)
        self.assertEqual(library.get(key)['questions'], [])
        with library.connect() as db:
            self.assertEqual(db.execute('SELECT archived FROM project_items').fetchone()[0], 1)
            self.assertIsNone(db.execute('SELECT 1 FROM project_migration').fetchone())

    def test_local_task_removed_without_affecting_other_tasks(self):
        result=self.transfer('inbox.task')
        undo('inbox.task','one',self.job,self.root,self.store)
        with Library('inbox',self.root).connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)

if __name__=='__main__':unittest.main()
