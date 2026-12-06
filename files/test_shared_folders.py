"""The native store communicates with this local chooser only through its private pipes, and the built service
reads below a grant for a conversation. A throwaway installation and home; no real server, service or folder."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtCore import QTimer
from folder_grant_dialog import SharedFolders

import lumen_i18n
import lumen_service
from test_pdf_fixtures import add_image, document
from test_server_programs import CHOOSER

DEVICE = 'a5c704e4-c826-479b-bcde-41b2c8dc8efb'
TOKEN = 'synthetic-device-token-0123456789-abcdefghi'
REFUSED = 'Ordnerfreigabe am Rechner prüfen.'


@pytest.mark.parametrize('language, listed, said', [
    ('de', 'Namen und Inhalte', ('Unterordner', 'versteckte Einträge', 'Namen und Inhalte', 'das gewählte Modell',
                                 'Persönlichen Ordner', 'versteckte Dateien und Schlüssel', 'Lumens eigene Schlüssel- und Datenordner',
                                 'Entfernen der Freigabe stoppt neue Abrufe', 'beim Modellanbieter ankommen')),
    ('en', 'names and file contents', ('subfolders', 'hidden entries', 'names and file contents', 'the selected model',
                                       'home folder', 'hidden files and keys', 'Lumen’s own key and data folders',
                                       'Removing access stops future reads', 'reach the model provider'))])
def test_selection_requires_visible_confirmation_and_cancel_does_not_share(monkeypatch, language, listed, said):
    monkeypatch.setattr(lumen_i18n, 'language', lambda: language)
    app = QApplication.instance() or QApplication([])
    import folder_grant_dialog as ui
    folder = "/synthetic/Unterlagen"
    requests = []
    def exchange(op, **values):
        requests.append((op, values))
        return {"ok":True} if op=="select" else [{"id":"a","path":folder}] if op=="confirm" else []
    monkeypatch.setattr(ui, "exchange", exchange)
    monkeypatch.setattr(ui, "choose_local_path", lambda *args, **kwargs: folder)
    view = SharedFolders([])
    monkeypatch.setattr(view, "publish", lambda: None)
    assert not view.remove_button.isEnabled()
    observed, cancels = [], []
    def decide(accept):
        box = app.activeModalWidget()
        observed.append((box.text(),box.informativeText()))
        cancels.append(next(b.text() for b in box.buttons() if box.buttonRole(b) == QMessageBox.RejectRole))
        button = next(b for b in box.buttons() if box.buttonRole(b) == (QMessageBox.AcceptRole if accept else QMessageBox.RejectRole))
        button.click()
    for accept in (False,True):
        QTimer.singleShot(0, lambda a=accept: decide(a))
        view.choose()
        assert view.list.count() == int(accept)
    assert [op for op,_ in requests] == ["select","select","confirm"]
    assert all(text == folder and all(word in details for word in said) for text, details in observed), observed
    assert cancels == [{'de': 'Abbrechen', 'en': 'Cancel'}[language]] * 2
    assert listed in view.description.text()
    view.list.setCurrentRow(0)
    assert view.remove_button.isEnabled()
    view.revoke()
    assert requests[-1] == ("revoke",{"id":"a"})
    assert view.list.count()==0


def test_inventory_keeps_reporting_to_older_servers_and_desktops(monkeypatch):
    from urllib.error import HTTPError
    import lumen_connect as connector

    reports = []
    facts = {"connector": "test", "status_access": False}
    monkeypatch.setattr(connector, "initialize_system_access", lambda config: None)
    monkeypatch.setattr(connector, "system_access_allowed", lambda config: False)
    monkeypatch.setattr(connector, "device_inventory", lambda: {"connector": "test"})

    def earlier_server(config, path, body):
        assert path == "/bridge/inventory"
        reports.append(body.copy())
        if "folder_listing" in body:
            raise HTTPError(path, 422, "unknown field", {}, None)

    monkeypatch.setattr(connector, "request", earlier_server)
    monkeypatch.setattr(connector, "folder_service", lambda *_: {"folder_listing": True})
    connector.report_inventory({})
    assert reports == [{**facts, "folder_listing": True}, facts]

    reports.clear()
    monkeypatch.setattr(connector, "folder_service", lambda *_: {"error": "unknown_op"})
    connector.report_inventory({})
    assert reports == [facts]


class Desktop:
    """A paired computer of its own: built service and document reader beside a stand-in chooser, a home
    that is granted as a whole, and the service started through the connector's binding."""
    def __init__(self, root, patch):
        import lumen_connect as connector
        self.root, self.patch, self.connector = root, patch, connector
        for folder in ('bin', 'files', 'run', 'home', 'home/.config', 'home/.config/lumen-server'):
            (root / folder).mkdir(mode=0o700)
        self.home = root / 'home'
        for name, found in (('lumen-service', 'service'), ('lumen-document', 'document-core')):
            from lumen_office import program
            shutil.copy2(program(name, found), root / 'bin' / name)
        interpreter = root / 'bin/lumen-python'
        interpreter.write_text('#!' + sys.executable + CHOOSER)
        interpreter.chmod(0o700)
        self.config = dict(server='https://lumen.invalid', device_id=DEVICE, token=TOKEN)
        self.pair(TOKEN)
        patch.setenv('HOME', str(self.home))
        patch.setenv('XDG_CONFIG_HOME', str(self.home / '.config'))
        patch.setenv('XDG_DATA_HOME', str(self.home / '.local/share'))
        patch.setenv('XDG_STATE_HOME', str(self.home / '.local/state'))
        patch.setenv('XDG_CACHE_HOME', str(self.home / '.cache'))
        patch.setenv('XDG_RUNTIME_DIR', str(root / 'run'))
        patch.setenv('LUMEN_DATA', str(self.home / 'chosen-state'))
        patch.setenv('LUMEN_BIN_DIR', str(root / 'bin'))
        patch.setattr(lumen_service, '_checked', None)

    def pair(self, token):
        pairing = self.home / '.config/lumen-server/connection.json'
        pairing.write_text(json.dumps(dict(server=self.config['server'], token=token, device_id=DEVICE)))
        pairing.chmod(0o600)

    def choose(self, *requests):
        answers = self.root / 'answers.json'
        subprocess.run([str(self.root / 'bin/lumen-service'), 'shared-folders'], check=True, timeout=30, capture_output=True,
                       env=dict(os.environ, CHOOSE=json.dumps(requests), ANSWERS=str(answers)))
        return json.loads(answers.read_text())['answers']

    def grant(self, folder):
        _, selected, rows = self.choose(dict(op='select', path=str(folder)), dict(op='confirm'))
        assert selected == dict(ok=True), selected
        return next(row['id'] for row in rows if row['path'] == str(folder))

    def read(self, grant, relative, offset=0, limit=15500, **fields):
        answer = self.connector.folder_service(self.config, 'folders.read', grant=grant, relative=relative,
                                               offset=offset, limit=limit, **fields)
        # As the server counts it: compact JSON in UTF-8.
        assert len(json.dumps(answer, ensure_ascii=False, separators=(',', ':')).encode()) <= limit
        return answer

    def whole(self, grant, relative, limit=15500):
        offset, parts, sections = 0, [], 0
        while offset is not None:
            answer = self.read(grant, relative, offset, limit)
            assert set(answer) == {'text', 'next_offset', 'incomplete'} and not answer['incomplete'], answer
            assert answer['next_offset'] in (None, offset + len(answer['text']))
            parts.append(answer['text'])
            offset, sections = answer['next_offset'], sections + 1
            assert sections < 2000
        return ''.join(parts), sections

    def refused(self, *arguments, **fields):
        with pytest.raises(ValueError, match=REFUSED):
            self.read(*arguments, **fields)

    def quit(self):
        try:
            lumen_service.ask(dict(op='quit'))
        except (OSError, ValueError):
            pass


