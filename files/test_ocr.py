import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFont
from content_search import scan
from lumen_ocr import save_cache, stamp


def pdf_reading_cases():
    """The same page layers for the desktop CLI and the server's isolated block reader."""
    from test_pdf_fixtures import Name, add_image, document
    image = Image.new('RGB', (1400, 300), 'white')
    ImageDraw.Draw(image).multiline_text((65, 65), 'Arbeitsvertrag\nMonatsgehalt betraegt 4200 Euro',
                                        fill='black', font=ImageFont.truetype('/usr/share/fonts/TTF/DejaVuSans.ttf', 48))
    for case, header, picture, kind in [
        ('printed', 'An ordinary page with printed words.', None, None),
        ('scan', '', 'full', None),
        ('inset', '', 'partial', None),
        ('contract', '', 'partial', 'Sig'),
        ('header', 'Seite 1', 'partial', 'Btn'),
        ('signed', '', 'full', 'Sig'),
        ('button', '', 'full', 'Btn'),
        ('field', '', None, 'Tx'),
        ('application', 'Full name', None, 'Tx'),
        ('choice', 'Member', None, 'Ch'),
    ]:
        writer = document([header], size=(700, 420), position=(40, 45))
        page = writer.objects[writer.page_refs[0].number - 1]
        if picture:
            if picture == 'full':
                paper = Image.new('RGB', (1400, 840), 'white')
                paper.paste(image, (0, 120))
                add_image(writer, page, paper.tobytes(), 1400, 840, (0, 0, 700, 420))
            else:
                add_image(writer, page, image.tobytes(), 1400, 300, (0, 60, 700, 210))
        expected = []
        if kind:
            label, value = {'Sig': ('Signature1', None), 'Btn': ('Copy', Name('Off')),
                            'Tx': ('Applicant', 'Sommerfeld'), 'Ch': ('Group', 'Nord')}[kind]
            ink = ''
            flags = 0
            if case == 'signed':
                ink = 'Digital signiert von Hans Meier) Tj 0 -36 Td (Datum: 03.04.2026'
                value = dict(Type=Name('Sig'))
                expected.extend(['Hans Meier', '03.04.2026'])
            elif case == 'button':
                ink, flags = 'Print invoice', 65536
                expected.append(ink)
            elif kind in ('Tx', 'Ch'):
                ink = value
                expected.append(value)
            look = writer.stream(f'BT /F1 21 Tf 8 70 Td ({ink}) Tj ET'.encode(), Subtype=Name('Form'),
                                 BBox=[0, 0, 600, 110], Resources=dict(Font=page['Resources']['Font']))
            note = writer.add(dict(Subtype=Name('Widget'), FT=Name(kind), Ff=flags, T=label, TU=label,
                                   Rect=[40, 20, 640, 130], V=value, AP=dict(N=look)))
            page['Annots'] = [note]
            writer.objects[0]['AcroForm'] = dict(Fields=[note])
        if picture and not header:
            expected.extend(['Arbeitsvertrag', '4200 Euro'])
        elif header:
            expected.append(header)
        yield case, writer.bytes(), expected


def read_layers(binary, path, folder):
    import json
    import subprocess
    with path.open('rb') as source:
        output = subprocess.check_output([binary, 'blocks', 'pdf', folder], stdin=source, timeout=120,
                                         env=dict(os.environ, LUMEN_OCR_LANGUAGES='eng'))
    block = json.loads(output.splitlines()[1])
    plain = subprocess.check_output([binary, 'pdf-cli', 'text', path], timeout=120).decode()
    return block.get('text', ''), plain


