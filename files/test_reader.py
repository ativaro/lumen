import io
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile
from tools_data import Library
from tools_ui import Job
import reader_data as reader

NEW_LAYOUT='Neuer Textumbruch: bisherige Stellen bitte prüfen. Nicht eindeutig zugeordnete Notizen bleiben erhalten.'


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.library=Library('reader',self.root/'data');self.job=Job(lambda _:None)

    def test_pdf_copy_render_notes_search_rotation_and_password(self):
        path=self.root/'document.pdf'
        from test_pdf_fixtures import document
        document(['First page','Second page'],rotations=[0,90],toc=[[1,'Chapter two',2]]).save(path)
        original=path.read_bytes();key=reader.import_file(self.library,path,self.job);book=self.library.get(key);asset=self.library.asset(book['asset'])
        data=reader.worker(self.job,'page',asset,page=1,stamp=book['stamp'])
        self.assertGreater(data['width'],data['height']);self.assertTrue(data['png']);self.assertEqual(data['words'][0][4],'Second')
        hits=reader.worker(self.job,'search',asset,query='second');self.assertEqual(hits[0]['page'],1)
        note=reader.add_note(self.library,key,1,'Second page',[0,1]);self.library.update(key,page=1,scroll=123)
        again=Library('reader',self.root/'data').get(key);self.assertEqual(again['page'],1);self.assertEqual(again['notes'][0],note);self.assertEqual(path.read_bytes(),original)
        asset.write_bytes(original+b'\n')
        with self.assertRaises(ValueError):reader.worker(self.job,'page',asset,page=1,stamp=book['stamp'])
        encrypted=self.root/'locked.pdf'
        encrypted.write_bytes((Path(__file__).parent/'fixtures/pdf/aes-256.pdf').read_bytes())
        key=reader.import_file(self.library,encrypted,self.job);book=self.library.get(key)
        self.assertTrue(book['locked']);self.assertTrue(reader.worker(self.job,'page',self.library.asset(book['asset']),password='wrong')['locked'])
        self.assertEqual(reader.worker(self.job,'page',self.library.asset(book['asset']),password='test-reader-pass')['pages'],2)
        self.assertNotIn(b'test-reader-pass',self.library.db.read_bytes())

    def test_epub_layout_html_is_sanitized_and_archive_limits(self):
        path=self.root/'book.epub'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('mimetype','application/epub+zip')
            z.writestr('META-INF/container.xml','<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
            z.writestr('OEBPS/book.opf','<package version="2.0" unique-identifier="id" xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Test EPUB</dc:title><dc:language>de</dc:language><dc:identifier id="id">test</dc:identifier></metadata><manifest><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="chapter"/></spine></package>')
            z.writestr('OEBPS/chapter.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Ein Buch</h1>'+('<p>Eine lesbare Geschichte mit mehreren Seiten.</p>'*100)+'</body></html>')
        key=reader.import_file(self.library,path,self.job);book=self.library.get(key);self.assertGreater(book['pages'],1)
        data=reader.worker(self.job,'page',self.library.asset(book['asset']),page=0);self.assertIn('Ein Buch',data['text'])
        page=self.root/'article.html';page.write_text('<h1>Artikel</h1><script>private-script</script><p>Lesbar</p><img src="file:///private">')
        key=reader.import_file(self.library,page,self.job);book=self.library.get(key);body=self.library.asset(book['asset']).read_text()
        self.assertNotIn('private-script',body);self.assertNotIn('<img',body)
        self.assertIn('Lesbar',reader.worker(self.job,'page',self.library.asset(book['asset']))['text'])
        with patch('lumen_reflow.zipfile.ZipFile') as archive:
            entry=zipfile.ZipInfo('large');entry.file_size=300*1024**2;archive.return_value.__enter__.return_value.infolist.return_value=[entry]
            with self.assertRaises(ValueError):reader.validate_epub(path)

    def reader_window(self):
        from PySide6.QtWidgets import QApplication
        from tools_reader import Reader
        self.app=QApplication.instance() or QApplication([])
        path=self.root/'long.txt';path.write_text('Ein lesbarer Satz.\n'*400)
        window=Reader(self.root/'ui');self.addCleanup(self.close,window)
        window.open_file(str(path));self.settle(window)
        self.assertGreater(window.library.get(window.current)['pages'],2)
        return window

    def settle(self,window):
        from PySide6.QtTest import QTest
        for _ in range(1500):  # ends as soon as the page is drawn, which takes long on a busy machine
            QTest.qWait(20)
            if window.data and not window.job and not window.page_requested and not window.ahead_job:break
        else:self.fail('Reader did not finish rendering')
        QTest.qWait(700)  # past the delayed restore and the automatic save

    def close(self,window):
        from PySide6.QtCore import QCoreApplication,QEvent
        window.close();window.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_a_new_layout_is_announced_once(self):
        window=self.reader_window();key=window.current
        # Last read before the current layout, without a single note.
        window.library.update(key,engine=None);window.focus_record(key);self.settle(window)
        self.assertEqual(window.status.text(),NEW_LAYOUT)
        window.goto(1);self.settle(window);self.assertNotEqual(window.status.text(),NEW_LAYOUT)
        window.focus_record(key);self.settle(window);self.assertNotEqual(window.status.text(),NEW_LAYOUT)

    def test_a_note_without_a_place_is_announced_on_its_own_page(self):
        window=self.reader_window();key=window.current
        note=reader.add_note(window.library,key,1,'Satz');window.library.update(key,notes=[dict(note,anchor_status='unresolved')])
        for page in (1,0,2,1):
            window.goto(page);self.settle(window)
            self.assertEqual(window.status.text()==NEW_LAYOUT,page==1,(page,window.status.text()))

    def test_the_reader_keeps_saying_what_a_page_could_not_show(self):
        from PySide6.QtTest import QTest
        window=self.reader_window()
        saved='Lesestand und Notizen lokal gespeichert.';key=window.current
        self.assertTrue(window.status.text().startswith('Seite 1 · Text auswählen'),window.status.text())
        glued=reader.add_note(window.library,key,1,'SatzEin',[0]);window.refresh_notes()
        for turn in (1,0,1):  # the second visit of page 2 comes from the page read ahead
            window.goto(turn);self.settle(window)
        self.assertEqual(window.status.text(),NEW_LAYOUT)
        window.scroll.verticalScrollBar().setValue(40);window.text.verticalScrollBar().setValue(40);window.mode.setCurrentIndex(1);QTest.qWait(700)
        self.assertEqual(window.status.text(),NEW_LAYOUT)
        self.assertTrue(window.notes.item(0).text().startswith('S. 2 · Zuordnung prüfen · SatzEin'),window.notes.item(0).text())
        self.assertEqual(window.library.get(key)['notes'],[glued])
        window.notes.setCurrentRow(0);window.note.setPlainText('Randnotiz');self.assertNotEqual(window.status.text(),NEW_LAYOUT)
        QTest.qWait(700);self.assertEqual(window.status.text(),saved)
        window.focus_position(dict(page=0,part='words:0:1'));window.render_page();self.settle(window)
        self.assertTrue(window.status.text().startswith('Älterer Stellenverweis'),window.status.text())

    def test_native_notes_reopen_knowledge_and_text_selection(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QCoreApplication,QEvent
        from PySide6.QtTest import QTest
        from tools_reader import Reader
        from lumen_store import Store
        app=QApplication.instance() or QApplication([])
        path=self.root/'reading.txt';path.write_text('Eine markierte Stelle.\nEin eigener Gedanke.')
        def ready(window):
            for _ in range(150):
                QTest.qWait(20)
                if window.data and not window.job:return
            self.fail('Reader did not finish rendering')
        with patch.dict(os.environ,{'LUMEN_DATA':str(self.root/'knowledge')}):
            from wissen_data import activate
            activate(Store())
            window=Reader(self.root/'ui');window.open_file(str(path));ready(window);window.canvas.select_all();window.mark()
            window.note.setPlainText('Meine Randnotiz');window.save()
            window._interop_focus=window.note
            with patch('interop_ui.launch') as launch:
                window.remember();ready(window)
            from interop_data import Registry
            request=Registry(self.root/'ui').request(launch.call_args.args[1][1])
            self.assertEqual(request['action'],'wissen.import')
            self.assertEqual(request['payload']['source']['position']['page'],0)
            self.assertIn('Meine Randnotiz',request['payload']['text'])
            key=window.current;window.close()
            again=Reader(self.root/'ui');again.focus_record(key);ready(again)
            self.assertEqual(again.library.get(key)['notes'][0]['note'],'Meine Randnotiz')
            again.mode.setCurrentIndex(1);again.text.selectAll();again.mark();self.assertEqual(len(again.library.get(key)['notes']),2);again.close()
            window.deleteLater();again.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)


if __name__=='__main__':unittest.main()