@pytest.fixture
def desktop(monkeypatch):
    try:
        lumen_service.program()
    except ValueError:
        pytest.skip('lumen-service is not built (LUMEN_BIN_DIR)')
    with tempfile.TemporaryDirectory(prefix='lr-', dir=os.environ.get('LUMEN_TEST_FOLDER_VOLUME')) as folder:
        built = Desktop(Path(folder), monkeypatch)
        try:
            yield built
        finally:
            built.quit()


def office(path, parts):
    with zipfile.ZipFile(path, 'w') as pack:
        for name, text in parts.items():
            pack.writestr(name, text)


def scan(path, *texts):
    """A PDF whose pages without text are one picture each, as a scanner writes them."""
    writer = document(texts)
    for index, text in enumerate(texts):
        if not text:
            page = writer.objects[writer.page_refs[index].number - 1]
            add_image(writer, page, b'\xff' * (40 * 50 * 3), 40, 50, (0, 0, 595, 842))
    path.write_bytes(writer.bytes())


def test_a_conversation_reads_the_text_of_files_below_a_grant(desktop):
    papers = desktop.home / 'Unterlagen'
    (papers / '.ssh').mkdir(parents=True)
    (papers / 'zahl.txt').write_text('Die Zahl ist 4711.\n', encoding='utf-8')
    (papers / 'wide.csv').write_bytes('\ufeffGrüße;€;😀\n'.encode('utf-16-le'))
    (papers / 'old.log').write_bytes('Gr\xfc\xdfe'.encode('latin-1'))
    (papers / 'leer').write_bytes(b'')
    (papers / '.env').write_text('HIDDEN=1')
    (papers / '.ssh/id_ed25519').write_text('PRIVATE KEY')
    document(['Der Wert im PDF ist 815.', 'Seite zwei.']).save(papers / 'Vertrag.PDF')
    office(papers / 'brief.docx', {'word/document.xml':
           '<w:document xmlns:w="urn:w"><w:body><w:p><w:r><w:t>Der Wert im Brief ist 99.</w:t></w:r></w:p></w:body></w:document>'})
    office(papers / 'zahlen.xlsx', {
        'xl/workbook.xml': '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                           '<sheets><sheet name="Zahlen" r:id="rId1"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        'xl/worksheets/sheet1.xml': '<worksheet><sheetData><row><c r="A1"><v>1234</v></c></row></sheetData></worksheet>'})
    grant = desktop.grant(papers)
    for name, text in (('zahl.txt', 'Die Zahl ist 4711.\n'), ('wide.csv', 'Grüße;€;😀\n'), ('old.log', 'Grüße'), ('leer', ''),
                       ('.env', 'HIDDEN=1'), ('.ssh/id_ed25519', 'PRIVATE KEY'),
                       ('brief.docx', 'word/document.xml · Paragraph 1: Der Wert im Brief ist 99.\n'),
                       ('zahlen.xlsx', 'Zahlen!A1: 1234\n')):
        assert desktop.read(grant, name) == dict(text=text, next_offset=None, incomplete=False), name
    assert desktop.read(grant, 'Vertrag.PDF') == dict(
        text='Page 1\nDer Wert im PDF ist 815.\nPage 2\nSeite zwei.\n', next_offset=None, incomplete=False)
    assert desktop.read(grant, 'zahl.txt', offset=4, limit=200)['text'] == 'Zahl ist 4711.\n'
    assert desktop.read(grant, 'zahl.txt', offset=4000) == dict(text='', next_offset=None, incomplete=False)