class OCRTest(unittest.TestCase):
    def test_ocr_retry_reports_the_import_limit(self):
        from lumen_jobs import Job
        from test_pdf_fixtures import document
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            path = Path(tmp) / 'mixed.pdf'
            printed = 'Monthly expenses in the application'
            document([printed, '']).save(path)
            save_cache(path, stamp(path.stat()), ocr=printed + '\f' + 'S' * 119990)
            with self.assertRaisesRegex(ValueError, r'120[.,]000'):
                document_text(path, Job(lambda _: None))

    def test_form_feeds_from_recognition_do_not_shift_later_pages(self):
        from lumen_ocr import visual_content
        from test_pdf_fixtures import document
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            path = Path(tmp) / 'mixed.pdf'
            document(['', 'Printed page with enough text', '']).save(path)
            with patch('lumen_ocr.image_text', side_effect=['First\f', 'Last\f']):
                text, _, _ = visual_content(path, ocr=True)
            self.assertEqual(text.split('\f'), ['First', 'Printed page with enough text', 'Last'])

    def test_only_recognition_takes_a_filled_form_over_the_import_limit(self):
        import json
        from lumen_jobs import Job
        from test_pdf_fixtures import Name, core, document
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'LUMEN_DATA': tmp + '/state', 'PATH': tmp + os.pathsep + os.environ['PATH']}):
            # Exercise the real import and cache, with 2,500 recognised characters per scan.
            reader = Path(tmp) / 'tesseract'
            reader.write_text('#!/bin/sh\nif [ "$1" = --list-langs ]; then echo eng; exit; fi\n'
                              'echo scan >> "$0.calls"\nprintf "scan%02496d" 0\n')
            reader.chmod(0o700)
            path = Path(tmp) / 'claims.pdf'
            writer = document([f'Printed monthly claim {n}' for n in range(18)] + [''] * 13)
            for ref in writer.page_refs[:18]:
                page = writer.objects[ref.number - 1]
                page['Annots'] = [writer.add(dict(Subtype=Name('Widget'), FT=Name('Tx'), T=f'f{i}',
                                                  Rect=[50, y, 500, y+14], V='A' * 140))
                                  for i, y in enumerate(range(20, 740, 20))]
            writer.save(path)
            plan = json.loads(core('pdf-cli', 'text', path, '--characters', 120000, '--ocr-plan'))
            self.assertEqual(len(plan['keep']), 18)
            self.assertEqual(len(plan['ocr']), 13)
            self.assertLess(len(plan['text']), 120000)
            self.assertGreater(len(plan['text']) + 13 * 2500, 120000)
            result = document_text(path, Job(lambda _: None))
            self.assertEqual(result.count('Printed monthly claim'), 18)
            self.assertEqual(result.count('scan000'), 13)
            self.assertNotIn('AAAA', result)
            self.assertTrue(result.endswith('Form fields omitted because the document is too long.'))
            self.assertEqual(Path(tmp, 'tesseract.calls').read_text().splitlines(), ['scan'] * 13)

    def test_recognised_text_can_fill_the_entire_import_limit(self):
        from lumen_jobs import Job
        from test_pdf_fixtures import Name, document
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            path = Path(tmp) / 'scan.pdf'
            writer = document([''])
            writer.objects[writer.page_refs[0].number - 1]['Annots'] = [writer.add(dict(
                Subtype=Name('Widget'), FT=Name('Tx'), T='Name', Rect=[10, 100, 500, 140], V='Eva'))]
            writer.save(path)
            save_cache(path, stamp(path.stat()), ocr='C' * 120000)
            self.assertEqual(document_text(path, Job(lambda _: None)), 'C' * 120000)
            save_cache(path, stamp(path.stat()), ocr='C' * 120001)
            with self.assertRaisesRegex(ValueError, '120'):
                document_text(path, Job(lambda _: None))

    def test_import_keeps_the_printed_pages_when_form_entries_exceed_the_limit(self):
        import json
        from lumen_jobs import Job
        from test_pdf_fixtures import Name, core, document
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'claims.pdf'
            pages = [f'Claim {n} ' + 'C' * 1547 for n in range(40)]
            writer = document(pages)
            for ref in writer.page_refs:
                writer.objects[ref.number - 1]['Annots'] = [writer.add(dict(
                    Subtype=Name('Widget'), FT=Name('Tx'), Rect=[10, 100, 500, 140], V='A' * 1500))]
            writer.save(path)
            normal = core('pdf-cli', 'text', path).decode()
            printed = ''.join(page + '\f' for page in pages)
            self.assertGreater(len(normal), 120000)
            self.assertEqual(len(printed), 62270)
            limited = core('pdf-cli', 'text', path, '--characters', 120000).decode()
            self.assertEqual(limited, printed[:-1] + '\n\nForm fields omitted because the document is too long.\f')
            plan = json.loads(core('pdf-cli', 'text', path, '--characters', 120000, '--ocr-plan'))
            self.assertEqual((plan['text'], plan['keep'], plan['pages']), (limited, [], 40))
            self.assertEqual(document_text(path, Job(lambda _: None)), limited.strip())
            with self.assertRaises(ValueError):
                core('pdf-cli', 'text', path, '--characters', len(printed)-1)

    def test_recognition_preserves_the_import_plan_on_fresh_and_cached_pages(self):
        from lumen_jobs import Job
        from test_pdf_fixtures import Name, document
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            path = Path(tmp) / 'mixed.pdf'
            writer = document(['Monthly expenses in the application', ''])
            first = writer.objects[writer.page_refs[0].number - 1]
            first['Annots'] = [writer.add(dict(Subtype=Name('Widget'), FT=Name('Tx'),
                                               Rect=[10, 100, 100, 120], V='A' * 120000))]
            writer.save(path)
            for step in ('fresh', 'cached'):
                with self.subTest(step=step):
                    value = document_text(path, Job(lambda _: None))
                    self.assertEqual(value, 'Monthly expenses in the application\fForm fields omitted because the document is too long.')

    def test_scanned_label_and_filled_in_name_are_recognised_on_the_same_line(self):
        from lumen_office import program
        from test_pdf_fixtures import Name, add_image, document
        writer = document(size=(700, 300))
        page = writer.objects[writer.page_refs[0].number - 1]
        scan = Image.new('RGB', (1400, 600), 'white')
        font = ImageFont.truetype('/usr/share/fonts/TTF/DejaVuSans.ttf', 44)
        ImageDraw.Draw(scan).text((40, 200), 'Name of applicant:', fill='black', font=font, anchor='ls')
        add_image(writer, page, scan.tobytes(), 1400, 600, (0, 0, 700, 300))
        look = writer.stream(b'BT /F1 22 Tf 0 10 Td (Erika Sommerfeld) Tj ET', Subtype=Name('Form'),
                             BBox=[0, 0, 300, 40], Resources=dict(Font=page['Resources']['Font']))
        page['Annots'] = [writer.add(dict(Subtype=Name('Widget'), FT=Name('Tx'), T='f1_07',
                                          Rect=[235, 190, 535, 230], V='Erika Sommerfeld', AP=dict(N=look)))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'application.pdf'
            writer.save(path)
            block, _ = read_layers(program(), path, tmp)
            self.assertIn('Name of applicant: Erika Sommerfeld', block)
            self.assertIn('[f1_07: Erika Sommerfeld]', block)

    def test_short_printed_header_occurs_once_before_the_form_in_search_and_import(self):
        from lumen_jobs import Job
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            root = Path(tmp) / 'documents'
            root.mkdir()
            path = root / 'form.pdf'
            path.write_bytes(next(data for case, data, _ in pdf_reading_cases() if case == 'header'))
            with patch('lumen_ocr.image_text', return_value='Seite 1\n\nArbeitsvertrag\n') as read:
                for step in ('fresh', 'cached'):
                    with self.subTest(step=step):
                        hits = [e for e in scan(root, [['arbeitsvertrag']], ocr=True) if e['type'] == 'hit']
                        self.assertEqual(hits[0]['snippet'].split('Form fields')[0].strip(), 'Seite 1\n\nArbeitsvertrag')
                read.assert_called_once()
            content = document_text(path, Job(lambda _: None))
            self.assertEqual(content.split('Form fields')[0].strip(), 'Seite 1\n\nArbeitsvertrag')
            self.assertIn('[Copy: [ ]]', content)

    def test_scan_and_signature_text_remains_readable_alongside_form_fields(self):
        from lumen_office import program
        with tempfile.TemporaryDirectory() as tmp:
            for case, data, expected in pdf_reading_cases():
                with self.subTest(case=case):
                    path = Path(tmp) / (case + '.pdf')
                    path.write_bytes(data)
                    block, plain = read_layers(program(), path, tmp)
                    for phrase in expected:
                        self.assertIn(phrase, block)
                    if case in ('field', 'application', 'choice'):
                        self.assertIn(expected[0], plain)

    def test_scan_under_a_form_is_read_once_without_the_password_appearance(self):
        from lumen_jobs import Job
        from test_pdf_fixtures import Writer, Name, add_image, core
        from tools_data import document_text
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LUMEN_DATA': tmp + '/state'}):
            root = Path(tmp) / 'documents'
            root.mkdir()
            path = root / 'form.pdf'
            writer = Writer()
            page = writer.add_page(100, 100)
            add_image(writer, page, b'\xff\xff\xff', 1, 1, (0, 0, 100, 100))
            look = writer.stream(b'0 g 0 0 20 10 re f', Subtype=Name('Form'), BBox=[0, 0, 20, 10])
            blank = writer.stream(b'q Q', Subtype=Name('Form'), BBox=[0, 0, 20, 10])
            def field(name, value, **attrs):
                return writer.add(dict(Subtype=Name('Widget'), FT=Name('Tx'), T=name, V=value,
                                       Rect=[10, 10, 30, 20], **attrs))
            page['Annots'] = [field('Name', 'Sommerfeld', AP=dict(N=blank)), field('Password', 'hidden', Ff=8192, AP=dict(N=look))]
            writer.add_page(100, 100)['Annots'] = [field('Code', 'ABC')]
            writer.save(path)
            preview = Path(tmp) / 'preview.png'
            core('pdf-cli', 'render', path, '--output', preview)
            with Image.open(preview) as picture:
                self.assertEqual(picture.convert('L').getextrema(), (0, 255))
            def recognise(image, _):
                with Image.open(image) as picture:
                    self.assertEqual(picture.convert('L').getextrema(), (255, 255))
                return 'Scanned application' if read.call_count == 1 else ''
            with patch('lumen_ocr.image_text', side_effect=recognise) as read:
                for _ in range(2):
                    hits = [e for e in scan(root, [['scanned'], ['sommerfeld']], ocr=True) if e['type'] == 'hit']
                    self.assertEqual([hit['page'] for hit in hits], [1])
                    self.assertEqual(hits[0]['snippet'].count('Sommerfeld'), 1)
                self.assertEqual(read.call_count, 2)  # both pages, once each
            content = document_text(path, Job(lambda _: None))
            heading = 'Form fields (names come from the PDF and may not appear on the page)'
            self.assertEqual(content, f'Scanned application\n\n{heading}\n[Name: Sommerfeld]\f{heading}\n[Code: ABC]')
            self.assertNotIn('hidden', content)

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
