import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFont
from content_search import scan
from lumen_ocr import save_cache, stamp


class OCRTest(unittest.TestCase):
    def test_real_image_scanned_pdf_and_cached_image_description(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            root = Path(tmp) / 'documents'; root.mkdir()
            image = Image.new('RGB', (1600, 450), 'white')
            ImageDraw.Draw(image).text((50, 130), 'Monitor invoice 987654', fill='black', font=ImageFont.truetype('/usr/share/fonts/TTF/DejaVuSans.ttf', 65))
            image.save(root / 'scan.png'); image.save(root / 'scan.pdf', resolution=150)
            results = list(scan(root, [['monitor'], ['invoice']], ocr=True))
            hits = [e for e in results if e['type'] == 'hit']
            self.assertEqual({Path(e['path']).name for e in hits}, {'scan.png', 'scan.pdf'}, results)
            self.assertTrue(all(e['page'] == 1 for e in hits))
            save_cache(root / 'scan.png', stamp((root / 'scan.png').stat()), caption='Rotes Auto neben einem Haus. Red car.')
            hits = [e for e in scan(root, [['rot'], ['auto']]) if e['type'] == 'hit']
            self.assertEqual(len(hits), 1)
            image.save(root / 'scan.png')
            self.assertFalse([e for e in scan(root, [['auto']]) if e['type'] == 'hit'])

    @staticmethod
    def on(system, *packs, packaged=('deu', 'eng', 'fra', 'kmr', 'nor', 'chi_tra')):
        """A system in this language: these recognition packs installed, `packaged` known to pacman."""
        import re
        from types import SimpleNamespace
        from PySide6.QtCore import QLocale
        from lumen_ocr import pack_exists
        pack_exists.cache_clear()
        def run(command, **_):
            if command[0] == 'pacman':
                names = [name for name in ('tesseract-data-' + code for code in packaged) if re.search(command[-1], name)]
                return SimpleNamespace(stdout='\n'.join(names), stderr='', returncode=0 if names else 1)
            return SimpleNamespace(stdout='List of available languages in "/usr/share/tessdata/":\n' + '\n'.join(packs),
                                   stderr='', returncode=0)
        return patch.multiple('lumen_ocr.subprocess', run=run), patch('lumen_qt.QLocale.system', return_value=QLocale(system))

    def test_ocr_reads_the_persons_language_what_else_is_installed_and_english_last(self):
        from lumen_ocr import languages
        collection = ('afr', 'amh', 'ara', 'deu', 'eng', 'fra', 'ita', 'osd')
        for system, packs, expected in (('de_DE', ('deu', 'eng', 'fra'), 'deu+fra+eng'),
                                        ('fr_FR', ('deu', 'eng', 'fra'), 'fra+deu+eng'),
                                        ('en_US', ('deu', 'eng', 'osd', 'equ'), 'deu+eng'),
                                        ('nb_NO', ('eng', 'nor'), 'nor+eng'), ('zh_TW', ('chi_tra', 'eng'), 'chi_tra+eng'),
                                        ('fr_FR', ('eng',), 'eng'),
                                        ('fr_FR', collection, 'fra+eng')):  # a whole collection is nobody's choice
            run, locale = self.on(system, *packs)
            with self.subTest(system=system, packs=packs), run, locale:
                self.assertEqual(languages(), expected)

    def test_an_english_system_still_reads_german_umlauts(self):
        """Real Tesseract: the first language wins, so with English first German scans lose their umlauts."""
        from PySide6.QtCore import QLocale
        from lumen_ocr import _installed, image_text
        if not {'deu', 'eng'} <= set(_installed()): self.skipTest('needs the deu and eng recognition data')
        lines = ('Überweisung für die Kündigung', 'Herr Müller prüft die Gebühren')
        with tempfile.TemporaryDirectory() as tmp, patch('lumen_qt.QLocale.system', return_value=QLocale('en_US')):
            image = Image.new('RGB', (1100, 200), 'white'); draw = ImageDraw.Draw(image)
            for number, line in enumerate(lines):
                draw.text((40, 30 + 60 * number), line, fill='black', font=ImageFont.truetype('/usr/share/fonts/TTF/DejaVuSans.ttf', 32))
            image.save(Path(tmp) / 'scan.png')
            self.assertEqual(image_text(Path(tmp) / 'scan.png').split(), ' '.join(lines).split())

    def test_a_missing_pack_is_named_only_when_there_is_one(self):
        from lumen_ocr import languages, missing_language
        for system, pack in (('fr_FR', 'tesseract-data-fra'), ('ku_TR', 'tesseract-data-kmr')):
            run, locale = self.on(system, 'eng')
            with self.subTest(system=system), run, locale:
                self.assertIn(pack, missing_language())
        run, locale = self.on('fr_FR', 'eng', 'fra')
        with run, locale:
            self.assertEqual(missing_language(), '')
        run, locale = self.on('nds_DE', 'eng')
        with run, locale:
            self.assertIn('keine Texterkennung', missing_language())
            self.assertNotIn('tesseract-data', missing_language())
        run, locale = self.on('nds_DE', 'osd')
        with run, locale, self.assertRaisesRegex(ValueError, 'tesseract-data-eng'):
            languages()
        run, locale = self.on('fr_FR', 'osd', packaged=())  # pacman knows nothing: no claim that there is no pack
        with run, locale, self.assertRaisesRegex(ValueError, 'tesseract-data-fra'):
            languages()

    def test_setup_completes_for_a_language_nobody_packages(self):
        import contextlib, importlib, io, sys
        import lumen_setup
        run, locale = self.on('nds_DE', 'eng')
        with run, locale:
            importlib.reload(lumen_setup)
            try:
                out = io.StringIO()
                with patch.object(sys, 'argv', ['lumen_setup.py', 'packages', 'ocr']), \
                        patch.object(lumen_setup, 'run') as install, contextlib.redirect_stdout(out):
                    self.assertEqual(lumen_setup.main(), 0, out.getvalue())
                install.assert_not_called()
                with patch.object(lumen_setup, 'executable', return_value=''):
                    self.assertEqual(lumen_setup.missing_packages(['ocr']), ['tesseract', 'tesseract-data-eng'])
            finally:
                importlib.reload(lumen_setup)

    @staticmethod
    def searched(root, word, languages, text='lost'):
        """One search with these languages: (hits, pictures recognised, pictures the core sent back to be looked at)."""
        from lumen_ocr import visual_content
        reading = {'side_effect': OSError('no tesseract')} if languages is None else {'return_value': languages}
        with patch('lumen_ocr.languages', **reading), patch('lumen_ocr.image_text', return_value=text) as read, \
                patch('lumen_ocr.visual_content', wraps=visual_content) as looked:
            found = [e for e in scan(root, [[word]], ocr=True) if e['type'] == 'hit']
        return len(found), read.call_count, looked.call_count

    def test_a_search_reads_again_only_for_a_language_that_joined(self):
        from lumen_ocr import cached
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}):
            root = Path(tmp) / 'files'; root.mkdir(); path = root / 'scan.png'
            Image.new('RGB', (40, 20), 'white').save(path)
            self.assertEqual(self.searched(root, 'alpha', 'eng', 'alpha'), (1, 1, 1))
            save_cache(path.resolve(), stamp(path.stat()), caption='a red kite')
            self.assertEqual(self.searched(root, 'alpha', 'eng'), (1, 0, 0))
            self.assertEqual(self.searched(root, 'Straße', 'deu+eng', 'Straße'), (1, 1, 1))
            self.assertEqual(self.searched(root, 'kite', 'deu+eng'), (1, 0, 0))
            self.assertEqual(self.searched(root, 'Straße', 'eng+deu'), (1, 0, 0))  # the order alone changes nothing
            self.assertEqual(self.searched(root, 'Straße', 'eng'), (1, 0, 0))  # fewer languages keep the fuller reading
            self.assertEqual(self.searched(root, 'Straße', None), (1, 0, 0))  # without Tesseract, what was read stays
            self.assertEqual(cached(path.resolve(), stamp(path.stat()))['caption'], 'a red kite')

    def test_what_278_read_is_not_read_again(self):
        """278 read German and English and did not write down which."""
        from lumen_ocr import visual_content
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/data'}):
            root = Path(tmp) / 'files'; root.mkdir(); path = root / 'scan.png'
            Image.new('RGB', (40, 20), 'white').save(path)
            save_cache(path.resolve(), stamp(path.stat()), ocr='Müller', partial=False)
            self.assertEqual(self.searched(root, 'Müller', 'deu+eng'), (1, 0, 0))
            with patch('lumen_ocr.languages', return_value='deu+eng'), patch('lumen_ocr.image_text') as read:
                self.assertEqual(visual_content(path.resolve(), ocr=True)[0], 'Müller')
                read.assert_not_called()
            self.assertEqual(self.searched(root, 'beta', 'fra+deu+eng', 'beta'), (1, 1, 1))

    def test_native_vision_queue_is_opt_in_and_reuses_provider_without_tools(self):
        from PySide6.QtWidgets import QApplication
        from content_search_dialog import ContentSearchDialog
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            path = Path(tmp) / 'car.png'; Image.new('RGB', (100, 100), 'red').save(path)
            dialog = ContentSearchDialog(tmp)
            self.assertFalse(dialog.vision.isChecked())
            dialog.active_groups = [['rot'], ['auto']]
            thumb = Path(dialog.model_context.name) / 'thumb.jpg'; Image.new('RGB', (100, 100)).save(thumb)
            dialog.image_queue = [dict(path=str(path), thumbnail=str(thumb), stamp=stamp(path.stat()))]
            with patch.object(dialog.backend, 'send') as send:
                dialog.next_image(); self.assertTrue(send.call_args.kwargs['proposal'])
                self.assertEqual(send.call_args.args[1][0][1], 'image/jpeg')
            dialog.image_completed(True, '{"caption":"Ein rotes Auto."}')
            self.assertEqual(dialog.results.topLevelItemCount(), 1)
            self.assertFalse(thumb.exists()); dialog.reject(); app.processEvents()