def test_long_files_come_in_sections_without_a_gap(desktop):
    papers = desktop.home / 'Unterlagen'
    papers.mkdir()
    # Every width of an answer's bytes: quotes, backslashes, control characters, umlauts, signs beyond the BMP.
    mixed = ''.join(f'{n} "Ä\\ö" 😀€\t\x01\x7f\r\n' for n in range(900))
    long = ''.join(f'Zeile {n}\n' for n in range(7000)) + 'Der Wert am Ende ist 2718.\n'
    assert len(long) > 60000
    for name, text in (('mixed.txt', mixed), ('long.md', long)):
        (papers / name).write_bytes(text.encode('utf-8'))
    (papers / 'wide.txt').write_bytes(('\ufeff' + 'x' * 32767 + '😀' * 40000).encode('utf-16-be'))
    grant = desktop.grant(papers)
    text, sections = desktop.whole(grant, 'mixed.txt', limit=700)
    assert text == mixed and sections > 20
    text, sections = desktop.whole(grant, 'long.md')
    assert text == long and 4 <= sections <= 7
    text, _ = desktop.whole(grant, 'wide.txt')
    assert text == 'x' * 32767 + '😀' * 40000


def test_a_file_without_readable_text_says_why(desktop):
    papers = desktop.home / 'Unterlagen'
    papers.mkdir()
    (papers / 'raw').write_bytes(b'abc\0def')
    (papers / 'late.txt').write_bytes(b'a' * 70000 + b'\0')
    (papers / 'wide.txt').write_bytes('\ufeffa\0b'.encode('utf-16-le'))
    for name in ('photo.JPG', 'old.doc', 'song.mp3', 'all.tar.gz'):
        (papers / name).write_bytes(b'x')
    (papers / 'broken.docx').write_bytes(b'not a package')
    (papers / 'broken.pdf').write_bytes(b'%PDF-1.7\nnothing else')
    shutil.copy(Path(__file__).parent / 'fixtures/pdf/aes-256.pdf', papers / 'locked.pdf')
    with open(papers / 'big.txt', 'wb') as big:
        big.truncate(32 * 1024 * 1024 + 1)
    grant = desktop.grant(papers)
    for name, reason in (('raw', 'not_text'), ('late.txt', 'not_text'), ('wide.txt', 'not_text'), ('photo.JPG', 'unsupported'),
                         ('old.doc', 'unsupported'), ('song.mp3', 'unsupported'), ('all.tar.gz', 'unsupported'),
                         ('broken.docx', 'unreadable'), ('broken.pdf', 'unreadable'), ('locked.pdf', 'password'),
                         ('big.txt', 'too_large')):
        assert desktop.read(grant, name) == dict(unread=reason), name


