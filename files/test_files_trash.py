"""Permanent deletion in the trash view: only confirmed entries, and no tool or conversation reaches it."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QListWidget, QPushButton, QTreeWidgetItem

import files_trash
from lumen_i18n import tr

ROOT = Path(__file__).resolve().parents[1]


def entry(name, kind='file'):
    return {'id': '0-' + name, 'path': '/home/someone/Plans/' + name, 'deleted': '2026-12-31T10:00:00',
            'kind': kind, 'size': 1}


class Process:
    def __init__(self, args):
        self.args = args

    def arguments(self):
        return self.args


class TrashDeletionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.entries = [entry('a.txt'), entry('b.txt'), entry('Ordner', 'folder')]
        self.calls = []

        def command(parent, args, callback, data=None):
            self.calls.append((args, callback, data))
            return Process(args)
        self.enterContext(patch.object(files_trash, 'trash_command', command))
        self.dialog = files_trash.TrashDialog(None)
        self.addCleanup(self.dialog.deleteLater)
        self.listed()
        self.dialog.show()

    def listed(self):
        args, callback, _ = self.calls.pop()
        self.assertEqual(args, ['list'])
        callback(0, json.dumps(self.entries).encode(), '')

    def confirmation(self):
        boxes = [box for box in self.dialog.findChildren(QDialog) if box.isVisible()]
        self.assertEqual(len(boxes), 1)
        return boxes[0]

    def select(self, name):
        for i in range(self.dialog.list.topLevelItemCount()):
            item = self.dialog.list.topLevelItem(i)
            item.setSelected(item.text(0) == name)

    def choose(self, box, label):
        next(b for b in box.findChildren(QDialogButtonBox)[0].buttons() if b.text() == tr(label)).click()
        self.app.processEvents()

    def names(self, box):
        listing = box.findChild(QListWidget)
        return sorted(listing.item(i).text() for i in range(listing.count()))

    def test_empty_asks_with_number_and_names_and_focuses_cancel(self):
        self.dialog.empty_trash.click()
        box = self.confirmation()
        self.assertEqual(self.names(box), ['Ordner', 'a.txt', 'b.txt'])
        texts = [label.text() for label in box.findChildren(QLabel)]
        self.assertIn(tr('{0} Einträge endgültig löschen?', 3), texts)
        self.assertIn(tr('Das lässt sich nicht zurücknehmen.'), texts)
        self.assertEqual(box.focusWidget().text(), tr('Abbrechen'))
        self.choose(box, 'Abbrechen')
        self.assertEqual(self.calls, [])

    def test_a_search_does_not_narrow_emptying_and_the_question_names_all(self):
        self.dialog.search.setText('b.txt')
        self.dialog.empty_trash.click()
        self.assertEqual(self.names(self.confirmation()), ['Ordner', 'a.txt', 'b.txt'])

    def test_only_the_confirmed_entries_are_sent(self):
        self.dialog.empty_trash.click()
        box = self.confirmation()
        late = QTreeWidgetItem(['late.txt'])
        late.setData(0, files_trash.Qt.UserRole, entry('late.txt'))
        self.dialog.list.addTopLevelItem(late)  # arrived while the question was open
        self.choose(box, 'Endgültig löschen')
        args, callback, data = self.calls.pop()
        self.assertEqual(args, ['delete'])
        self.assertEqual(sorted(row['id'] for row in json.loads(data)), ['0-Ordner', '0-a.txt', '0-b.txt'])
        self.assertEqual(set(json.loads(data)[0]), {'id', 'path', 'deleted'})

    def test_single_entry_and_what_stays_is_named(self):
        self.select('b.txt')
        self.dialog.delete.click()
        box = self.confirmation()
        self.assertEqual(self.names(box), ['b.txt'])
        self.choose(box, 'Endgültig löschen')
        args, callback, data = self.calls.pop()
        self.assertEqual([row['id'] for row in json.loads(data)], ['0-b.txt'])
        self.dialog.reject()  # closing would kill a running deletion
        self.assertTrue(self.dialog.isVisible())
        self.assertFalse(self.dialog.delete.isEnabled())
        self.assertFalse(self.dialog.empty_trash.isEnabled())
        callback(0, json.dumps(['0-b.txt']).encode(), '')
        self.listed()
        self.assertIn(tr('Nicht oder nur zum Teil gelöscht: {0}', 'b.txt'), self.dialog.status.text())
        self.assertIn(tr('Endgültig gelöscht: {0}', 0), self.dialog.status.text())

    def test_many_that_stay_are_counted_not_all_named(self):
        self.entries = [entry(f'{i}.txt') for i in range(9)]
        self.dialog.refresh()
        self.listed()
        self.dialog.empty_trash.click()
        self.choose(self.confirmation(), 'Endgültig löschen')
        self.calls.pop()[1](0, json.dumps([row['id'] for row in self.entries]).encode(), '')
        self.listed()
        self.assertIn(tr('Nicht oder nur zum Teil gelöscht: {0} und {1} weitere', '0.txt, 1.txt, 2.txt', 6), self.dialog.status.text())
        self.assertNotIn('8.txt', self.dialog.status.text())

    def test_the_files_window_stays_open_while_the_trash_works(self):
        from types import SimpleNamespace
        from PySide6.QtGui import QCloseEvent
        from app import Window
        said = []
        window = SimpleNamespace(devices=SimpleNamespace(action=None), findChildren=lambda kind: [self.dialog],
                                 activity=SimpleNamespace(setText=said.append))
        self.dialog.empty_trash.click()
        self.choose(self.confirmation(), 'Endgültig löschen')
        event = QCloseEvent()
        Window.closeEvent(window, event)
        self.assertFalse(event.isAccepted())
        self.assertEqual(said, [tr('Im Papierkorb wird noch gearbeitet. Bitte kurz warten.')])

    def test_interrupted_deletion_reads_the_list_again(self):
        self.dialog.empty_trash.click()
        self.choose(self.confirmation(), 'Endgültig löschen')
        self.calls.pop()[1](1, b'', 'crashed')
        self.entries = self.entries[:1]
        self.listed()
        self.assertEqual(self.dialog.list.topLevelItemCount(), 1)
        self.assertEqual(self.dialog.status.text(),
                         tr('Das Löschen wurde unterbrochen. Die Liste zeigt, was noch im Papierkorb ist.'))

    def test_no_deletion_inside_a_deleted_folder_or_of_an_empty_trash(self):
        self.dialog.visit('trash:/0-Ordner')
        self.assertFalse(self.dialog.empty_trash.isVisible())
        self.assertFalse(self.dialog.delete.isVisible())
        self.calls.pop()[1](0, json.dumps({'rows': [entry('inside')], 'omitted': 0}).encode(), '')
        self.select('inside')
        self.dialog.delete.click()
        self.dialog.empty_trash.click()
        self.assertEqual(self.calls, [])
        self.dialog.go_up()
        self.entries = []
        self.listed()
        self.assertFalse(self.dialog.empty_trash.isEnabled())

    def test_no_tool_and_no_conversation_reaches_the_deletion(self):
        """Only the window starts the trash helper, and only a click plus the confirmation deletes."""
        def users(word):
            found = set()
            for path in ROOT.rglob('*'):
                name = path.relative_to(ROOT).as_posix()
                if (name.startswith(('.', 'tests/', 'docs/')) or '__pycache__' in name or name.startswith('files/test_')
                        or path.suffix == '.pyc' or not path.is_file()):
                    continue
                if word in path.read_bytes():
                    found.add(name)
            return found
        self.assertEqual(users(b'lumen-trash'), {'files/files_trash.py', 'native/build-file-integration.sh',
                                                  'native/file-dialog/CMakeLists.txt'})
        # Who may open the view or read entry properties; neither of these deletes anything.
        self.assertEqual(users(b'files_trash'), {'files/app.py', 'files/files_reveal.py'})
        self.assertEqual(users(b'delete_entries') | users(b'ask_delete'), {'files/files_trash.py'})
        import lumen_mcp_tools
        self.assertEqual([name for name in lumen_mcp_tools.DEFINITIONS if 'trash' in name or 'purge' in name], [])


if __name__ == '__main__':
    unittest.main()
