"""Files uses its normal model/history for Drive; no popup or local-path fallback."""

import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
import lumen_transfers as transfers
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from PySide6.QtCore import QSettings, Qt, QItemSelectionModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from app import Window, create_app
import drive_browser as browser


@contextmanager
def clock(zone):
    """A desktop whose clock is not UTC."""
    try:
        with patch.dict(os.environ, TZ=zone):
            time.tzset()
            yield
    finally:
        time.tzset()


class DriveBrowserTest(unittest.TestCase):
    def test_first_page_is_shown_while_the_rest_of_the_inventory_is_loading(self):
        from threading import Event
        cfg = dict(server='https://example.invalid', token='test')
        folder, family = str(uuid4()), str(uuid4())
        waiting, resume = Event(), Event()
        pages = []

        def request(config, path, *args, **kwargs):
            if path == '/bridge/me':
                return dict(id='test')
            if 'inventory' in path:
                pages.append(path)
            if 'after=' in path:
                waiting.set()
                resume.wait(5)
            if 'inventory' in path and 'after=' not in path:
                return dict(items=[], folders=[dict(id=folder, name='Known', parent_id=None,
                                                    trashed=False)], next=family, cursor='start')
            return dict(items=[], folders=[], next=None, cursor='end', more=False)

        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(browser.lumen_connect, 'read_config', return_value=cfg),
              patch.object(browser.lumen_connect, 'request', side_effect=request)):
            w = Window(tmp, QSettings(tmp+'/settings.ini', QSettings.IniFormat))
            try:
                w.navigate(browser.ROOT)
                self.wait(waiting.is_set)
                self.app.processEvents()
                self.assertEqual(w.drive.model.rowCount(), 1)
                self.assertEqual(w.drive.model.item(0).text(), 'Known')
                w.open_path(browser.location(folder))
                self.assertEqual(len(w.drive.jobs), 1)
                self.assertEqual(len(pages), 2)
                self.assertTrue(all('limit=500' in path for path in pages), pages)
            finally:
                resume.set()
                self.wait(lambda: not w.drive.jobs)
                w.close()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or create_app()

    def start_transfer(self, store, value):
        transfers.execute(store, value['id'])
        transfers.update(store, value['id'], status='completed')

    def wait(self, predicate):
        end = time.monotonic() + 6
        while not predicate() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(predicate())

    @contextmanager
    def drive(self):
        """A Drive of one folder whose only file comes on the second inventory page; /changes tells nothing."""
        from threading import Event
        state = dict(token='one', folder=str(uuid4()), family=str(uuid4()), present=True, more=[],
                     broken=False, requests=[], block=Event())
        state['block'].set()

        def request(config, path, *args, **kwargs):
            if path == '/bridge/me':
                return dict(id='person', can_create=True)
            state['requests'].append(path)
            if state['broken']:
                raise OSError('offline')
            if 'after=' in path:
                state['block'].wait(5)
                item = dict(id=str(uuid4()), family=state['family'], name='Secret', size=1, mime='text/plain',
                            folder_id=state['folder'], trashed=False)
                return dict(items=[item] if state['present'] and config['token'] == 'one' else [],
                            folders=[], next=None, cursor='start')
            if 'inventory' in path:
                return dict(items=state['more'], cursor='start', next=state['family'], folders=[
                    dict(id=state['folder'], name='Folder', parent_id=None, trashed=False)])
            return dict(items=state['more'], folders=[], cursor='end', more=False)

        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(browser.lumen_connect, 'read_config',
                           side_effect=lambda: dict(server='https://example.invalid', token=state['token'])),
              patch.object(browser.lumen_connect, 'request', side_effect=request)):
            w = Window(tmp, QSettings(tmp+'/settings.ini', QSettings.IniFormat))
            w.error = self.fail
            try:
                yield w, state
            finally:
                state['block'].set()
                self.wait(lambda: not w.drive.jobs)
                w.close()

    def names(self, w):
        return [w.drive.model.item(n).text() for n in range(w.drive.model.rowCount())]

    def open(self, w, path):
        w.navigate(path)
        self.wait(lambda: not w.drive.jobs)

    def test_a_known_folder_opens_at_once_and_is_replaced_by_a_complete_inventory(self):
        with self.drive() as (w, state):
            folder = browser.location(state['folder'])
            self.open(w, browser.ROOT)
            state.update(present=False, requests=[])  # moved to the protected area elsewhere
            state['block'].clear()
            w.navigate(folder)
            self.assertEqual(self.names(w), ['Secret'])
            self.wait(lambda: any('after=' in path for path in state['requests']))
            QTest.qWait(50)
            self.assertEqual(self.names(w), ['Secret'], 'a first page must not stand in for a known listing')
            w.view.selectionModel().select(w.proxy.index(0, 0, w.view.rootIndex()),
                                           QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            with patch.object(w.drive, 'fetch') as fetch:
                w.drive.preview(w.selected_paths())
                fetch.assert_called_once()
            state['block'].set()
            self.wait(lambda: not w.drive.jobs)
            self.assertEqual(self.names(w), [])
            state['present'] = True
            self.open(w, folder)
            state['token'] = 'two'
            w.navigate(folder)
            self.assertEqual(self.names(w), [])
            self.wait(lambda: not w.drive.jobs)
            self.assertEqual(self.names(w), [])

    def test_a_refresh_keeps_the_selected_file(self):
        with self.drive() as (w, state):
            folder = browser.location(state['folder'])
            self.open(w, folder)
            other = dict(id=str(uuid4()), family=str(uuid4()), name='Elsewhere', size=1, mime='text/plain',
                         folder_id=None, trashed=False)
            beside = dict(other, id=str(uuid4()), family=str(uuid4()), name='Beside', folder_id=state['folder'])
            for more in ([other], [other, beside]):
                state['block'].clear()
                w.navigate(folder)
                row = w.proxy.mapFromSource(w.drive.model.index(self.names(w).index('Secret'), 0))
                w.view.selectionModel().select(row, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
                chosen = w.selected_paths()
                self.assertEqual(len(chosen), 1)
                state['more'] = more
                state['block'].set()
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.selected_paths(), chosen, self.names(w))
            self.assertIn('Beside', self.names(w))

    def test_reloading_the_open_folder_keeps_the_selection(self):
        with self.drive() as (w, state):
            folder = browser.location(state['folder'])
            self.open(w, folder)
            w.view.selectAll()
            w.view.selectionModel().setCurrentIndex(w.proxy.index(0, 0, w.view.rootIndex()), QItemSelectionModel.NoUpdate)
            chosen, current = w.selected_paths(), w.proxy.path(w.view.currentIndex())
            self.assertEqual(len(chosen), 1)
            state['block'].clear()
            w.refresh()  # F5
            self.assertEqual(w.selected_paths(), chosen, 'before the answer')
            state['block'].set()
            self.wait(lambda: not w.drive.jobs)
            self.assertEqual(w.selected_paths(), chosen, 'after the answer')
            self.assertEqual(w.proxy.path(w.view.currentIndex()), current)
            w.navigate(browser.ROOT)  # another folder takes nothing with it
            self.assertEqual(w.selected_paths(), [])

    def test_a_replaced_listing_stays_where_the_person_has_scrolled_to(self):
        for mode in ('list', 'grid'):
            with self.subTest(mode), self.drive() as (w, state):
                self.scroll_through_a_replacement(w, state, mode)

    def scroll_through_a_replacement(self, w, state, mode):
        def files(folder, prefix):
            return [dict(id=str(uuid4()), family=str(uuid4()), name=f'{prefix}{n:03}', size=1,
                         mime='text/plain', folder_id=folder, trashed=False) for n in range(200)]
        state['more'] = files(state['folder'], 'f') + files(None, 'r')
        w.set_view_mode(mode)
        w.show()
        bar = w.file_stack.currentWidget().verticalScrollBar()

        def scroll_while_loading(open_it):
            state.update(requests=[])
            state['block'].clear()
            open_it()
            self.wait(lambda: any('after=' in path for path in state['requests']))
            QTest.qWait(50)
            w.view.selectionModel().select(w.proxy.index(0, 0, w.view.rootIndex()),
                                           QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            w.view.selectionModel().setCurrentIndex(w.proxy.index(0, 0, w.view.rootIndex()),
                                                    QItemSelectionModel.NoUpdate)
            self.assertGreater(bar.maximum(), 100)
            bar.setValue(100)

        def answer():
            before = len(w.drive.model.findItems('', Qt.MatchContains))
            state['block'].set()
            self.wait(lambda: not w.drive.jobs)
            QTest.qWait(50)
            self.assertNotEqual(w.drive.model.rowCount(), before, 'the listing was replaced')

        scroll_while_loading(lambda: w.navigate(browser.location(state['folder'])))  # first open
        answer()
        self.assertEqual(bar.value(), 100, 'first page replaced by the whole inventory')
        scroll_while_loading(w.refresh)  # F5 on a known folder
        state['more'] += files(state['folder'], 'g')[:1]
        answer()
        self.assertEqual(bar.value(), 100, 'reloaded listing with a new file')
        w.navigate(browser.ROOT)  # another folder starts at its top
        QTest.qWait(50)
        self.assertEqual(bar.value(), 0, 'another folder')

    def test_a_large_selection_is_put_back_in_one_go(self):
        """Every change of the selection counts all of it: one by one, 1,000 files held the window for 40 seconds."""
        with self.drive() as (w, state):
            self.open(w, browser.ROOT)
            files = {}
            for n in range(40):
                family = str(uuid4())
                files[family] = dict(id=str(uuid4()), family=family, name=f'f{n:02}', size=1, mime='text/plain',
                                     folder_id=None, trashed=False)
            w.drive.cache = dict(w.drive.cache, files=files, folders={})
            w.drive.render()
            w.view.selectAll()
            w.view.selectionModel().select(w.proxy.index(7, 0, w.view.rootIndex()),
                                           QItemSelectionModel.Deselect | QItemSelectionModel.Rows)
            w.view.selectionModel().setCurrentIndex(w.proxy.index(3, 0, w.view.rootIndex()), QItemSelectionModel.NoUpdate)
            chosen, changes = set(w.selected_paths()), []
            current = w.proxy.path(w.view.currentIndex())
            self.assertEqual(len(chosen), 39)
            w.view.selectionModel().selectionChanged.connect(lambda *_: changes.append(1))
            w.drive.render()
            self.assertEqual(set(w.selected_paths()), chosen)
            self.assertLess(len(changes), 5)
            self.assertEqual(w.proxy.path(w.view.currentIndex()), current)  # the arrow keys go on from there

    def test_an_unfinished_listing_does_not_claim_to_be_empty(self):
        from lumen_i18n import tr
        loading, empty = tr('Drive wird geladen …'), tr('Keine Einträge. Suche oder Filter anpassen.')
        with self.drive() as (w, state):
            folder = browser.location(state['folder'])
            state['block'].clear()
            w.navigate(folder)
            self.assertEqual(w.empty_label.text(), loading)
            self.wait(lambda: any('after=' in path for path in state['requests']))
            self.app.processEvents()
            self.assertEqual(w.empty_label.text(), loading)
            state['present'] = False
            state['block'].set()
            self.wait(lambda: not w.drive.jobs)
            self.assertEqual(w.empty_label.text(), empty)
            w.navigate(folder)  # known and empty: nothing to wait for
            self.assertEqual(w.empty_label.text(), empty)
            self.wait(lambda: not w.drive.jobs)
            state.update(token='two', broken=True)
            self.open(w, folder)
            self.assertEqual(w.empty_label.text(), empty)

    def test_normal_view_history_tabs_search_and_local_clipboard_download(self):
        user, folder, family, version = (str(uuid4()) for _ in range(4))
        config = dict(server="https://example.invalid", token="fixture")
        cache = dict(
            folders={
                folder: dict(
                    id=folder, name="Photos", parent_id=None, trashed=False, revision=1
                )
            },
            files={
                family: dict(
                    id=version,
                    family=family,
                    name="photo.txt",
                    folder_id=folder,
                    trashed=False,
                    revision=1,
                    size=5,
                    mime="text/plain",
                    sha256="unused",
                    updated="2026-01-05T23:30:00.123456+00:00",
                )
            },
        )

        def request(_config, path, body=None):
            self.assertEqual(path, "/bridge/me")
            return dict(id=user, name="Reader QA", can_create=True)

        def download(_config, root, row, progress):
            Path(root["path"], "stage").write_text("hello")
            return "stage"

        with (
            tempfile.TemporaryDirectory() as tmp,
            clock("XXX-2"),
            patch.object(browser.lumen_connect, "read_config", return_value=config),
            patch.object(transfers, "start", side_effect=self.start_transfer),
            patch.object(browser.lumen_connect, "request", side_effect=request),
            patch.object(browser.sync, "inventory", return_value=cache),
            patch.object(browser.transport, "download", side_effect=download),
        ):
            w = Window(tmp, QSettings(tmp + "/settings.ini", QSettings.IniFormat))
            w.show()
            errors = []
            w.error = lambda *args: errors.append(args)
            try:
                w.navigate(browser.ROOT)
                self.wait(lambda: not w.drive.jobs)
                self.assertIs(w.proxy.sourceModel(), w.drive.model)
                self.assertFalse(hasattr(w, "drive_dialog"))
                w.open_path(browser.location())
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.drive.model.item(0).text(), "Photos")
                w.open_path(browser.location(folder))
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.drive.model.item(0).text(), "photo.txt")
                # The server says UTC; Files shows the clock of this desktop, like for local files.
                changed = w.drive.model.item(0, 3)
                local = datetime(2026, 1, 5, 23, 30, tzinfo=timezone.utc).astimezone()
                self.assertEqual(changed.text(), local.strftime("%d.%m.%y %H:%M"))
                self.assertNotEqual(local.utcoffset().total_seconds(), 0)
                self.assertEqual(changed.data(Qt.UserRole + 1) // 1000, int(local.timestamp()))
                w.search.setText("missing")
                w.start_search()
                self.assertEqual(w.drive.model.rowCount(), 0)
                w.search.clear()
                w.start_search()
                index = w.proxy.index(0, 0)
                w.view.selectionModel().select(
                    index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows
                )
                w.copy(False)
                self.assertTrue(
                    browser.is_drive(
                        QApplication.clipboard().mimeData().urls()[0].toString()
                    )
                )
                w.navigate(tmp)
                self.wait(lambda: not w.drive.jobs)
                w.paste()
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(Path(tmp, "photo.txt").read_text(), "hello")
                w.history(-1)
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.current_location, browser.location(folder))
                w.up()
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.current_location, browser.location())
                w.new_tab(browser.location(folder))
                self.wait(lambda: not w.drive.jobs)
                self.assertEqual(w.tabs.tabText(w.tabs.currentIndex()), "Photos")
                # Leaving while a listing is in flight must never restore the Drive model.
                w.navigate(browser.ROOT)
                w.navigate(tmp)
                self.wait(lambda: not w.drive.jobs)
                self.assertIs(w.proxy.sourceModel(), w.fs)
                self.assertEqual(w.current_path, tmp)
                self.assertEqual(errors, [])
            finally:
                self.wait(lambda: not w.drive.jobs)
                QApplication.clipboard().clear()
                w.close()
                QTest.qWait(30)

    def test_recursive_download_includes_files_directly_in_selected_folder(self):
        folder, family = (str(uuid4()) for _ in range(2))
        row = dict(
            id=str(uuid4()),
            family=family,
            name="inside.txt",
            size=5,
            folder_id=folder,
            trashed=False,
        )
        cache = dict(
            folders={
                folder: dict(id=folder, name="Folder", parent_id=None, trashed=False)
            },
            files={family: row},
        )

        class Job:
            def check(self):
                pass

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(browser.sync, "inventory", return_value=cache),
        ):
            w = Window(tmp, QSettings(tmp + "/settings.ini", QSettings.IniFormat))
            try:

                def download(_config, root, _row, _progress):
                    Path(root["path"], "stage").write_text("hello")
                    return "stage"

                with patch.object(browser.transport, "download", side_effect=download):
                    w.drive.download_into(
                        {}, [browser.location(folder)], tmp, Job()
                    )
                self.assertEqual(Path(tmp, "Folder/inside.txt").read_text(), "hello")
                with self.assertRaises(ValueError):
                    w.drive.download_into(
                        {}, [browser.location(folder)], tmp, Job()
                    )
            finally:
                QApplication.clipboard().clear()
                w.close()
                QTest.qWait(30)


if __name__ == "__main__":
    unittest.main()