def test_a_scan_without_text_recognition_is_named_and_a_reader_that_stops_keeps_its_text(desktop, monkeypatch):
    papers = desktop.home / 'Unterlagen'
    papers.mkdir()
    scan(papers / 'scan.pdf', '')
    scan(papers / 'half.pdf', 'Erste Seite.', '')
    grant = desktop.grant(papers)
    desktop.quit()
    monkeypatch.setenv('PATH', str(desktop.root / 'files'))  # No Tesseract anywhere the reader looks.
    monkeypatch.setattr(lumen_service, '_checked', None)
    assert desktop.read(grant, 'scan.pdf') == dict(unread='reader_missing')
    assert desktop.read(grant, 'half.pdf') == dict(text='Page 1\nErste Seite.\n', next_offset=None, incomplete=True)
    assert not list((desktop.root / 'run/lumen').glob('read-*'))


def test_nothing_is_read_without_proof_pairing_grant_or_beside_the_file(desktop):
    home = desktop.home
    (home / 'Unterlagen/sub').mkdir(parents=True)
    (home / 'Unterlagen/zahl.txt').write_text('4711')
    (home / 'secret').write_text('OUTSIDE')
    (home / 'Unterlagen/link').symlink_to(home / 'secret')
    (home / 'Unterlagen/up').symlink_to(home)
    (home / 'twice').write_text('x')
    os.link(home / 'twice', home / 'Unterlagen/hard')
    os.mkfifo(home / 'Unterlagen/pipe')
    # Lumen's own keys and data stay closed even below a granted home folder.
    own = ('.config/lumen/online-accounts/a/rclone.conf', '.config/Lumen/Assistant.conf', '.local/share/lumen/notes',
           '.local/share/lumen-tools/tools.sqlite3', '.local/state/lumen/lumen.sqlite3', '.cache/lumen/kept',
           'chosen-state/lumen.sqlite3', '.local/share/opencode/auth.json', '.local/share/opencode/storage/session.json')
    for name in own:
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text('OWN')
    folder = desktop.grant(home / 'Unterlagen')
    whole = desktop.grant(home)
    for relative in ('..', '../secret', 'sub/../zahl.txt', str(home / 'secret'), 'link', 'up/secret', 'hard', 'pipe', 'sub',
                     'missing', ''):
        desktop.refused(folder, relative)
    for relative in ('.config/lumen-server/connection.json', '.config/lumen-server/folder-grants.sqlite3', *own):
        desktop.refused(whole, relative)
    assert desktop.read(whole, 'secret')['text'] == 'OUTSIDE'
    # What is not Lumen's stays open, as the dialog says (the person's own keys), and names stay listable.
    (home / '.local/share/keyrings').mkdir(parents=True)
    (home / '.local/share/keyrings/login.keyring').write_text('THEIRS')
    assert desktop.read(whole, '.local/share/keyrings/login.keyring')['text'] == 'THEIRS'
    listed = desktop.connector.folder_service(desktop.config, 'folders.list', grant=whole, limit=15500,
                                              relative='.local/share/opencode')
    assert [row['name'] for row in listed['entries']] == ['auth.json', 'storage']
    assert desktop.read(folder, 'zahl.txt')['text'] == '4711'
    desktop.refused('unknown', 'zahl.txt')
    desktop.refused(folder, 'zahl.txt', limit=64)
    desktop.refused(folder, 'zahl.txt', offset=-1)
    for request in (dict(proof=''), dict(proof='wrong'), dict(device='another'), dict(server='https://other.invalid')):
        fields = dict(op='folders.read', server=desktop.config['server'], device=DEVICE, proof=lumen_service.seat_proof(),
                      grant=folder, relative='zahl.txt', offset=0, limit=15500)
        with pytest.raises(ValueError, match=REFUSED):
            lumen_service.ask({**fields, **request})
    # Another pairing of this computer holds none of the grants.
    desktop.pair(TOKEN[::-1])
    desktop.refused(folder, 'zahl.txt')
    desktop.pair(TOKEN)
    assert desktop.read(folder, 'zahl.txt')['text'] == '4711'
    (home / 'Unterlagen').rename(home / 'before')
    (home / 'Unterlagen').mkdir()
    (home / 'Unterlagen/zahl.txt').write_text('REPLACED')
    desktop.refused(folder, 'zahl.txt')
    shutil.rmtree(home / 'Unterlagen')
    (home / 'before').rename(home / 'Unterlagen')
    assert desktop.read(folder, 'zahl.txt')['text'] == '4711'
    desktop.choose(dict(op='revoke', id=folder))
    desktop.refused(folder, 'zahl.txt')
    assert desktop.read(whole, 'Unterlagen/zahl.txt')['text'] == '4711'


def test_the_connector_takes_a_read_from_the_server_to_the_service_and_back(desktop, monkeypatch):
    connector = desktop.connector
    papers = desktop.home / 'Unterlagen'
    papers.mkdir()
    (papers / 'zahl.txt').write_text('4711')
    (papers / 'photo.png').write_bytes(b'x')
    grant = desktop.grant(papers)
    asked, posted, actions = [], [], {}
    ask = lumen_service.ask
    monkeypatch.setattr(lumen_service, 'ask', lambda request, timeout=3, **more: (
        asked.append((request['op'], timeout)), ask(request, timeout=timeout, **more))[1])

    def server(config, path, body=None):
        action = actions[path]
        if body is not None:
            posted.append(body)
            action.update(state=body['state'], revision=action['revision'] + 1)
        return dict(action)
    monkeypatch.setattr(connector, 'request', server)
    monkeypatch.setattr(connector, 'read_config', lambda *_, **__: desktop.config)

    def deliver(relative):
        identity = str(uuid4())
        plan = dict(operation='read', grant=grant, relative=relative, offset=0, limit=15500)
        actions['/bridge/actions/' + identity] = dict(app='computer', state='pending', revision=1, run_request=plan)
        posted.clear()
        connector.management_request(desktop.config, identity)
        return posted[-1]
    assert deliver('zahl.txt') == dict(state='completed', revision=2,
                                       result=dict(text='4711', next_offset=None, incomplete=False))
    assert ('folders.read', 40) in asked
    assert deliver('photo.png')['result'] == dict(unread='unsupported')
    with pytest.raises(ValueError, match=REFUSED):
        deliver('../Unterlagen/zahl.txt')
    assert posted[-1] == dict(state='failed', revision=2)
